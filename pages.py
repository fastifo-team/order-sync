"""The HTML of every page. Texts come from texts.py, values are escaped by web.tpl."""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta

import flow
import store
from i18n import LANGUAGES, Language
from mapping import CODES, ZONE
from sources import SHOPS, Order
from web import Request, Safe, tpl, with_query

DAY = 24 * 3600
PER_PAGE = 50
SHOWN = 6  # orders named under one question; the others are counted
AMOUNTS = {"total", "found", "net", "tax"}
TOP, BOTTOM = 7, 243  # heights of the two rods between which the threads are stretched; the one of the picture is in app.css
ICONS = {
    "same": '<path d="M5 12.5l4.5 4.5L19 7.5"/>',
    "fetched": '<path d="M12 4v11M7 11l5 5 5-5M5 20h14"/>',
    "different": '<path d="M12 5v9M12 18.5v.01"/>',
    "back": '<path d="M15 5l-7 7 7 7"/>',
    "search": '<path d="M10.5 4a6.5 6.5 0 100 13 6.5 6.5 0 000-13zM15.5 15.5L20 20"/>',
}


@dataclass
class Context:
    """What every page needs to know about the visit in progress."""

    req: Request
    conn: sqlite3.Connection
    t: Language
    now: int
    demo: bool = False
    silent: bool = False  # in the demonstration, the software has been stopped by the visitor

    def time(self, at: int) -> str:
        return f"{datetime.fromtimestamp(at, ZONE):%H:%M}"

    def when(self, at: int, style: str = "when") -> str:
        """In a sentence, or in a column with the style "short"."""
        day, today = datetime.fromtimestamp(at, ZONE).date(), datetime.fromtimestamp(self.now, ZONE).date()
        if day == today:
            return self.t(style + ".today", time=self.time(at))
        if day == today - timedelta(days=1):
            return self.t(style + ".yesterday", time=self.time(at))
        return self.t(style + ".day", day=self.t.day(day, year=day.year != today.year), time=self.time(at))

    def lasted(self, seconds: int) -> str:
        minutes = seconds // 60
        if minutes < 1:
            return self.t("lasted.once")
        if minutes < 60:
            return self.t.count("lasted.minutes", minutes)
        if minutes < 48 * 60:
            hours, rest = divmod(minutes, 60)
            return self.t("lasted.hours", h=hours, m=rest) if rest else f"{hours} h"
        return self.t.count("lasted.days", minutes // (24 * 60))


def icon(name: str) -> Safe:
    return Safe(f'<svg class="icon" viewBox="0 0 24 24" aria-hidden="true">{ICONS[name]}</svg>')


def csrf(ctx: Context) -> Safe:
    return tpl('<input type="hidden" name="_csrf" value="{v}">', v=ctx.req.csrf_token())


def address(reference: str) -> str:
    return f"/orders/{reference}"


def layout(ctx: Context, title: str, body: Safe, current: str = "") -> Safe:
    t = ctx.t
    links = [
        tpl('<a href="{h}"{c}>{l}</a>', h=href, l=t(key), c=Safe(' aria-current="page"') if key == current else "")
        for href, key in (("/", "nav.today"), ("/orders", "nav.orders"))
    ]
    languages = [
        tpl('<a href="{h}" lang="{c}" title="{n}"{a}>{u}</a>', h=with_query(ctx.req.path, **{**ctx.req.query, "lang": code}), c=code,
            n=name, u=code.upper(), a=Safe(' aria-current="true"') if code == t.code else "")
        for code, name in LANGUAGES.items()
    ]
    return tpl(
        """<!doctype html>
<html lang="{lang}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title} · Orvane</title>
<link rel="icon" href="/static/icon.svg">
<link rel="stylesheet" href="/static/base.css">
<link rel="stylesheet" href="/static/app.css">
<script src="/static/app.js" defer></script>
</head>
<body>
<header class="bar">
<a class="brand" href="/"><img src="/static/icon.svg" alt="" width="28" height="28">orvane<span>{app}</span></a>
<nav>{links}</nav>
<div class="langs">{languages}</div>
</header>
{desk}<main>{said}{body}</main>
<footer class="foot"><p>{foot}</p><a href="https://fastifo.com">fastifo.com</a></footer>
</body>
</html>""",
        lang=t.code, title=title, app=t("app"), links=links, languages=languages, body=body,
        desk=_desk(ctx) if ctx.demo and current == "nav.today" else "", said=_said(ctx), foot=t("foot" if ctx.demo else "foot.real"),
    )


# ---------------------------------------------------------------- what the demonstration adds


def _desk(ctx: Context) -> Safe:
    """The visitor plays the customers, the network and the software. None of this is part of the product."""
    t = ctx.t
    names = ["buy", "start" if ctx.silent else "stop", "answer", "twice", "lose", "novelty", "cancel", "forge"]
    return tpl(
        """<section class="desk" aria-labelledby="desk"><div><h2 id="desk">{title}</h2>{said}</div>
<form method="post" action="/try">{csrf}{buttons}</form></section>""",
        title=t("try.title"), csrf=csrf(ctx), said=_said(ctx) or tpl("<p>{x}</p>", x=t("try.clock", time=ctx.time(ctx.now))),
        buttons=[tpl('<button name="what" value="{n}"{c}>{l}</button>', n=n, l=t("try." + n),
                     c=Safe(' class="first"') if n in ("buy", "start") else "") for n in names],
    )


def _said(ctx: Context) -> Safe:
    """The sentence left by the last action, shown once."""
    said, t = ctx.req.session.pop("said", None), ctx.t
    if not said:
        return Safe("")
    values = {name: value for name, value in said.items() if name not in ("key", "n")}
    values |= {name: ctx.time(value) for name, value in values.items() if name in ("since", "back", "at") and value}
    text = t.count(said["key"], said["n"], **values) if "n" in said and "|" in t(said["key"]) else t(said["key"], **values)
    link = tpl(' <a href="{h}">{l}</a>', h=address(said["reference"]), l=t("said.see")) if said.get("reference") else ""
    return tpl('<p class="said" role="status">{x}{link}</p>', x=text, link=link)


# ---------------------------------------------------------------- the last 24 hours


def today(ctx: Context) -> Safe:
    t, conn = ctx.t, ctx.conn
    end = (ctx.now // 3600 + 1) * 3600  # whole hours: they are written along the rod
    rows = conn.execute(
        "SELECT * FROM orders WHERE content IS NOT NULL AND (state != 'aside' OR reason = 'settled')"
        " AND max(bought, coalesce(arrived, 0)) >= ? ORDER BY bought", (end - DAY,),
    ).fetchall()
    stopped = conn.execute("SELECT * FROM orders WHERE state = 'stopped' ORDER BY bought").fetchall()
    return layout(
        ctx, t("nav.today"),
        tpl(
            """{state}{loom}
<div class="under"><section class="needs"><h2>{needs_title}</h2>{needs}</section>{both}</div>""",
            state=_state(ctx, rows, len(stopped)), loom=_loom(ctx, rows, end - DAY) if rows else "", needs_title=t("needs.title"),
            needs=_needs(ctx, stopped) or tpl('<p class="soft">{x}</p>', x=t("needs.none")), both=_both(ctx),
        ),
        "nav.today",
    )


def _state(ctx: Context, rows: list, stopped: int) -> Safe:
    """The answer to the only question of someone who opens the page: did everything go through?"""
    t, conn = ctx.t, ctx.conn
    waiting = conn.execute("SELECT count(*) FROM orders WHERE state = 'waiting'").fetchone()[0]
    silence = conn.execute("SELECT * FROM silences WHERE ended IS NULL").fetchone()
    arrived = [row["arrived"] for row in rows if row["state"] == "arrived"]
    if silence:
        kind, title = "closed", t("state.key" if silence["reason"] == "key" else "state.closed")
        why = t.count("state.closed.why", waiting, when=ctx.when(store.fact(conn, "closed_until")))
    elif stopped:
        kind, title = "needs", t.count("state.needs", stopped)
        why = t.count("state.leaving", waiting) + "." if waiting else t.count("state.needs.why", len(arrived))
    elif waiting:
        kind, title, why = "fine", t.count("state.leaving", waiting), t("state.leaving.why")
    elif arrived:
        kind, title, why = "fine", t("state.fine"), t.count("state.fine.why", len(arrived), when=ctx.when(max(arrived)))
    else:
        kind, title, why = "fine", t("state.empty"), t("state.empty.why")
    return tpl('<header class="state {k}"><h1>{title}</h1><p>{why}</p></header>', k=kind, title=title, why=why)


def _loom(ctx: Context, rows: list, start: int) -> Safe:
    """Two rods with the same hours on both: the shops above, the software below, and a thread for each order."""
    t = ctx.t

    def x(at: float) -> str:
        return f"{(at - start) / DAY * 100:.2f}%"

    silences = ctx.conn.execute("SELECT * FROM silences WHERE coalesce(ended, ?) > ? ORDER BY started", (ctx.now, start)).fetchall()
    quiet, answering, since = [], [], start
    for silence in silences:
        begin, end = max(silence["started"], start), silence["ended"] or ctx.now
        answering.append((since, begin))
        since = end
        quiet.append(tpl('<line class="gap" x1="{a}" x2="{b}" y1="{y}" y2="{y}"/>', a=x(begin), b=x(end), y=BOTTOM))
        if end - begin > DAY / 12:  # otherwise there is no room to write it
            quiet.append(tpl('<text x="{m}" y="{y}" text-anchor="middle">{l}</text>', m=x((begin + end) / 2), y=BOTTOM + 28,
                             l=t("loom.silence", length=ctx.lasted(end - silence["started"]))))
    answering.append((since, ctx.now))
    rod = '<line class="rod" x1="{a}" x2="{b}" y1="{y}" y2="{y}"/>'
    late = sum(bool(row["arrived"]) and row["arrived"] - row["bought"] >= 60 for row in rows)
    count = {state: sum(row["state"] == state for row in rows) for state in ("waiting", "stopped")}
    return tpl(
        """<section class="loom"><div class="how"><h2>{title}</h2><p>{how}</p>
<ul><li>{ring}{waiting}</li><li>{knot}{stopped}</li></ul></div>
<p class="rod-name">{top}</p><ol class="hours" aria-hidden="true">{hours}</ol>
<svg class="threads" role="img" tabindex="0" aria-label="{label}">{threads}{quiet}{rods}</svg>
<div class="below"><p class="rod-name">{bottom}</p><a href="/orders">{list}</a></div></section>""",
        title=t("loom.title"), how=t("loom.how"), top=t("loom.top"), bottom=t("loom.bottom"), list=t("loom.list"),
        ring=Safe('<svg class="mark" viewBox="0 0 20 20" aria-hidden="true"><circle class="ring" cx="10" cy="10" r="5"/></svg>'),
        knot=Safe('<svg class="mark" viewBox="0 0 20 20" aria-hidden="true"><path class="knot" d="M10 2l8 8-8 8-8-8z"/></svg>'),
        waiting=t("key.waiting"), stopped=t("key.stopped"), label=t("loom.label", n=len(rows), late=late, **count),
        hours=[tpl("<li>{x}</li>", x=ctx.time(start + i * DAY // 8)) for i in range(8)],
        threads=[_thread(ctx, row, x) for row in sorted(rows, key=lambda row: row["state"] == "stopped")], quiet=quiet,
        rods=[tpl(rod, a=x(start), b=x(ctx.now), y=TOP), *(tpl(rod, a=x(a), b=x(b), y=BOTTOM) for a, b in answering if b > a)],
    )


def _thread(ctx: Context, row: sqlite3.Row, x) -> Safe:
    arrived, reach = row["arrived"], BOTTOM - TOP
    bought = min(row["bought"], arrived or ctx.now)  # the clock of the shop can be a little ahead of ours
    mark: Safe | str = ""
    if arrived:
        x2, y2 = arrived, BOTTOM
    elif row["state"] == "waiting":  # stretched towards the present moment, not tied yet
        x2, y2 = bought + (ctx.now - bought) * 0.62, TOP + reach * 0.62
        mark = tpl('<circle class="ring" cx="{x}" cy="{y}" r="5"/>', x=x(x2), y=f"{y2:.0f}")
    else:
        x2, y2 = bought, TOP + reach / 2
    if row["state"] == "stopped":
        middle = (bought + arrived) / 2 if arrived else bought
        mark = tpl('<svg x="{x}" y="{y}" overflow="visible"><path class="knot" d="M0-9l9 9-9 9-9-9z"/></svg>', x=x(middle), y=TOP + reach // 2)
    return tpl(
        '<g class="thread {k}" data-href="{h}" data-tip="{tip}" data-more="{more}">'
        '<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}"/>{mark}</g>',
        k=row["state"], h=address(row["reference"]), tip=f"{row['reference']} · {row['customer']} · {ctx.t.money(row['total'])}",
        more=_tip(ctx, row), x1=x(bought), y1=TOP, x2=x(x2), y2=f"{y2:.0f}", mark=mark,
    )


def _tip(ctx: Context, row: sqlite3.Row) -> str:
    t, bought = ctx.t, ctx.when(row["bought"])
    if row["state"] == "stopped":
        return problem(ctx, row)[0]
    if row["state"] == "waiting":
        return t("tip.waiting", bought=bought)
    if row["arrived"] - row["bought"] < 60:
        return t("tip.once", bought=bought)
    return t("tip.arrived", bought=bought, arrived=ctx.when(row["arrived"]))


def _both(ctx: Context) -> Safe:
    t, last = ctx.t, store.fact(ctx.conn, "comparison")
    lines = []
    if last:
        lines.append(tpl('<li class="same">{i}<span>{x}</span></li>', i=icon("same"), x=t.count("both.same", last["same"])))
        for name in ("fetched", "different"):
            if last[name]:
                links = ", ".join(tpl('<a href="{h}">{r}</a>', h=address(r), r=r) for r in last[name][:5])
                lines.append(tpl('<li class="{n}">{i}<span>{x} ({l})</span></li>', n=name, i=icon(name), l=Safe(links),
                                 x=t.count("both." + name, len(last[name]))))
    button = tpl('<form method="post" action="/try">{c}<button class="plain" name="what" value="compare">{l}</button></form>',
                 c=csrf(ctx), l=t("try.compare")) if ctx.demo else ""
    return tpl(
        '<section class="both"><h2>{title}</h2><p class="soft">{why} {when}</p><ul>{lines}</ul>{button}</section>',
        title=t("both.title"), why=t("both.why"), when=t("both.when", when=ctx.when(last["at"])) if last else t("both.never"),
        lines=lines, button=button,
    )


# ---------------------------------------------------------------- what needs a person


def problem(ctx: Context, row: sqlite3.Row, details: str | None = None) -> tuple[str, str]:
    """Why an order is stopped, and what to do about it."""
    t, values = ctx.t, json.loads(details or row["details"] or "{}")
    for name, value in values.items():
        if name in AMOUNTS:
            values[name] = t.money(value)
        elif name == "changes":
            values[name] = ", ".join(t("change." + change) for change in value)
        elif name == "numbers":
            values[name] = ", ".join(value)
        elif name == "number" and not value:
            values[name] = t("number.unknown")
    reason = values.pop("reason", None) or row["reason"]
    return t(f"why.{reason}", **values), t(f"do.{reason}", **values)


def _needs(ctx: Context, stopped: list) -> Safe | str:
    groups: dict[str, list] = {}  # one answer is enough for all the orders that wait for the same product
    for row in stopped:
        same = json.loads(row["details"])["sku"] if row["reason"] == "unknown" else "order " + row["reference"]
        groups.setdefault(same, []).append(row)
    items = []
    for rows in groups.values():
        title, advice = problem(ctx, rows[0])
        which = [_which(ctx, row) for row in rows[:SHOWN]]
        if len(rows) > SHOWN:
            which.append(tpl("<span>{x}</span>", x=ctx.t.count("needs.more", len(rows) - SHOWN)))
        items.append(tpl(
            '<li><div><h3>{title}</h3><p>{advice}</p><p class="which">{which}</p></div>{actions}</li>',
            title=title, advice=advice, which=which, actions=actions(ctx, rows[0]),
        ))
    return tpl("<ul>{x}</ul>", x=items) if items else ""


def _which(ctx: Context, row: sqlite3.Row) -> Safe:
    who = ctx.t("needs.order", customer=row["customer"], total=ctx.t.money(row["total"])) if row["customer"] else ctx.when(row["bought"])
    return tpl('<span><a href="{h}">{r}</a> {w}</span>', h=address(row["reference"]), r=row["reference"], w=who)


def actions(ctx: Context, row: sqlite3.Row) -> Safe | str:
    """What a person can answer. Everything else is done by the connector."""
    t, forms = ctx.t, []
    where = address(row["reference"])
    if row["reason"] == "unknown":
        details, products = json.loads(row["details"]), store.fact(ctx.conn, "products", {})
        forms.append(tpl(
            """<form class="learn" method="post" action="/products">{csrf}<input type="hidden" name="sku" value="{sku}">
<label for="p-{r}">{label}</label><select id="p-{r}" name="code" required><option value="">{choose}</option>{options}</select>
<button class="button">{go}</button></form>""",
            csrf=csrf(ctx), sku=details["sku"], r=row["reference"], label=t("act.product"), choose=t("act.choose"), go=t("act.learn"),
            options=[tpl('<option value="{c}">{n} ({c})</option>', c=code, n=name) for code, name in products.items()],
        ))
    elif flow.can_retry(row):
        forms.append(tpl('<form method="post" action="{h}/again">{csrf}<button class="button">{x}</button></form>', h=where, csrf=csrf(ctx),
                         x=t("act.before" if row["reason"] == "before" else "act.again")))
    if row["state"] == "stopped" and row["reason"] != "unknown":
        forms.append(tpl('<form method="post" action="{h}/settle">{csrf}<button class="{k}">{x}</button></form>', h=where, csrf=csrf(ctx),
                         k="plain" if forms else "button", x=t("act.settle.message" if row["reason"] == "unreadable" else "act.settle")))
    return tpl('<div class="answers">{x}</div>', x=forms) if forms else ""


# ---------------------------------------------------------------- the list, and one order


def _place(ctx: Context, row: sqlite3.Row) -> Safe:
    """Where an order is, in a few words."""
    t = ctx.t
    if row["state"] == "arrived":
        waited = row["arrived"] - row["bought"]
        length = t("lasted.once") if waited < 60 else t("after", length=ctx.lasted(waited))
        return tpl("{n} <small>{l}</small>", n=row["number"], l=length)
    if row["state"] == "aside":
        return tpl('<span class="aside">{x}</span>', x=t("is." + row["reason"]))
    return tpl('<strong class="{k}">{x}</strong>', k=row["state"], x=t("is." + row["state"]))


def orders(ctx: Context) -> Safe:
    t, query = ctx.t, ctx.req.query
    asked = query.get("q", "").strip()
    page = int(query["page"]) if query.get("page", "").isdecimal() and len(query["page"]) < 7 else 0
    like = "%" + asked.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    rows = ctx.conn.execute(
        "SELECT * FROM orders WHERE reference LIKE ? ESCAPE '\\' OR customer LIKE ? ESCAPE '\\' OR number LIKE ? ESCAPE '\\'"
        " ORDER BY bought DESC, reference DESC LIMIT ? OFFSET ?", (like, like, like, PER_PAGE + 1, page * PER_PAGE),
    ).fetchall()
    lines = [
        tpl("""<tr><th scope="row"><a href="{h}">{r}</a></th><td>{who}</td><td class="when">{when}</td>
<td class="where">{place}</td><td class="sum">{sum}</td></tr>""",
            h=address(row["reference"]), r=row["reference"], who=tpl("{c} <small>{s}</small>", c=row["customer"], s=SHOPS[row["shop"]].name),
            when=ctx.when(row["bought"], "short"), place=_place(ctx, row), sum=t.money(row["total"]) if row["content"] else "")
        for row in rows[:PER_PAGE]
    ]
    around = [
        tpl('<a class="plain" href="{h}">{x}</a>', h=with_query("/orders", q=asked, page=number), x=t(key))
        for number, key, shown in ((page - 1, "list.newer", page > 0), (page + 1, "list.older", len(rows) > PER_PAGE)) if shown
    ]
    return layout(
        ctx, t("list.title"),
        tpl(
            """<div class="top"><h1>{title}</h1><form class="search" action="/orders" role="search"><label for="q">{label}</label>
<div><input id="q" name="q" value="{q}" maxlength="80">{button}</div></form></div>{table}{around}""",
            title=t("list.title"), label=t("list.search"), q=asked,
            around=tpl('<nav class="around" aria-label="{l}">{x}</nav>', l=t("list.pages"), x=around) if around else "",
            button=tpl('<button class="button">{i}<span>{x}</span></button>', i=icon("search"), x=t("list.find")),
            table=tpl(
                """<table class="list"><thead><tr><th scope="col">{a}</th><th scope="col">{b}</th><th scope="col">{c}</th>
<th scope="col">{d}</th><th scope="col" class="sum">{e}</th></tr></thead><tbody>{lines}</tbody></table>""",
                a=t("list.order"), b=t("list.customer"), c=t("list.bought"), d=t("list.software"), e=t("list.total"), lines=lines,
            ) if lines else tpl('<p class="soft">{x}</p>', x=t("list.none", q=asked) if asked else t("list.empty")),
        ),
        "nav.orders",
    )


def order(ctx: Context, row: sqlite3.Row, trouble: str = "") -> Safe:
    t = ctx.t
    content = Order.from_json(row["content"]) if row["content"] else None
    if row["state"] == "stopped":
        title, advice = problem(ctx, row)
        now = tpl('<div class="stopped"><div><h2>{t}</h2><p>{a}</p></div>{f}</div>', t=title, a=advice, f=actions(ctx, row))
    else:
        now = tpl('<div class="here"><p>{x}</p>{f}</div>', x=_whereabouts(ctx, row), f=actions(ctx, row))
    return layout(
        ctx, row["reference"],
        tpl(
            """<p class="back"><a href="/orders">{icon}{back}</a></p>
<header class="who"><h1>{title}</h1>{customer}</header>{trouble}{now}{lines}
<div class="after"><section><h2>{story_title}</h2><ol class="story">{story}</ol></section>
<section class="raw"><h2>{messages_title}</h2>{messages}</section></div>""",
            icon=icon("back"), back=t("order.back"), title=row["reference"] if content else t("order.message", reference=row["reference"]),
            customer=_customer(ctx, content) if content else "", now=now, lines=_lines(ctx, content) if content else "",
            trouble=tpl('<p class="message" role="alert">{x}</p>', x=trouble) if trouble else "",
            story_title=t("story.title"), story=_story(ctx, row["reference"]),
            messages_title=t("messages.title"), messages=_messages(ctx, row["reference"]),
        ),
    )


def _whereabouts(ctx: Context, row: sqlite3.Row) -> str:
    t = ctx.t
    if row["state"] == "waiting":
        return t("order.waiting")
    if row["state"] == "aside":
        return t("order." + row["reason"])
    waited = row["arrived"] - row["bought"]
    return t("order.arrived.once" if waited < 60 else "order.arrived", number=row["number"], length=ctx.lasted(waited))


def _customer(ctx: Context, content: Order) -> Safe:
    parts = [content.company, content.customer, content.address, content.email]
    return tpl("<p>{x}</p>", x=[tpl("<span>{x}</span>", x=part) for part in parts if part])


def _lines(ctx: Context, content: Order) -> Safe:
    """Each line of the shop, tied to the product of the software that it has become."""
    t, codes = ctx.t, flow.codes(ctx.conn)
    lines = []
    for line in content.lines:
        code = CODES.get(line.sku) or codes.get(line.sku)
        lines.append(tpl(
            """<tr><th scope="row">{name}</th><td class="tie{k}"><span>{sku}</span><i></i><span>{code}</span></td><td class="sum">{n}</td>
<td class="sum">{net}</td><td class="sum">{tax}</td><td class="sum">{total}</td></tr>""",
            name=line.name, k="" if code else " loose", sku="" if line.sku in CODES else line.sku, code=code or t("lines.unknown"),
            n=line.quantity, net=t.money(line.net), tax=t.money(line.tax), total=t.money(line.net + line.tax),
        ))
    gap = content.total - sum(line.net + line.tax for line in content.lines)
    if gap:
        lines.append(tpl('<tr><th scope="row">{x}</th><td></td><td></td><td></td><td></td><td class="sum">{g}</td></tr>',
                         x=t("lines.rounding"), g=t.money(gap)))
    return tpl(
        """<section class="lines"><h2>{title}</h2><table><thead><tr><th scope="col">{product}</th>
<th scope="col" class="tie"><span>{shop}</span><i></i><span>{software}</span></th>
<th scope="col" class="sum">{quantity}</th><th scope="col" class="sum">{net}</th>
<th scope="col" class="sum">{vat}</th><th scope="col" class="sum">{total}</th></tr></thead>
<tbody>{lines}</tbody><tfoot><tr><th scope="row" colspan="5">{total}</th><td class="sum">{sum}</td></tr></tfoot></table></section>""",
        title=t("lines.title"), product=t("lines.product"), shop=t("lines.shop"), software=t("lines.software"),
        quantity=t("lines.quantity"), net=t("lines.net"), vat=t("lines.vat"), total=t("lines.total"), lines=lines, sum=t.money(content.total),
    )


def _story(ctx: Context, reference: str) -> list[Safe]:
    t, steps = ctx.t, []
    for row in ctx.conn.execute("SELECT * FROM steps WHERE reference = ? ORDER BY id", (reference,)):
        what, values = row["what"], json.loads(row["details"])
        if what == "stopped":
            text = t("step.stopped", why=problem(ctx, {"reason": None, "details": row["details"]})[0])
        else:
            values |= {name: ctx.when(values[name]) for name in ("next",) if name in values}
            values |= {"shop": SHOPS[values["shop"]].name} if "shop" in values else {}
            text = t(f"step.received.{values['state']}" if what == "received" else "step." + what, **values)
        steps.append(tpl('<li class="{k}"><time>{at}</time><p>{x}</p></li>', at=ctx.when(row["at"], "short"), x=text,
                         k={"arrived": "tied", "found": "tied", "stopped": "knotted"}.get(what, "step")))
    return steps


def _messages(ctx: Context, reference: str) -> list[Safe]:
    messages = []
    for row in ctx.conn.execute("SELECT * FROM messages WHERE reference = ? ORDER BY id", (reference,)):
        try:
            body = json.dumps(json.loads(row["body"]), ensure_ascii=False, indent=2)
        except ValueError:
            body = row["body"]
        topic = ctx.t("messages.list") if row["topic"] == "list" else row["topic"]
        messages.append(tpl("<details><summary>{topic} <small>{when}</small></summary><pre>{body}</pre></details>",
                            topic=topic, when=ctx.when(row["received"], "short"), body=body))
    return messages


def error(ctx: Context, status: int) -> Safe:
    t = ctx.t
    text = t(f"error.{status}" if f"error.{status}" in t.texts else "error.other")
    return layout(ctx, t("error.title"), tpl(
        '<div class="lost"><h1>{title}</h1><p>{text}</p><p><a class="button" href="/">{back}</a></p></div>',
        title=t("error.title"), text=text, back=t("error.back"),
    ))
