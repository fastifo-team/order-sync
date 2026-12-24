"""From the order of the shop to the document of the management software. A doubt stops the order: better late than wrong."""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sources import FEE, SHIPPING, Line, Order

try:
    ZONE = ZoneInfo("Europe/Paris")  # an order of 31 December at 23:30 belongs to that year, whatever the clock of the shop says
except ZoneInfoNotFoundError:
    raise SystemExit("Windows has no list of time zones. To add it: pip install tzdata") from None
RATES = [Decimal(rate) for rate in ("20", "10", "5.5", "2.1", "0")]
CODES = {SHIPPING: "PORT", FEE: "FRAIS"}  # how the software calls what is not a product
ROUNDING = "ARRONDI"


class Stop(Exception):
    """This order needs a person. `reason` is one of those in texts.py, `details` fill its blanks."""

    def __init__(self, reason: str, **details):
        super().__init__(reason)
        self.reason, self.details = reason, details


def euros(value: int) -> str:
    return f"{Decimal(value) / 100:.2f}"


def rate_of(line: Line) -> Decimal:
    """The shops round the tax once per article: the closest rate is the right one if it explains it to one cent per article."""
    rate = min(RATES, key=lambda rate: abs(line.net * rate / 100 - line.tax))
    if abs(line.net * rate / 100 - line.tax) > line.quantity:
        raise Stop("vat", name=line.name, net=line.net, tax=line.tax)
    return rate


def translate(order: Order, codes: dict[str, str]) -> dict:
    """`codes` gives the code of the software for each reference of the shop."""
    if order.currency != "EUR":
        raise Stop("currency", currency=order.currency)
    lines = []
    for line in order.lines:
        code = CODES.get(line.sku) or codes.get(line.sku)
        if not code:
            raise Stop("unknown", sku=line.sku, name=line.name)
        lines.append({
            "code": code, "label": line.name, "quantity": line.quantity, "net": euros(line.net), "vat": f"{rate_of(line)}",
        })
    net, tax = sum(line.net for line in order.lines), sum(line.tax for line in order.lines)
    gap = order.total - net - tax
    if abs(gap) > len(order.lines):  # one cent per line at most is the rounding of the shop
        raise Stop("sums", total=order.total, found=net + tax)
    if gap:
        lines.append({"code": ROUNDING, "label": "", "quantity": 1, "net": euros(gap), "vat": "0"})
    return {
        "reference": order.reference,
        "date": f"{datetime.fromtimestamp(order.bought, ZONE):%Y-%m-%d}",
        "customer": {"name": order.company or order.customer, "contact": order.customer, "email": order.email, "address": order.address},
        "lines": lines, "net": euros(net + gap), "vat": euros(tax), "total": euros(order.total),
    }
