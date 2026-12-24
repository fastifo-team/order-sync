"""What the shops write, and what becomes of it for the management software."""
import os
import time
import unittest
from dataclasses import replace
from unittest import mock

from mapping import Stop, translate
from sources import SHOPS, Unreadable
from tests.samples import NOON, SECRET, later, message, shopify, woocommerce

CODES = {"CH-0142": "CH-0142", "alba-oak": "CH-0142"}


def read(content, shop="shopify"):
    return SHOPS[shop].read(content)


def with_line(**changes):
    content = shopify()
    content["line_items"][0].update(changes)
    return content


class Reading(unittest.TestCase):
    def test_shopify_gives_prices_with_vat_and_they_are_taken_apart(self):
        order = read(shopify())
        self.assertEqual((order.reference, order.state, order.total, order.bought), ("S-4811", "paid", 27700, NOON))
        self.assertEqual([(line.sku, line.quantity, line.net, line.tax) for line in order.lines],
                         [("CH-0142", 2, 21500, 4300), ("*shipping", 1, 1583, 317)])
        self.assertEqual((order.customer, order.company, order.address), ("Lina Moulin", "", "40 rue de la Gare, 37000 Tours, FR"))

    def test_a_shopify_shop_can_also_give_its_prices_without_vat(self):
        content = with_line(price="107.50")
        content["shipping_lines"], content["taxes_included"], content["total_price"] = [], False, "258.00"
        self.assertEqual([(line.net, line.tax) for line in read(content).lines], [(21500, 4300)])

    def test_discounts_are_taken_off_the_line_they_belong_to(self):
        content = with_line(discount_allocations=[{"amount": "25.80"}, {"amount": "6.00"}], tax_lines=[{"price": "37.70"}])
        content["shipping_lines"][0].update(discount_allocations=[{"amount": "19.00"}], tax_lines=[])
        self.assertEqual([(line.net, line.tax) for line in read(content).lines], [(18850, 3770), (0, 0)])

    def test_several_taxes_on_a_line_are_added_up(self):
        self.assertEqual(read(with_line(tax_lines=[{"price": "40.00"}, {"price": "3.00"}])).lines[0].tax, 4300)

    def test_woocommerce_gives_prices_without_vat_and_the_time_of_greenwich(self):
        order = read(woocommerce(), "woocommerce")
        self.assertEqual((order.reference, order.state, order.total, order.bought), ("W-1207", "paid", 30000, NOON))
        self.assertEqual([(line.sku, line.net, line.tax) for line in order.lines], [("alba-oak", 21500, 4300), ("*shipping", 3500, 700)])
        self.assertEqual((order.company, order.customer), ("Bureau Vertige", "Eva Lind"))

    @unittest.skipUnless(hasattr(time, "tzset"), "only on Unix")
    def test_the_clock_of_the_machine_does_not_matter(self):
        self.addCleanup(time.tzset)
        with mock.patch.dict(os.environ, TZ="America/New_York"):
            time.tzset()
            self.assertEqual((read(shopify()).bought, read(woocommerce(), "woocommerce").bought), (NOON, NOON))

    def test_fees_of_woocommerce_are_lines_too(self):
        order = read(woocommerce(fee_lines=[{"name": "Gift wrapping", "total": "5.00", "total_tax": "1.00"}]), "woocommerce")
        self.assertEqual((order.lines[-1].sku, order.lines[-1].name, order.lines[-1].net), ("*fee", "Gift wrapping", 500))

    def test_only_paid_orders_are_paid(self):
        for status, state in {"paid": "paid", "partially_refunded": "paid", "pending": "unpaid", "authorized": "unpaid", "partially_paid": "unpaid",
                              "refunded": "cancelled", "voided": "cancelled"}.items():
            self.assertEqual(read(shopify(financial_status=status)).state, state, status)
        self.assertEqual(read(shopify(cancelled_at=later(5))).state, "cancelled")
        for status, state in {"processing": "paid", "completed": "paid", "pending": "unpaid", "on-hold": "unpaid", "failed": "unpaid",
                              "cancelled": "cancelled", "refunded": "cancelled"}.items():
            self.assertEqual(read(woocommerce(status=status), "woocommerce").state, state, status)

    def test_an_order_without_a_billing_address_takes_the_delivery_one(self):
        content = shopify()
        content["shipping_address"] = {**content.pop("billing_address"), "first_name": "Tom"}
        self.assertEqual(read(content).customer, "Tom Moulin")
        self.assertEqual(read({**shopify(), "billing_address": None}).customer, "")

    def test_a_product_without_a_reference_is_known_by_its_name(self):
        self.assertEqual(read(with_line(sku="")).lines[0].sku, "Alba chair")
        self.assertEqual(read(with_line(sku=None)).lines[0].sku, "Alba chair")

    def test_what_is_not_an_order_is_said_to_be_unreadable(self):
        broken = [
            {}, [], "text", None, {"id": 4811}, shopify(line_items=None), shopify(total_price="a lot"), shopify(created_at="yesterday"),
            shopify(total_price="277.005"), shopify(total_price="NaN"), shopify(line_items=[], shipping_lines=[]), with_line(quantity=0),
        ]
        for content in broken:
            with self.assertRaises(Unreadable, msg=str(content)[:80]):
                read(content)


