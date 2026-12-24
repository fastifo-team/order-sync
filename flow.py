"""The way of an order: received once, sent once, never forgotten.

A message is kept word for word before anything else is done with it. An order leaves only after we have written that it is
leaving: if the power goes out in the middle, the software is asked whether it has it before it is sent again.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import traceback
from datetime import date, datetime, time
from typing import Any, Callable, Iterable

import store
from mapping import ZONE, Stop, translate
from software import Failed, Refused, Software, Unreachable
from sources import SHOPS, Order, Unreadable

DELAYS = (60, 120, 300, 600, 900)  # seconds before trying again: longer and longer
LONGEST = 3600  # even if the software asks for more
LEASE = 300  # an order that has been leaving for that long is taken up again: the program was cut in the middle
FAILURES = 5  # after that many failures on the same order, a person must look
RETRY = {"unknown", "refused", "fails", "gone", "bug"}  # the problems after which sending again makes sense


class Forged(Exception):
    """The signature is not the one of the shop."""


# ---------------------------------------------------------------- what the shops say


def receive(conn: sqlite3.Connection, shop: str, header: Callable[[str], str], body: bytes, secret: bytes, now: int) -> str | None:
    """Keep a message and what it says, together or not at all. Returns the reference of the order."""
    source = SHOPS[shop]
    if not source.genuine(header, body, secret):
        raise Forged
    with store.saving(conn):
        return _keep(conn, shop, source.identify(header, body), header(source.topic), body.decode("utf-8", "replace"), now, "received")


def _keep(conn: sqlite3.Connection, shop: str, identity: str, topic: str, body: str, now: int, how: str) -> str | None:
    new = conn.execute(
        "INSERT OR IGNORE INTO messages (shop, identity, topic, received, body) VALUES (?, ?, ?, ?, ?)", (shop, identity, topic, now, body)
    )
    try:
        order = SHOPS[shop].read(json.loads(body))
    except ValueError as error:
        if not new.rowcount:
            return None
        # The shop would only send the same thing again: no use refusing it. It is kept, and a person is told.
        reference = f"M-{new.lastrowid}"
        store.add(conn, reference=reference, shop=shop, customer="", total=0, bought=now, state="stopped")
        store.step(conn, reference, now, how, state="unreadable")
        _stop(conn, reference, now, "unreadable", why=str(error))
    else:
        reference = order.reference
        if new.rowcount:
            _take(conn, order, now, how)
        else:
            store.step(conn, reference, now, "again")
    conn.execute("UPDATE messages SET reference = ? WHERE shop = ? AND identity = ?", (reference, shop, identity))
    return reference


def _take(conn: sqlite3.Connection, order: Order, now: int, how: str) -> None:
    """Put it in its place: a new order, news about a known one, or an old message that arrives late."""
    before = store.order(conn, order.reference)
    if before:
        known = Order.from_json(before["content"])
        if not order.newer_than(known):
            store.step(conn, order.reference, now, "again" if order == known else "older")
            return
    else:
        store.step(conn, order.reference, order.bought, "bought", shop=order.shop)
    store.step(conn, order.reference, now, how, state=order.state)
    values: dict[str, Any] = {
        "shop": order.shop, "content": order.to_json(), "customer": order.company or order.customer, "total": order.total,
        "bought": order.bought,
    }
    left = before and before["sent"]
    if not left and order.state == "paid" and (before or order.bought >= store.fact(conn, "start", 0)):
        values.update(state="waiting", reason=None, details=None, attempts=0, next_try=now)
    elif not left:  # an order older than this connection has probably been entered by hand
        values.update(state="aside", reason=order.state if order.state != "paid" else "before", details=None)
    if before:
        store.update(conn, order.reference, **values)
    else:
        store.add(conn, reference=order.reference, **values)
    if left and (before["number"] or before["state"] == "aside"):
        _follow(conn, order.reference, now)


def _follow(conn: sqlite3.Connection, reference: str, now: int) -> None:
    """The software has this order. What the customer has changed since it left must be corrected there by a person."""
    row = store.order(conn, reference)
    latest = Order.from_json(row["content"])
    changes = latest.differences(Order.from_json(row["sent"]))
    if changes:
        _stop(conn, reference, now, "cancelled" if latest.state == "cancelled" else "changed", number=row["number"], changes=changes)


def _stop(conn: sqlite3.Connection, reference: str, now: int, reason: str, **details: Any) -> None:
    store.update(conn, reference, state="stopped", reason=reason, details=json.dumps(details))
    store.step(conn, reference, now, "stopped", reason=reason, **details)


# ---------------------------------------------------------------- what leaves for the software


def work(conn: sqlite3.Connection, software: Software, clock: Callable[[], int]) -> None:
    """Send what waits, the oldest first. When the software no longer answers, knock from time to time instead of insisting."""
    closed = store.fact(conn, "closed_until", 0)
    if closed and (clock() < closed or not _knock(conn, software, clock())):
        return
    while True:
        now = clock()
        row = conn.execute(
            "SELECT * FROM orders WHERE state = 'waiting' AND next_try <= ? ORDER BY bought, reference LIMIT 1", (now,)
        ).fetchone()
        if not row:
            return
        taken = conn.execute(  # even with two programs at work, only one of them can take it
            "UPDATE orders SET attempts = attempts + 1, next_try = ?"
            " WHERE reference = ? AND state = 'waiting' AND attempts = ? AND next_try = ?",
            (now + LEASE, row["reference"], row["attempts"], row["next_try"]),
        )
        if taken.rowcount and not _send(conn, software, row, clock):
            return


def _send(conn: sqlite3.Connection, software: Software, row: sqlite3.Row, clock: Callable[[], int]) -> bool:
    """One attempt. False when the software no longer answers: no use trying with the next order."""
    reference, order = row["reference"], Order.from_json(row["content"])
    try:
        number = software.find(reference) if row["sent"] else None
        if number:
            _arrive(conn, reference, number, clock(), "found")
        elif order.state != "paid":  # cancelled while we did not know whether it had arrived: it had not
            _unless_newer(conn, row, sent=None, state="aside", reason=order.state)
        else:
            document = _translate(conn, software, order)
            if _unless_newer(conn, row, sent=row["content"]):  # written before it leaves
                _arrive(conn, reference, software.create(document), clock(), "arrived")
    except Unreachable as error:
        with store.saving(conn):
            store.update(conn, reference, attempts=row["attempts"], next_try=0)  # not its fault: it will be the first to leave
            store.step(conn, reference, clock(), "closed", why=str(error), next=_close(conn, clock(), error))
        return False
    except Stop as stop:
        with store.saving(conn):
            if _unless_newer(conn, row, state="stopped"):
                _stop(conn, reference, clock(), stop.reason, **stop.details)
    except Refused as refusal:
        with store.saving(conn):
            store.update(conn, reference, sent=None)
            _stop(conn, reference, clock(), "refused", why=str(refusal))
    except Failed as failure:
        with store.saving(conn):
            if row["attempts"] + 1 < FAILURES:
                again_at = clock() + DELAYS[row["attempts"]]
                store.update(conn, reference, next_try=again_at)
                store.step(conn, reference, clock(), "failed", why=str(failure), next=again_at)
            else:
                _stop(conn, reference, clock(), "fails", why=str(failure), n=FAILURES)
    except Exception as error:  # a mistake of ours must not hold back the other orders
        traceback.print_exc()
        with store.saving(conn):
            _stop(conn, reference, clock(), "bug", why=f"{type(error).__name__}: {error}")
    return True


def _translate(conn: sqlite3.Connection, software: Software, order: Order) -> dict:
    try:
        return translate(order, codes(conn))
    except Stop as stop:
        if stop.reason != "unknown":
            raise
    store.learn(conn, products=software.products())  # perhaps it has been created there since we last asked
    return translate(order, codes(conn))


def _unless_newer(conn: sqlite3.Connection, row: sqlite3.Row, **values: Any) -> bool:
    """Write, unless the shop has sent a newer version in the meantime: then everything starts again with that one."""
    done = conn.execute(
        f"UPDATE orders SET {', '.join(name + ' = ?' for name in values)} WHERE reference = ? AND content = ? AND state = 'waiting'",
        [*values.values(), row["reference"], row["content"]],
    )
    if not done.rowcount:
        store.update(conn, row["reference"], next_try=0)
    return bool(done.rowcount)


def _arrive(conn: sqlite3.Connection, reference: str, number: str, now: int, how: str) -> None:
    with store.saving(conn):
        store.update(conn, reference, state="arrived", reason=None, details=None, number=number, arrived=now)
        store.step(conn, reference, now, how, number=number)
        store.learn(conn, knocks=0)
        _follow(conn, reference, now)


def _close(conn: sqlite3.Connection, now: int, error: Exception) -> int:
    """Note that the software is silent. Returns the time of the next knock."""
    knocks = store.fact(conn, "knocks", 0)
    until = now + min(getattr(error, "wait", 0) or DELAYS[min(knocks, len(DELAYS) - 1)], LONGEST)
    store.learn(conn, closed_until=until, knocks=knocks + 1)
    if not conn.execute("SELECT 1 FROM silences WHERE ended IS NULL").fetchone():
        conn.execute("INSERT INTO silences (started, reason) VALUES (?, ?)", (now, str(error)))
    return until


def _knock(conn: sqlite3.Connection, software: Software, now: int) -> bool:
    """Ask for something that changes nothing, to see whether the software answers again."""
    try:
        products = software.products()
    except (Unreachable, Failed, Refused) as error:
        with store.saving(conn):
            _close(conn, now, error)
        return False
    with store.saving(conn):
        store.learn(conn, products=products, closed_until=0)
        conn.execute("UPDATE silences SET ended = ? WHERE ended IS NULL", (now,))
    return True


# ---------------------------------------------------------------- what a person decides


def codes(conn: sqlite3.Connection) -> dict[str, str]:
    """For each reference of the shops, the code of the software. The same on both sides unless we have been told otherwise."""
    return {code: code for code in store.fact(conn, "products", {})} | dict(conn.execute("SELECT sku, code FROM codes").fetchall())


def can_retry(row: sqlite3.Row) -> bool:
    return row["reason"] == "before" or (row["state"] == "stopped" and row["reason"] in RETRY)


def again(conn: sqlite3.Connection, reference: str, now: int) -> bool:
    """Send it once more. If it has already left once, the software is asked first."""
    with store.saving(conn):
        row = store.order(conn, reference)
        if not row or not can_retry(row):
            return False
        store.update(conn, reference, state="waiting", reason=None, details=None, attempts=0, next_try=now, number=None, arrived=None)
        store.step(conn, reference, now, "sent.again")
        return True


def settle(conn: sqlite3.Connection, reference: str, now: int) -> bool:
    """A person has done in the software what had to be done. It will never be sent by us any more."""
    with store.saving(conn):
        row = store.order(conn, reference)
        if not row or row["state"] != "stopped":
            return False
        problem = {"reason": row["reason"], **json.loads(row["details"])}
        ending = {"state": "arrived", "reason": None} if row["number"] else {"state": "aside", "reason": "settled", "arrived": now}
        store.update(conn, reference, details=None, sent=row["content"], settled=json.dumps(problem), **ending)
        store.step(conn, reference, now, "settled")
        return True


def name_product(conn: sqlite3.Connection, sku: str, code: str, now: int) -> list[str]:
    """Learn once which product a reference of the shop stands for, and send all the orders that were stopped by it."""
    conn.execute("INSERT OR REPLACE INTO codes VALUES (?, ?)", (sku, code))
    stopped = conn.execute("SELECT * FROM orders WHERE state = 'stopped' AND reason = 'unknown' ORDER BY bought").fetchall()
    return [row["reference"] for row in stopped if json.loads(row["details"])["sku"] == sku and again(conn, row["reference"], now)]


# ---------------------------------------------------------------- both lists side by side


def compare(conn: sqlite3.Connection, orders: Iterable[tuple[str, dict]], software: Software, since: date, now: int) -> dict:
    """Every night: messages get lost, and people change things by hand.

    `orders` are those of the shops since that day, as (shop, content). What we were never told is taken; what is not
    the same in the software is shown to a person.
    """
    fetched, different = [], []
    for shop, content in orders:
        body = json.dumps(content, ensure_ascii=False)
        with store.saving(conn):
            if _news(conn, shop, content):
                reference = _keep(conn, shop, hashlib.sha256(body.encode()).hexdigest(), "list", body, now, "fetched")
                fetched += [reference] if reference else []
    # Ours are read before theirs: an order that arrives while the software is answering must not look lost.
    first = int(datetime.combine(since, time(), ZONE).timestamp())
    ours = conn.execute("SELECT * FROM orders WHERE state = 'arrived' AND bought >= ? ORDER BY bought", (first,)).fetchall()
    theirs: dict[str, list[dict]] = {}
    for document in software.orders(since):
        theirs.setdefault(document["reference"], []).append(document)
    for row in ours:
        problem = _problem(row, theirs.get(row["reference"], []))
        if problem and json.dumps(problem) != row["settled"]:
            with store.saving(conn):
                _stop(conn, row["reference"], now, **problem)
            different.append(row["reference"])
    result = {"at": now, "same": len(ours) - len(different), "fetched": fetched, "different": different}
    store.learn(conn, comparison=result)
    return result


def _news(conn: sqlite3.Connection, shop: str, content: dict) -> bool:
    try:
        order = SHOPS[shop].read(content)
    except Unreadable:
        return True
    known = store.order(conn, order.reference)
    return not known or order.newer_than(Order.from_json(known["content"]))


def _problem(row: sqlite3.Row, found: list[dict]) -> dict | None:
    if not found:
        return {"reason": "gone", "number": row["number"]}
    if len(found) > 1:
        return {"reason": "twice", "numbers": [document["number"] for document in found]}
    if found[0]["total"] != row["total"]:
        return {"reason": "total", "number": row["number"], "total": row["total"], "found": found[0]["total"]}
    return None
