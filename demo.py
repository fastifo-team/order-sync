"""Orvane, an invented furniture maker: its two online shops, its management software, and all that can go wrong between them.

The shops write their messages in the formats of Shopify and WooCommerce, and sign them. The software answers through the
API described in software.py. The connector does not know that all this is played: it is the same code as for real.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import threading
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Callable
from urllib.parse import parse_qs, urlsplit

import flow
import store
from mapping import ZONE, euros
from software import Answer, Software, Unreachable
from sources import SHOPS, cents

SECRETS = {"shopify": b"played-secret-of-shopify", "woocommerce": b"played-secret-of-woocommerce"}
TOKEN = "played-token"
PRODUCTS = [  # code in the software and in the first shop, reference in the second one, price with VAT, name
    ("CH-0142", "alba-oak", 12900, ("Alba chair, oak", "Chaise Alba, chêne")),
    ("TB-0210", "nil-180", 69000, ("Nil table, 180 cm", "Table Nil, 180 cm")),
    ("LA-0077", "brume", 8900, ("Brume lamp", "Lampe Brume")),
    ("CO-0300", "cala-linen", 3490, ("Cala cushion, linen", "Coussin Cala, lin")),
    ("CH-0143", "alba-walnut", 14900, ("Alba chair, walnut", "Chaise Alba, noyer")),
    ("ET-0120", "rive", 24500, ("Rive shelf", "Étagère Rive")),
    ("TA-0031", "osso", 7900, ("Osso stool", "Tabouret Osso")),
    ("MI-0018", "pli", 11900, ("Pli mirror", "Miroir Pli")),
    ("TB-0209", "nil-140", 54000, ("Nil table, 140 cm", "Table Nil, 140 cm")),
]
NOVELTIES = [  # the shop has started to sell them under references that nobody has given to the connector
    ("BA-0044", "LUNE-2026", 38900, ("Lune bench", "Banc Lune")),
    ("FA-0052", "DUNE-2026", 45900, ("Dune armchair", "Fauteuil Dune")),
    ("LA-0081", "HALO-2026", 15900, ("Halo lamp", "Lampe Halo")),
]
PEOPLE = [
    ("Camille", "Roux", "14 rue des Lilas", "69003", "Lyon"), ("Hugo", "Lemoine", "3 rue du Port", "44000", "Nantes"),
    ("Inès", "Caron", "27 rue Haute", "59800", "Lille"), ("Maël", "Perrin", "8 rue du Moulin", "35000", "Rennes"),
    ("Louise", "Garnier", "51 rue des Vignes", "33000", "Bordeaux"), ("Adam", "Faure", "6 rue du Pont", "31000", "Toulouse"),
    ("Zoé", "Marchand", "19 rue des Tanneurs", "67000", "Strasbourg"), ("Noé", "Blanchet", "2 rue du Four", "34000", "Montpellier"),
    ("Jeanne", "Colin", "33 rue Neuve", "21000", "Dijon"), ("Tom", "Renaud", "12 rue des Alpes", "38000", "Grenoble"),
    ("Lina", "Moulin", "40 rue de la Gare", "37000", "Tours"),
]
COMPANIES = [
    ("Hôtel Marelle", "Claire", "Vasseur", "1 rue du Lac", "74000", "Annecy"),
    ("Café Pendule", "Paul", "Estève", "9 rue Basse", "13002", "Marseille"),
    ("Bureau Vertige", "Eva", "Lind", "77 rue du Canal", "75010", "Paris"),
    ("Cantine Ricochet", "Sami", "Benoît", "5 rue des Halles", "87000", "Limoges"),
    ("Librairie Passerelle", "Anne", "Kervel", "16 rue du Quai", "29200", "Brest"),
]
# The day before, told in hours: when customers bought, and what went wrong.
PURCHASES = """
    14:12 14:31 14:58 15:22 15:47 16:20 16:41 17:12 17:33 17:58 18:15 18:34 18:49 19:06 19:19 19:31 19:44 20:02 20:11 20:24
    20:38 20:49 21:03 21:17 21:28 21:41 21:55 22:08 22:21 22:47 23:15 23:52 00:31 01:14 06:02 06:31 07:20 07:55 08:24 08:51
    09:12 09:26 09:48 10:15 10:37 10:58 11:21 11:52 12:08 12:19 12:33 12:47 13:05 13:20 13:41 13:58