class Signature(unittest.TestCase):
    def genuine(self, shop, header, body, secret=SECRET):
        return SHOPS[shop].genuine(header, body, secret)

    def test_only_the_shop_can_sign(self):
        for shop in SHOPS:
            header, body = message(shop, shopify())
            self.assertTrue(self.genuine(shop, header, body), shop)
            self.assertFalse(self.genuine(shop, header, body + b" "), shop)
            self.assertFalse(self.genuine(shop, header, body, b"another secret"), shop)
            self.assertFalse(self.genuine(shop, lambda name: "", body), shop)
            self.assertFalse(self.genuine(shop, lambda name: "é" * 44, body), shop)

    def test_shopify_numbers_its_messages(self):
        shop = SHOPS["shopify"]
        first, second = message("shopify", shopify(), "a"), message("shopify", shopify(), "b")
        self.assertEqual(shop.identify(*first), "a")
        self.assertNotEqual(shop.identify(*first), shop.identify(*second))

    def test_the_numbers_of_woocommerce_are_not_trusted_because_two_messages_can_share_one(self):
        shop = SHOPS["woocommerce"]
        first, second = message("woocommerce", woocommerce(1207), "same"), message("woocommerce", woocommerce(1208), "same")
        self.assertNotEqual(shop.identify(*first), shop.identify(*second))
        self.assertEqual(shop.identify(*first), shop.identify(*message("woocommerce", woocommerce(1207), "other")))


class Versions(unittest.TestCase):
    def test_the_latest_change_wins(self):
        before, after = read(shopify()), read(shopify(updated_at=later(1), email="other@mail.example"))
        self.assertTrue(after.newer_than(before))
        self.assertFalse(before.newer_than(after))
        self.assertFalse(before.newer_than(before))

    def test_in_the_same_second_paid_comes_after_unpaid_and_cancelled_after_paid(self):
        unpaid, paid = read(shopify(financial_status="pending")), read(shopify())
        cancelled = read(shopify(financial_status="refunded"))
        self.assertTrue(paid.newer_than(unpaid) and cancelled.newer_than(paid))
        self.assertFalse(unpaid.newer_than(paid) or paid.newer_than(cancelled))

    def test_what_has_changed_is_named(self):
        order = read(shopify())
        self.assertEqual(replace(order, changed=1).differences(order), [])
        self.assertEqual(replace(order, state="cancelled").differences(order), ["state"])
        self.assertEqual(replace(order, total=1, email="x").differences(order), ["lines", "buyer"])


class Document(unittest.TestCase):
    def translate(self, content, shop="shopify", codes=None):
        return translate(read(content, shop), codes or CODES)

    def stops(self, content, shop="shopify", codes=None):
        with self.assertRaises(Stop) as stop:
            self.translate(content, shop, codes)
        return stop.exception.reason, stop.exception.details

    def test_both_shops_end_up_as_the_same_kind_of_document(self):
        self.assertEqual(self.translate(woocommerce(), "woocommerce"), {
            "reference": "W-1207", "date": "2026-12-23",
            "customer": {"name": "Bureau Vertige", "contact": "Eva Lind", "email": "eva.lind@mail.example",
                         "address": "77 rue du Canal, 75010 Paris, FR"},
            "lines": [{"code": "CH-0142", "label": "Alba chair", "quantity": 2, "net": "215.00", "vat": "20"},
                      {"code": "PORT", "label": "Carrier", "quantity": 1, "net": "35.00", "vat": "20"}],
            "net": "250.00", "vat": "50.00", "total": "300.00",
        })
        document = self.translate(shopify())
        self.assertEqual((document["net"], document["vat"], document["total"]), ("230.83", "46.17", "277.00"))
        self.assertEqual(document["customer"]["name"], "Lina Moulin")

    def test_the_year_is_the_one_of_the_company_not_the_one_of_greenwich(self):
        self.assertEqual(self.translate(woocommerce(date_created_gmt="2026-12-31T23:30:00"), "woocommerce")["date"], "2027-01-01")

    def test_the_rate_is_found_from_the_amounts(self):
        for price, tax, rate in (("105.50", "5.50", "5.5"), ("110.00", "10.00", "10"), ("102.10", "2.10", "2.1"), ("100.00", "0.00", "0")):
            content = with_line(price=price, quantity=1, tax_lines=[{"price": tax}])
            content["shipping_lines"], content["total_price"] = [], price
            self.assertEqual(self.translate(content)["lines"][0]["vat"], rate)

    def test_an_unknown_rate_stops_the_order(self):
        content = with_line(quantity=1, price="121.00", tax_lines=[{"price": "21.00"}])  # Belgium
        content["shipping_lines"], content["total_price"] = [], "121.00"
        self.assertEqual(self.stops(content), ("vat", {"name": "Alba chair", "net": 10000, "tax": 2100}))

    def test_the_rounding_of_the_shop_gets_its_own_line_and_the_total_is_what_was_paid(self):
        document = self.translate(shopify(total_price="276.98"))
        self.assertEqual(document["lines"][-1], {"code": "ARRONDI", "label": "", "quantity": 1, "net": "-0.02", "vat": "0"})
        self.assertEqual((document["net"], document["vat"], document["total"]), ("230.81", "46.17", "276.98"))

    def test_more_than_a_rounding_stops_the_order(self):
        self.assertEqual(self.stops(shopify(total_price="277.03")), ("sums", {"total": 27703, "found": 27700}))

    def test_another_currency_stops_the_order(self):
        self.assertEqual(self.stops(shopify(currency="CHF")), ("currency", {"currency": "CHF"}))

    def test_an_unknown_product_stops_the_order(self):
        self.assertEqual(self.stops(with_line(sku="NEW", title="Lune bench")), ("unknown", {"sku": "NEW", "name": "Lune bench"}))
        self.assertEqual(self.stops(shopify(), codes={"": "CH-0142"})[0], "unknown")


if __name__ == "__main__":
    unittest.main()
