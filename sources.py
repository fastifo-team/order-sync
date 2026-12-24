"""What the online shops send. Shopify and WooCommerce each have their format: both are read into the same simple order.

Amounts are kept in cents, without tax on one side and the tax on the other, because the two shops do not agree:
Shopify gives the prices as the customer sees them, WooCommerce always gives them without tax.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Callable

SHIPPING, FEE = "*shipping", "*fee"  # lines that are not products
STATES = ("unpaid", "paid", "cancelled")  # in the order in which they happen


class Unreadable(ValueError):
    """The message comes from the shop, but it is not an order that we understand."""


@dataclass(frozen=True)
class Line:
    sku: str  # its reference in the shop, or its name when it has none
    name: str
    quantity: int
    net: int
    tax: int


@dataclass(frozen=True)
class Order:
    reference: str  # S-1042: the same everywhere, from the shop to the accounts
    shop: str
    state: str  # one of STATES
    bought: int
    changed: int  # last change at the shop: an older message never replaces a newer one
    currency: str
    total: int
    lines: tuple[Line, ...]
    customer: str
    company: str
    email: str
    address: str

    def newer_than(self, known: Order) -> bool:
        """The clocks of the shops only count seconds: two changes in the same second are told apart by the state."""
        here, there = (self.changed, STATES.index(self.state)), (known.changed, STATES.index(known.state))
        return here > there or (here == there and self != known)

    def differences(self, other: Order) -> list[str]:
        """What a person would have to correct in the software."""
        fields = {"state": ("state",), "lines": ("lines", "total", "currency"), "buyer": ("customer", "company", "email", "address")}
        return [name for name, parts in fields.items() if any(getattr(self, part) != getattr(other, part) for part in parts)]

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False)

    @staticmethod
    def from_json(text: str) -> Order:
        content = json.loads(text)
        content["lines"] = tuple(Line(**line) for line in content["lines"])
        return Order(**content)


def cents(amount: str | None) -> int:
    value = Decimal(amount or "0") * 100
    if value != value.to_integral_value():
        raise Unreadable(f"{amount} is not an amount in cents.")
    return int(value)


def moment(text: str) -> int:
    """Shopify writes the time zone, WooCommerce does not and means Greenwich."""
    date = datetime.fromisoformat(text.replace("Z", "+00:00"))
    return int((date if date.tzinfo else date.replace(tzinfo=timezone.utc)).timestamp())


def joined(*parts: str | None, by: str = " ") -> str:
    return by.join(part.strip() for part in parts if part and part.strip())


# ---------------------------------------------------------------- Shopify


def read_shopify(content: dict) -> Order:
    def line(sku: str, name: str, quantity: int, item: dict) -> Line:
        price = cents(item["price"]) * quantity - sum(cents(d["amount"]) for d in item.get("discount_allocations") or [])
        tax = sum(cents(t["price"]) for t in item.get("tax_lines") or [])
        return Line(sku, name, quantity, price - tax if content["taxes_included"] else price, tax)

    lines = [line(item["sku"] or item["title"], item["title"], item["quantity"], item) for item in content["line_items"]]
    lines += [line(SHIPPING, item["title"], 1, item) for item in content.get("shipping_lines") or []]
    buyer = content.get("billing_address") or content.get("shipping_address") or content.get("customer") or {}
    money = content["financial_status"]
    if content.get("cancelled_at") or money in ("refunded", "voided"):
        state = "cancelled"
    else:
        state = "paid" if money in ("paid", "partially_refunded") else "unpaid"
    return Order(
        f"S-{content['order_number']}", "shopify", state, moment(content["created_at"]), moment(content["updated_at"]),
        content["currency"], cents(content["total_price"]), tuple(lines),
        joined(buyer.get("first_name"), buyer.get("last_name")), buyer.get("company") or "", content.get("email") or "",
        joined(buyer.get("address1"), joined(buyer.get("zip"), buyer.get("city")), buyer.get("country_code"), by=", "),
    )


# ---------------------------------------------------------------- WooCommerce


def read_woocommerce(content: dict) -> Order:
    def extra(kind: str, item: dict, name: str) -> Line:
        return Line(kind, item[name], 1, cents(item["total"]), cents(item["total_tax"]))

    lines = [
        Line(item["sku"] or item["name"], item["name"], item["quantity"], cents(item["total"]), cents(item["total_tax"]))
        for item in content["line_items"]
    ]
    lines += [extra(SHIPPING, item, "method_title") for item in content.get("shipping_lines") or []]
    lines += [extra(FEE, item, "name") for item in content.get("fee_lines") or []]
    buyer, status = content["billing"], content["status"]
    state = {"processing": "paid", "completed": "paid", "cancelled": "cancelled", "refunded": "cancelled"}.get(status, "unpaid")
    return Order(
        f"W-{content['number']}", "woocommerce", state, moment(content["date_created_gmt"]), moment(content["date_modified_gmt"]),
        content["currency"], cents(content["total"]), tuple(lines),
        joined(buyer.get("first_name"), buyer.get("last_name")), buyer.get("company") or "", buyer.get("email") or "",
        joined(buyer.get("address_1"), joined(buyer.get("postcode"), buyer.get("city")), buyer.get("country"), by=", "),
    )


# ---------------------------------------------------------------- what both have in common


@dataclass(frozen=True)
class Shop:
    name: str
    signature: str  # the header that holds it
    topic: str
    message: str  # the header that identifies a message; empty when the shop has none that can be trusted
    reader: Callable[[dict], Order]

    def genuine(self, header: Callable[[str], str], body: bytes, secret: bytes) -> bool:
        """Both sign the exact bytes of the message with a secret that only they and we know."""
        expected = base64.b64encode(hmac.new(secret, body, hashlib.sha256).digest())
        return hmac.compare_digest(header(self.signature).encode(), expected)

    def identify(self, header: Callable[[str], str], body: bytes) -> str:
        """The same for the same message sent twice, different for two messages."""
        given = header(self.message) if self.message else ""
        return given or hashlib.sha256(header(self.topic).encode() + b"\n" + body).hexdigest()

    def read(self, content: dict) -> Order:
        try:
            order = self.reader(content)
        except Unreadable:
            raise
        except (KeyError, TypeError, AttributeError, ValueError, InvalidOperation) as error:
            raise Unreadable(f"{type(error).__name__}: {error}") from None
        if not order.lines or any(line.quantity < 1 for line in order.lines):
            raise Unreadable("This order has no lines.")
        return order


SHOPS = {
    "shopify": Shop("Shopify", "X-Shopify-Hmac-Sha256", "X-Shopify-Topic", "X-Shopify-Webhook-Id", read_shopify),
    # The delivery number of WooCommerce is made from the second it leaves: two messages can have the same.
    "woocommerce": Shop("WooCommerce", "X-WC-Webhook-Signature", "X-WC-Webhook-Topic", "", read_woocommerce),
}