""".split()
EVENTS = {
    "17:12": "stumbles", "19:31": "lost", "21:52": "silent", "06:45": "back", "07:00": "compare", "09:26": "novelty",
    "11:40": "cancel", "13:20": "unpaid",
}
START_AT = time(14, 5)  # when the visitor arrives


# ---------------------------------------------------------------- the shops


def signed(secret: bytes, body: bytes) -> str:
    return base64.b64encode(hmac.new(secret, body, hashlib.sha256).digest()).decode()


def part(amount: int, rate: int, whole: int) -> int:
    """`rate` hundredths of an amount, rounded to the nearest cent."""
    return (2 * amount * rate + whole) // (2 * whole)


class Shop:
    """What both have in common: numbers that follow each other, and a list of orders."""

    def __init__(self, kind: str, language: int, number: int):
        self.kind, self.language, self.number, self.sent = kind, language, number, 0
        self.orders: list[dict] = []

    def buy(self, at: int, items: list[tuple[tuple, int]], paid: bool = True) -> dict:
        self.number += 1
        order = self.write(at, items, paid)
        self.orders.append(order)
        return order

    def message(self, order: dict, topic: str, secret: bytes = b"") -> tuple[Callable[[str], str], bytes]:
        """The headers and the body, as the connector will receive them."""
        self.sent += 1
        source, body = SHOPS[self.kind], json.dumps(order, ensure_ascii=False).encode()
        headers = {source.topic: topic, source.signature: signed(secret or SECRETS[self.kind], body)}
        if source.message:
            headers[source.message] = hashlib.md5(f"{self.kind} {self.sent}".encode()).hexdigest()
        return lambda name: headers.get(name, ""), body


class Shopify(Shop):
    def write(self, at: int, items: list, paid: bool) -> dict:
        first, last, street, zip, city = PEOPLE[self.number % len(PEOPLE)]
        goods, when = sum(product[2] * n for product, n in items), datetime.fromtimestamp(at, ZONE).isoformat()
        shipping = 0 if goods >= 30000 else 1900

        def item(title: str, price: int, n: int = 1, **more) -> dict:
            taxes = [{"title": "FR TVA", "rate": 0.2, "price": euros(part(price * n, 20, 120))}]
            return {"title": title, "price": euros(price), "discount_allocations": [], "tax_lines": taxes, **more}

        return {
            "id": 5600000000000 + self.number, "name": f"#{self.number}", "order_number": self.number,
            "created_at": when, "updated_at": when, "cancelled_at": None, "financial_status": "paid" if paid else "pending",
            "currency": "EUR", "taxes_included": True, "total_price": euros(goods + shipping),
            "email": f"{first}.{last}@mail.example".lower(),
            "billing_address": {"first_name": first, "last_name": last, "company": None, "address1": street, "zip": zip, "city": city,
                                "country_code": "FR"},
            "line_items": [item(p[3][self.language], p[2], n, sku=p[0] if p in PRODUCTS else p[1], quantity=n) for p, n in items],
            "shipping_lines": [item(("Delivery", "Livraison")[self.language], shipping)],
        }

    def cancel(self, order: dict, at: int) -> None:
        order.update(cancelled_at=datetime.fromtimestamp(at, ZONE).isoformat(), updated_at=datetime.fromtimestamp(at, ZONE).isoformat())


class WooCommerce(Shop):
    def write(self, at: int, items: list, paid: bool) -> dict:
        company, first, last, street, zip, city = COMPANIES[self.number % len(COMPANIES)]
        when = datetime.fromtimestamp(at, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")

        def item(net: int, **more) -> dict:
            return {"total": euros(net), "total_tax": euros(part(net, 20, 100)), **more}

        lines = [item(part(p[2] * n, 100, 120), sku=p[1], name=p[3][self.language], quantity=n) for p, n in items]
        shipping = [item(3500, method_title=("Carrier", "Transporteur")[self.language])]
        return {
            "id": 90000 + self.number, "number": str(self.number), "status": "processing" if paid else "on-hold", "currency": "EUR",
            "date_created_gmt": when, "date_modified_gmt": when,
            "total": euros(sum(cents(x["total"]) + cents(x["total_tax"]) for x in lines + shipping)),
            "billing": {"first_name": first, "last_name": last, "company": company, "address_1": street, "postcode": zip, "city": city,
                        "country": "FR", "email": f"{first}.{last}@mail.example".lower()},
            "line_items": lines, "shipping_lines": shipping, "fee_lines": [],
        }

    def cancel(self, order: dict, at: int) -> None:
        order.update(status="cancelled", date_modified_gmt=datetime.fromtimestamp(at, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S"))


# ---------------------------------------------------------------- the management software


class Office:
    """A few documents in memory, behind the same kind of API as a real one."""

    def __init__(self, products: dict[str, str]):
        self.products, self.documents = products, []
        self.silent = self.loses_answer = False
        self.stumbles = 0

    def call(self, method: str, url: str, headers: dict, body: bytes | None, timeout: float) -> Answer:
        if self.silent:
            raise Unreachable("timed out")
        status, content = self.answer(method, urlsplit(url), headers, json.loads(body) if body else {})
        if self.loses_answer and method == "POST":
            self.loses_answer = False
            raise Unreachable("connection reset")
        return status, {}.get, json.dumps(content).encode()

    def answer(self, method: str, url, headers: dict, document: dict) -> tuple[int, object]:
        if headers["Authorization"] != "Bearer " + TOKEN:
            return 401, {"error": "Unknown key"}
        if url.path.endswith("/products"):
            return 200, [{"code": code, "name": name} for code, name in self.products.items()]
        if method == "GET":
            asked = parse_qs(url.query)
            reference, since = asked.get("reference", [""])[0], asked.get("since", [""])[0]
            return 200, [d for d in self.documents if (d["reference"] == reference if reference else d["date"] >= since)]
        if self.stumbles:
            self.stumbles -= 1
            return 500, {"error": "Internal error"}
        unknown = [line["code"] for line in document["lines"] if line["code"] not in {*self.products, "PORT", "FRAIS", "ARRONDI"}]
        if unknown:
            return 422, {"error": f"Unknown product {unknown[0]}"}
        document["number"] = f"CC26-{2381 + len(self.documents):05d}"
        self.documents.append(document)
        return 201, {"number": document["number"]}


# ---------------------------------------------------------------- the company


class Company:
    """Plays the day before minute by minute, then lets the visitor play. Its clock only moves when something happens."""

    def __init__(self, database: Path, today: date, language: str = "en"):
        code = ("en", "fr").index(language)
        self.lock = threading.RLock()
        self.conn = store.connect(database, shared=True)
        self.shops = {"shopify": Shopify("shopify", code, 4810), "woocommerce": WooCommerce("woocommerce", code, 1206)}
        self.office = Office({p[0]: p[3][code] for p in sorted(PRODUCTS + NOVELTIES)})
        self.software = Software("https://software.example/api", TOKEN, self.office.call)
        self.bought = 0
        self.arrival = int(datetime.combine(today, START_AT, ZONE).timestamp())
        self.now = self.arrival - 24 * 3600
        store.learn(self.conn, start=self.now, products=self.software.products())
        self.conn.executemany("INSERT INTO codes VALUES (?, ?)", [(p[1], p[0]) for p in PRODUCTS])
        self.live_the_day_before()

    def live_the_day_before(self) -> None:
        while self.now < self.arrival:
            self.wait(1)
            minute = f"{datetime.fromtimestamp(self.now, ZONE):%H:%M}"
            event = EVENTS.get(minute, "")
            if event in ("silent", "back"):
                self.office.silent = event == "silent"
            elif event == "compare":
                self.compare_lists()
            elif event == "cancel":
                self.cancel_last(4)
            if minute in PURCHASES:
                self.office.stumbles = 2 if event == "stumbles" else 0
                self.purchase(novelty=event == "novelty", paid=event != "unpaid", told=event != "lost")

    # What happens in the company

    def wait(self, minutes: int) -> None:
        for _ in range(minutes):
            self.now += 60
            self.work()

    def work(self) -> None:
        with self.lock:
            flow.work(self.conn, self.software, lambda: self.now)

    def purchase(self, novelty: bool = False, paid: bool = True, told: bool = True) -> tuple[str, dict, str]:
        self.bought += 1
        n = self.bought
        shop = self.shops["woocommerce" if n % 3 == 0 else "shopify"]
        items = [(PRODUCTS[n * 4 % 9], 1 + n % 2 if n % 3 else 4 + n % 5)]
        if n % 4 == 1:
            items.append((PRODUCTS[(n * 4 + 3) % 9], 1))
        if novelty:
            shop, items = self.shops["shopify"], [(NOVELTIES[self.novelty()], 1)]
        order = shop.buy(self.now, items, paid)
        if told:
            self.tell(shop, order, "orders/create" if shop.kind == "shopify" else "order.created")
            self.work()
        return shop.kind, order, SHOPS[shop.kind].read(order).reference

    def novelty(self) -> int:
        """The first one that the connector has not learned yet."""
        known = flow.codes(self.conn)
        return next((i for i, p in enumerate(NOVELTIES) if p[1] not in known), 0)

    def tell(self, shop: Shop, order: dict, topic: str, secret: bytes = b"") -> str | None:
        header, body = shop.message(order, topic, secret)
        return flow.receive(self.conn, shop.kind, header, body, SECRETS[shop.kind], self.now)

    def compare_lists(self) -> dict:
        since = datetime.fromtimestamp(self.now, ZONE).date() - timedelta(days=2)
        orders = [(kind, order) for kind, shop in self.shops.items() for order in shop.orders]
        try:
            return flow.compare(self.conn, orders, self.software, since, self.now)
        finally:
            self.work()

    def cancel_last(self, ago: int = 1) -> str | None:
        """A customer changes their mind about an order that the software already has."""
        rows = self.conn.execute(
            "SELECT * FROM orders WHERE state = 'arrived' ORDER BY arrived DESC, bought DESC LIMIT ?", (ago,)
        ).fetchall()
        if not rows:
            return None
        shop = self.shops[rows[-1]["shop"]]
        order = next(o for o in shop.orders if SHOPS[shop.kind].read(o).reference == rows[-1]["reference"])
        shop.cancel(order, self.now)
        return self.tell(shop, order, "orders/cancelled" if shop.kind == "shopify" else "order.updated")

    # What the visitor can try. Each one gives back the sentence to show: a key of texts.py and its blanks.

    def buy(self) -> dict:
        self.wait(25 if self.office.silent else 5)  # a breakdown lasts: time goes faster
        return self.outcome(self.purchase()[2])

    def novelty_sold(self) -> dict:
        self.wait(5)
        return self.outcome(self.purchase(novelty=True)[2])

    def outcome(self, reference: str) -> dict:
        row = store.order(self.conn, reference)
        key = {"arrived": "arrived", "waiting": "waits", "stopped": "stopped"}[row["state"]]
        silence = self.conn.execute("SELECT started FROM silences WHERE ended IS NULL").fetchone()
        return {"key": "said." + key, "reference": reference, "number": row["number"], "since": silence and silence[0]}

    def stop(self) -> dict:
        self.wait(5)
        self.office.silent = True
        return {"key": "said.stop"}

    def start(self) -> dict:
        self.wait(5)
        self.office.silent, back, waiting = False, self.now, self.waiting()
        while store.fact(self.conn, "closed_until") and self.now < back + 3600:
            self.wait(1)
        return {"key": "said.start" if waiting else "said.start.none", "back": back, "at": self.now, "n": waiting}

    def waiting(self) -> int:
        return self.conn.execute("SELECT count(*) FROM orders WHERE state = 'waiting'").fetchone()[0]

    def lose_answer(self) -> dict:
        self.wait(5)
        if self.office.silent:
            return self.outcome(self.purchase()[2])
        self.office.loses_answer = True
        reference = self.purchase()[2]
        self.wait(2)
        return {**self.outcome(reference), "key": "said.answer"}

    def tell_twice(self) -> dict:
        self.wait(5)
        kind, order, reference = self.purchase()
        shop = self.shops[kind]
        shop.sent -= 1  # exactly the same message, down to its number
        self.now += 20
        self.tell(shop, order, "orders/create" if kind == "shopify" else "order.created")
        return {**self.outcome(reference), "key": "said.twice"}

    def lose_message(self) -> dict:
        self.wait(5)
        return {"key": "said.lost", "missing": self.purchase(told=False)[2]}

    def compare(self) -> dict:
        self.wait(1)
        try:
            result = self.compare_lists()
        except Unreachable:
            return {"key": "said.compare.silent"}
        return {"key": "said.compare", **result}

    def cancel(self) -> dict:
        self.wait(5)
        reference = self.cancel_last()
        return {"key": "said.cancel", "reference": reference} if reference else {"key": "said.cancel.none"}

    def forge(self) -> dict:
        self.wait(1)
        shop = self.shops["shopify"]
        order = shop.write(self.now, [(PRODUCTS[1], 9)], True)
        try:
            self.tell(shop, {**order, "order_number": 9999}, "orders/create", secret=b"guessed")
        except flow.Forged:
            return {"key": "said.forged"}
        raise AssertionError("A forged message was accepted.")


TRIES = {  # the name in the address -> what it does
    "buy": Company.buy, "stop": Company.stop, "start": Company.start, "answer": Company.lose_answer, "twice": Company.tell_twice,
    "lose": Company.lose_message, "compare": Company.compare, "novelty": Company.novelty_sold, "cancel": Company.cancel,
    "forge": Company.forge,
}
