"""What the two shops send, cut down to one order, and a management software that can be made to fail at will."""
import base64
import hashlib
import hmac
import json
from copy import deepcopy

import flow
import store
from software import Software

SECRET = b"secret for the tests"
NOON = 1798023600  # 23 December 2026, 12:00 in Paris
SHOPIFY = {
    "id": 5600000004811, "name": "#4811", "order_number": 4811, "created_at": "2026-12-23T12:00:00+01:00",
    "updated_at": "2026-12-23T12:00:00+01:00", "cancelled_at": None, "financial_status": "paid", "currency": "EUR",
    "taxes_included": True, "total_price": "277.00", "email": "lina.moulin@mail.example",
    "billing_address": {
        "first_name": "Lina", "last_name": "Moulin", "company": None, "address1": "40 rue de la Gare", "zip": "37000", "city": "Tours",
        "country_code": "FR",
    },
    "line_items": [{
        "sku": "CH-0142", "title": "Alba chair", "quantity": 2, "price": "129.00", "discount_allocations": [],
        "tax_lines": [{"title": "FR TVA", "rate": 0.2, "price": "43.00"}],
    }],
    "shipping_lines": [{
        "title": "Delivery", "price": "19.00", "discount_allocations": [], "tax_lines": [{"title": "FR TVA", "rate": 0.2, "price": "3.17"}],
    }],
}
WOOCOMMERCE = {
    "id": 91207, "number": "1207", "status": "processing", "currency": "EUR", "date_created_gmt": "2026-12-23T11:00:00",
    "date_modified_gmt": "2026-12-23T11:00:00", "total": "300.00",
    "billing": {
        "first_name": "Eva", "last_name": "Lind", "company": "Bureau Vertige", "address_1": "77 rue du Canal", "postcode": "75010",
        "city": "Paris", "country": "FR", "email": "eva.lind@mail.example",
    },
    "line_items": [{"sku": "alba-oak", "name": "Alba chair", "quantity": 2, "total": "215.00", "total_tax": "43.00"}],
    "shipping_lines": [{"method_title": "Carrier", "total": "35.00", "total_tax": "7.00"}], "fee_lines": [],
}


def shopify(number=4811, **changes):
    return {**deepcopy(SHOPIFY), "order_number": number, **changes}


def woocommerce(number=1207, **changes):
    return {**deepcopy(WOOCOMMERCE), "number": str(number), **changes}


def later(minutes):
    """The same day at noon, plus some minutes, as Shopify writes it."""
    return f"2026-12-23T{12 + minutes // 60:02d}:{minutes % 60:02d}:00+01:00"


def message(shop, content, identity="", secret=SECRET, topic="orders/create"):
    """A signed message: the function that reads its headers, and its body."""
    body = content if isinstance(content, bytes) else json.dumps(content, ensure_ascii=False).encode()
    signature = base64.b64encode(hmac.new(secret, body, hashlib.sha256).digest()).decode()
    headers = {
        "shopify": {"X-Shopify-Hmac-Sha256": signature, "X-Shopify-Topic": topic, "X-Shopify-Webhook-Id": identity},
        "woocommerce": {"X-WC-Webhook-Signature": signature, "X-WC-Webhook-Topic": topic, "X-WC-Webhook-Delivery-ID": identity},
    }[shop]
    return lambda name: headers.get(name, ""), body


class Stand_in:
    """The management software: what it holds, and what it answers next instead of doing its work."""

    def __init__(self):
        self.products = {"CH-0142": "Alba chair", "TB-0210": "Nil table"}
        self.documents, self.calls, self.troubles = [], [], []

    def call(self, method, url, headers, body, timeout):
        what = method + " " + url.partition("/api")[2]
        self.calls.append(what)
        if self.troubles:
            trouble = self.troubles.pop(0)
            answer = trouble(method, what, body) if callable(trouble) else trouble
            if isinstance(answer, BaseException):
                raise answer
            if answer:
                return answer
        return self.work(what, body)

    def work(self, what, body=None):
        if what == "GET /products":
            return reply(200, [{"code": code, "name": name} for code, name in self.products.items()])
        if what.startswith("GET /orders?reference="):
            return reply(200, [d for d in self.documents if d["reference"] == what.partition("=")[2]])
        if what.startswith("GET /orders?since="):
            return reply(200, [d for d in self.documents if d["date"] >= what.partition("=")[2]])
        document = {**json.loads(body), "number": f"CC-{len(self.documents) + 1}"}
        self.documents.append(document)
        return reply(201, {"number": document["number"]})

    def created(self):
        return [document["reference"] for document in self.documents]


def reply(status, content=None, **headers):
    if status >= 400:
        content = content or {"error": "sorry"}
    return status, {name.replace("_", "-"): value for name, value in headers.items()}.get, json.dumps(content).encode()


class Connector:
    """The whole way of an order, with a clock that the test moves."""

    def __init__(self, path=":memory:", office=None, now=NOON):
        self.conn, self.office, self.now, self.sent = store.connect(path), office or Stand_in(), now, 0
        self.software = Software("https://software.example/api", "key", self.office.call)
        store.learn(self.conn, products=self.office.products)
        self.conn.execute("INSERT OR IGNORE INTO codes VALUES ('alba-oak', 'CH-0142')")

    def tell(self, content, shop="shopify", identity=None, **more):
        self.sent += 1
        header, body = message(shop, content, identity or f"message-{self.sent}", **more)
        return flow.receive(self.conn, shop, header, body, SECRET, self.now)

    def work(self, minutes=0):
        """Let time go by, minute by minute, as the program does."""
        flow.work(self.conn, self.software, lambda: self.now)
        for _ in range(minutes):
            self.now += 60
            flow.work(self.conn, self.software, lambda: self.now)

    def order(self, reference="S-4811"):
        return store.order(self.conn, reference)

    def state(self, reference="S-4811"):
        row = self.order(reference)
        return (row["state"], row["reason"]) if row["reason"] else row["state"]

    def details(self, reference="S-4811"):
        return json.loads(self.order(reference)["details"])

    def story(self, reference="S-4811"):
        return [row[0] for row in self.conn.execute("SELECT what FROM steps WHERE reference = ? ORDER BY id", (reference,))]

    def count(self, table):
        return self.conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
