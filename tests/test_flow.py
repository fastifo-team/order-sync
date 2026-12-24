"""The way of an order. Each test is something that happens for real between a shop and a management software."""
import json
import sqlite3
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

import flow
import store
from software import Failed, Unreachable
from tests.samples import NOON, Connector, later, message, reply, shopify, woocommerce

SILENCE = Unreachable("timed out")


class FlowTest(unittest.TestCase):
    def setUp(self):
        self.c = Connector()
        self.office = self.c.office
        self.addCleanup(self.c.conn.close)

    def arrive(self, number=4811, **changes):
        reference = self.c.tell(shopify(number, **changes))
        self.c.work()
        self.assertEqual(self.c.state(reference), "arrived")
        return reference


class Received(FlowTest):
    def test_a_paid_order_goes_straight_to_the_software(self):
        self.assertEqual(self.c.tell(shopify()), "S-4811")
        self.assertEqual(self.c.state(), "waiting")
        self.c.work()
        row = self.c.order()
        self.assertEqual((row["state"], row["number"], row["arrived"]), ("arrived", "CC-1", NOON))
        self.assertEqual(self.office.calls, ["POST /orders"])
        self.assertEqual(self.c.story(), ["bought", "received", "arrived"])

    def test_the_same_message_twice_makes_one_order(self):
        for shop, content in (("shopify", shopify()), ("woocommerce", woocommerce())):
            for _ in range(2):
                self.c.tell(content, shop, identity="the same")
                self.c.work()
        self.assertEqual(self.office.created(), ["S-4811", "W-1207"])
        self.assertEqual(self.c.count("messages"), 2)
        self.assertEqual(self.c.story(), ["bought", "received", "arrived", "again"])

    def test_two_messages_that_say_the_same_make_one_order(self):
        self.c.tell(shopify(), topic="orders/create")
        self.c.tell(shopify(), topic="orders/paid")
        self.c.work()
        self.assertEqual((self.office.created(), self.c.count("messages")), (["S-4811"], 2))

    def test_messages_are_kept_word_for_word(self):
        body = json.dumps(shopify(note="Ring twice, 2ᵉ étage"), ensure_ascii=False, indent=1).encode()
        self.c.tell(body)
        kept = self.c.conn.execute("SELECT * FROM messages").fetchone()
        self.assertEqual((kept["body"].encode(), kept["topic"], kept["reference"]), (body, "orders/create", "S-4811"))

    def test_a_forged_message_leaves_no_trace(self):
        with self.assertRaises(flow.Forged):
            self.c.tell(shopify(), secret=b"guessed")
        self.assertEqual((self.c.count("messages"), self.c.count("orders"), self.c.count("steps")), (0, 0, 0))

    def test_an_unreadable_message_is_kept_and_shown_to_a_person_once(self):
        for _ in range(2):
            self.c.tell(b'{"id": 12}', identity="odd")
        self.assertEqual(self.c.tell(b"not even JSON", identity="odder"), "M-2")
        self.c.work()
        self.assertEqual(self.c.state("M-1"), ("stopped", "unreadable"))
        self.assertEqual((self.c.count("orders"), self.c.count("messages"), self.office.calls), (2, 2, []))
        self.assertTrue(flow.settle(self.c.conn, "M-1", self.c.now))
        self.assertEqual(self.c.state("M-1"), ("aside", "settled"))

    def test_a_message_is_kept_entirely_or_not_at_all(self):
        with mock.patch.object(store, "step", side_effect=sqlite3.OperationalError("disk full")):
            with self.assertRaises(sqlite3.OperationalError):
                self.c.tell(shopify(), identity="first")
        self.assertEqual((self.c.count("messages"), self.c.count("orders")), (0, 0))
        self.c.tell(shopify(), identity="first")  # the shop sends it again: nothing is lost
        self.c.work()
        self.assertEqual(self.office.created(), ["S-4811"])


class Changing(FlowTest):
    def test_an_unpaid_order_waits_for_its_payment(self):
        self.c.tell(shopify(financial_status="pending"))
        self.c.work()
        self.assertEqual((self.c.state(), self.office.calls), (("aside", "unpaid"), []))
        self.c.tell(shopify(updated_at=later(3)))
        self.c.work()
        self.assertEqual((self.c.state(), self.office.created()), ("arrived", ["S-4811"]))

    def test_a_payment_in_the_same_second_as_the_purchase_counts(self):
        self.c.tell(shopify(financial_status="pending"))
        self.c.tell(shopify())
        self.c.work()
        self.assertEqual(self.c.state(), "arrived")

    def test_messages_that_arrive_in_the_wrong_order_change_nothing(self):
        self.c.tell(shopify(updated_at=later(3)))
        self.c.tell(shopify(financial_status="pending"))
        self.c.work()
        self.assertEqual((self.c.state(), self.c.story()), ("arrived", ["bought", "received", "older", "arrived"]))

    def test_cancelled_before_it_leaves_it_never_leaves(self):
        self.c.tell(shopify())
        self.c.tell(shopify(cancelled_at=later(1), updated_at=later(1)))
        self.c.work()
        self.assertEqual((self.c.state(), self.office.calls), (("aside", "cancelled"), []))

    def test_the_latest_version_is_the_one_that_leaves(self):
        self.c.tell(shopify())
        self.c.tell(shopify(updated_at=later(1), email="new@mail.example"))
        self.c.work()
        self.assertEqual(self.office.documents[0]["customer"]["email"], "new@mail.example")

    def test_what_changes_afterwards_is_corrected_by_a_person(self):
        self.arrive()
        self.c.tell(shopify(updated_at=later(9), cancelled_at=later(9)))
        self.assertEqual((self.c.state(), self.c.details()), (("stopped", "cancelled"), {"number": "CC-1", "changes": ["state"]}))
        self.arrive(4812)
        self.c.tell(shopify(4812, updated_at=later(9), email="new@mail.example"))
        self.assertEqual((self.c.state("S-4812"), self.c.details("S-4812")["changes"]), (("stopped", "changed"), ["buyer"]))
        self.c.work(60)
        self.assertEqual(self.office.created(), ["S-4811", "S-4812"])

    def test_a_note_or_a_delivery_in_the_shop_disturbs_nobody(self):
        self.arrive()
        self.c.tell(shopify(updated_at=later(9), fulfillment_status="fulfilled"))
        self.assertEqual(self.c.state(), "arrived")

    def test_once_settled_the_same_change_is_not_asked_again(self):
        self.arrive()
        self.c.tell(shopify(updated_at=later(9), cancelled_at=later(9)))
        self.assertTrue(flow.settle(self.c.conn, "S-4811", self.c.now))
        self.assertEqual((self.c.state(), self.c.order()["number"]), ("arrived", "CC-1"))
        self.c.tell(shopify(updated_at=later(12), cancelled_at=later(9)))
        self.assertEqual(self.c.state(), "arrived")
        self.c.tell(shopify(updated_at=later(15), cancelled_at=later(9), email="new@mail.example"))
        self.assertEqual(self.c.details()["changes"], ["buyer"])

    def test_an_order_entered_by_hand_is_never_sent_as_well(self):
        self.c.tell(shopify(currency="CHF"))
        self.c.work()
        self.assertEqual(self.c.state(), ("stopped", "currency"))
        self.assertFalse(flow.again(self.c.conn, "S-4811", self.c.now))
        self.assertTrue(flow.settle(self.c.conn, "S-4811", self.c.now))
        self.c.tell(shopify(updated_at=later(2)))  # corrected in the shop, too late
        self.c.work(60)
        self.assertEqual((self.c.state(), self.office.calls), (("stopped", "changed"), []))
        self.assertFalse(flow.again(self.c.conn, "S-4811", self.c.now))

    def test_an_order_corrected_in_the_shop_leaves_by_itself(self):
        self.c.tell(shopify(currency="CHF"))
        self.c.work()
        self.c.tell(shopify(updated_at=later(2)))
        self.c.work()
        self.assertEqual(self.c.state(), "arrived")

    def test_orders_older_than_the_connection_are_not_sent_unless_a_person_asks(self):
        store.learn(self.c.conn, start=NOON + 60)
        self.c.tell(shopify(updated_at=later(30)))
        self.c.work()
        self.assertEqual((self.c.state(), self.office.calls), (("aside", "before"), []))
        self.assertTrue(flow.again(self.c.conn, "S-4811", self.c.now))
        self.c.work()
        self.assertEqual(self.c.state(), "arrived")


class Breakdowns(FlowTest):
    def silent(self, method, what, body):
        """Put back in the list, so that it lasts."""
        self.office.troubles.append(self.silent)
        return SILENCE

    def test_when_the_software_is_silent_one_order_tries_and_the_others_wait_behind_it(self):
        for number in range(4811, 4816):
            self.c.tell(shopify(number))
        self.office.troubles = [SILENCE]
        self.c.work()
        self.assertEqual(len(self.office.calls), 1)
        self.assertEqual({self.c.state(f"S-{number}") for number in range(4811, 4816)}, {"waiting"})

    def test_it_knocks_less_and_less_often_with_a_question_that_changes_nothing(self):
        self.office.troubles = [self.silent]
        self.c.tell(shopify())
        self.c.work()
        knocks = []
        for minute in range(1, 70):
            before = len(self.office.calls)
            self.c.work(1)
            knocks += [minute] * (len(self.office.calls) - before)
        self.assertEqual(knocks, [1, 3, 8, 18, 33, 48, 63])
        self.assertEqual(set(self.office.calls[1:]), {"GET /products"})

    def test_when_it_is_back_everything_leaves_in_the_order_of_the_purchases(self):
        self.office.troubles = [self.silent]
        for number, minute in ((4813, 2), (4811, 0), (4812, 1)):
            self.c.tell(shopify(number, created_at=later(minute)))
        self.c.work(100)
        self.office.troubles = []
        self.c.work(15)
        self.assertEqual(self.office.created(), ["S-4811", "S-4812", "S-4813"])
        silence = self.c.conn.execute("SELECT * FROM silences").fetchall()
        self.assertEqual([(s["started"], s["ended"], s["reason"]) for s in silence], [(NOON, self.c.order()["arrived"], "timed out")])
        self.arrive(4814)  # and the next breakdown starts again with short delays
        self.c.tell(shopify(4815))
        self.office.troubles = [SILENCE]
        self.c.work()
        self.assertEqual(store.fact(self.c.conn, "closed_until"), self.c.now + 60)

    def test_an_answer_that_gets_lost_does_not_make_two_orders(self):
        def lost(method, what, body):
            self.office.work(what, body)
            return SILENCE

        self.c.tell(shopify())
        self.office.troubles = [lost]
        self.c.work(1)
        self.assertEqual((self.office.created(), self.c.order()["number"]), (["S-4811"], "CC-1"))
        self.assertEqual(self.office.calls, ["POST /orders", "GET /products", "GET /orders?reference=S-4811"])
        self.assertEqual(self.c.story(), ["bought", "received", "closed", "found"])

    def test_a_power_cut_right_after_leaving_does_not_make_two_orders(self):
        def cut(method, what, body):
            self.office.work(what, body)
            return KeyboardInterrupt()

        with tempfile.TemporaryDirectory() as folder:
            before = Connector(Path(folder, "orders.db"), self.office)
            before.tell(shopify())
            before.tell(shopify(4812))
            self.office.troubles = [cut]
            with self.assertRaises(KeyboardInterrupt):
                before.work()
            before.conn.close()
            after = Connector(Path(folder, "orders.db"), self.office)
            after.work()
            self.assertEqual(self.office.created(), ["S-4811", "S-4812"])  # the others do not wait for it
            self.assertEqual(after.state(), "waiting")
            after.work(5)
            self.assertEqual((after.state(), self.office.created()), ("arrived", ["S-4811", "S-4812"]))
            after.conn.close()

    def test_a_power_cut_just_before_leaving_does_not_lose_the_order(self):
        self.c.tell(shopify())
        self.office.troubles = [KeyboardInterrupt()]
        with self.assertRaises(KeyboardInterrupt):
            self.c.work()
        self.c.work(5)
        self.assertEqual((self.c.state(), self.office.created()), ("arrived", ["S-4811"]))

    def test_an_order_that_makes_the_software_stumble_does_not_hold_back_the_others(self):
        def stumble(method, what, body):
            self.office.troubles.append(stumble)
            return reply(500) if method == "POST" and b"S-4811" in body else None

        self.office.troubles = [stumble]
        self.c.tell(shopify())
        self.c.tell(shopify(4812, created_at=later(1)))
        self.c.work()
        self.assertEqual((self.c.state(), self.c.state("S-4812")), ("waiting", "arrived"))
        self.c.work(60)
        self.assertEqual((self.c.state(), self.c.details()), (("stopped", "fails"), {"why": "HTTP 500", "n": 5}))
        self.assertEqual(self.c.story(), ["bought", "received"] + ["failed"] * 4 + ["stopped"])
        self.assertEqual(self.office.calls.count("POST /orders"), 6)
        self.office.troubles = []
        self.assertTrue(flow.again(self.c.conn, "S-4811", self.c.now))
        self.c.work()
        self.assertEqual(self.c.state(), "arrived")

    def test_failures_are_spaced_out(self):
        self.office.troubles = [reply(500), None, reply(500), None, None]
        self.c.tell(shopify())
        self.c.work(3)
        steps = self.c.conn.execute("SELECT at - ? FROM steps WHERE what IN ('failed', 'arrived')", (NOON,)).fetchall()
        self.assertEqual([row[0] for row in steps], [0, 60, 180])

    def test_a_refusal_is_shown_to_a_person(self):
        self.office.troubles = [reply(422, {"error": "The customer is blocked"})]
        self.c.tell(shopify())
        self.c.work(60)
        self.assertEqual((self.c.state(), self.c.details()), (("stopped", "refused"), {"why": "The customer is blocked"}))
        self.assertEqual(len(self.office.calls), 1)
        self.assertTrue(flow.again(self.c.conn, "S-4811", self.c.now))
        self.c.work()
        self.assertEqual((self.c.state(), self.office.calls), ("arrived", ["POST /orders"] * 2))

    def test_a_key_that_has_expired_stops_everything_and_blames_no_order(self):
        self.office.troubles = [reply(401)]
        self.c.tell(shopify())
        self.c.tell(shopify(4812))
        self.c.work()
        self.assertEqual((self.c.state(), self.c.state("S-4812"), len(self.office.calls)), ("waiting", "waiting", 1))
        self.assertEqual(self.c.conn.execute("SELECT reason FROM silences").fetchone()[0], "key")

    def test_a_software_that_asks_for_some_rest_gets_it(self):
        self.office.troubles = [reply(429, Retry_After="600")]
        self.c.tell(shopify())
        self.c.work(9)
        self.assertEqual(len(self.office.calls), 1)
        self.c.work(1)
        self.assertEqual(self.c.state(), "arrived")
        self.office.troubles = [reply(503, Retry_After="999999")]
        self.c.tell(shopify(4812))
        self.c.work(60)
        self.assertEqual(self.c.state("S-4812"), "arrived")

    def test_silence_does_not_count_as_a_failure_of_the_order(self):
        self.office.troubles = [self.silent]
        self.c.tell(shopify())
        self.c.work(300)
        self.assertEqual((self.c.state(), self.c.order()["attempts"]), ("waiting", 0))

    def test_two_programs_at_the_same_time_send_it_once(self):
        with tempfile.TemporaryDirectory() as folder:
            one, two = (Connector(Path(folder, "orders.db"), self.office) for _ in range(2))
            one.tell(shopify())
            self.office.troubles = [lambda *_: two.work()]  # the other one works while the first is sending
            one.work()
            self.assertEqual((self.office.created(), self.office.calls), (["S-4811"], ["POST /orders"]))
            one.conn.close(), two.conn.close()

    def test_two_programs_that_choose_the_same_order_at_the_same_instant_send_it_once(self):
        def still_sending(method, what, body):  # it goes no further until the first one has finished
            self.office.work(what, body)
            return KeyboardInterrupt()

        def overtake(sql):
            if sql.startswith("UPDATE orders SET attempts"):  # the first one has chosen the order, and is about to take it
                one.conn.set_trace_callback(None)
                self.office.troubles = [still_sending]
                with self.assertRaises(KeyboardInterrupt):
                    two.work()

        with tempfile.TemporaryDirectory() as folder:
            one, two = (Connector(Path(folder, "orders.db"), self.office) for _ in range(2))
            one.tell(shopify())
            one.conn.set_trace_callback(overtake)
            one.work()
            self.assertEqual((self.office.created(), self.office.calls), (["S-4811"], ["POST /orders"]))
            one.conn.close(), two.conn.close()

    def test_a_mistake_of_ours_stops_one_order_not_the_others(self):
        translate = flow.translate

        def clumsy(order, codes):
            return {}["oops"] if order.reference == "S-4811" else translate(order, codes)

        self.c.tell(shopify())
        self.c.tell(shopify(4812))
        with mock.patch.object(flow, "translate", clumsy), mock.patch.object(flow.traceback, "print_exc") as told:
            self.c.work()
        self.assertEqual((self.c.state(), self.c.state("S-4812")), (("stopped", "bug"), "arrived"))
        self.assertEqual(told.call_count, 1)
        self.assertTrue(flow.again(self.c.conn, "S-4811", self.c.now))


class WhileLeaving(FlowTest):
    """The shop speaks at the very moment when the order is on its way."""

    def meanwhile(self, content, answer=None):
        def act(method, what, body):
            self.c.tell(content)
            return answer

        self.office.troubles.append(act)

    def test_cancelled_while_leaving(self):
        self.c.tell(shopify())
        self.meanwhile(shopify(updated_at=later(1), cancelled_at=later(1)))
        self.c.work()
        self.assertEqual((self.c.state(), self.c.details()["number"]), (("stopped", "cancelled"), "CC-1"))

    def test_cancelled_while_we_do_not_know_whether_it_has_arrived(self):
        self.c.tell(shopify())
        self.meanwhile(shopify(updated_at=later(1), cancelled_at=later(1)), SILENCE)
        self.c.work()
        self.assertEqual(self.c.state(), "waiting")  # to ask the question
        self.c.work(1)
        self.assertEqual((self.c.state(), self.office.created()), (("aside", "cancelled"), []))

    def test_cancelled_while_we_do_not_know_and_it_had_arrived(self):
        def lost(method, what, body):
            self.office.work(what, body)
            self.c.tell(shopify(updated_at=later(1), cancelled_at=later(1)))
            return SILENCE

        self.c.tell(shopify())
        self.office.troubles = [lost]
        self.c.work(1)
        self.assertEqual((self.c.state(), self.c.details()["number"]), (("stopped", "cancelled"), "CC-1"))

    def test_changed_while_we_ask_for_the_products(self):
        content = shopify()
        content["line_items"][0]["sku"] = "TYPING-MISTAKE"
        self.c.tell(content)
        self.meanwhile(shopify(updated_at=later(1)))  # corrected during GET /products
        self.c.work()
        self.assertEqual((self.c.state(), self.office.calls), ("arrived", ["GET /products", "POST /orders"]))


class Products(FlowTest):
    def new(self, number, sku="LUNE", **changes):
        content = shopify(number, **changes)
        content["line_items"][0].update(sku=sku, title="Lune bench")
        return content

    def test_a_person_names_an_unknown_product_once(self):
        for number, sku in ((4811, "LUNE"), (4812, "LUNE"), (4813, "DUNE")):
            self.c.tell(self.new(number, sku))
        self.c.work()
        self.assertEqual((self.c.state(), self.c.details()), (("stopped", "unknown"), {"sku": "LUNE", "name": "Lune bench"}))
        self.assertEqual(flow.name_product(self.c.conn, "LUNE", "TB-0210", self.c.now), ["S-4811", "S-4812"])
        self.c.work()
        self.assertEqual((self.office.created(), self.office.documents[0]["lines"][0]["code"]), (["S-4811", "S-4812"], "TB-0210"))
        self.assertEqual(self.c.state("S-4813"), ("stopped", "unknown"))
        self.c.tell(self.new(4814))
        self.c.work()
        self.assertEqual(self.c.state("S-4814"), "arrived")

    def test_a_product_just_created_in_the_software_needs_nobody(self):
        self.office.products["LUNE"] = "Lune bench"
        self.c.tell(self.new(4811))
        self.c.work()
        self.assertEqual(self.c.state(), "arrived")

    def test_nobody_is_disturbed_while_the_list_cannot_be_asked(self):
        self.office.troubles = [SILENCE]
        self.c.tell(self.new(4811))
        self.c.work()
        self.assertEqual(self.c.state(), "waiting")
        self.c.work(1)
        self.assertEqual(self.c.state(), ("stopped", "unknown"))


class BothLists(FlowTest):
    def compare(self, *contents, shop="shopify"):
        return flow.compare(self.c.conn, [(shop, content) for content in contents], self.c.software, date(2026, 12, 20), self.c.now)

    def test_a_lost_message_is_made_good(self):
        self.arrive()
        unpaid = shopify(4813, financial_status="pending")
        result = self.compare(shopify(), shopify(4812), unpaid)
        self.assertEqual((result["fetched"], result["same"], result["different"]), (["S-4812", "S-4813"], 1, []))
        self.c.work()
        self.assertEqual((self.office.created(), self.c.story("S-4812")), (["S-4811", "S-4812"], ["bought", "fetched", "arrived"]))
        self.assertEqual(self.c.count("messages"), 3)
        self.assertEqual(self.compare(shopify(), shopify(4812), unpaid)["fetched"], [])

    def test_a_lost_cancellation_is_found_too(self):
        self.arrive()
        self.assertEqual(self.compare(shopify(updated_at=later(9), cancelled_at=later(9)))["fetched"], ["S-4811"])
        self.assertEqual(self.c.state(), ("stopped", "cancelled"))

    def test_what_is_not_the_same_in_the_software_is_shown(self):
        for number in range(4811, 4815):
            self.arrive(number)
        gone, twice, other, _ = self.office.documents
        self.office.documents.remove(gone)
        self.office.documents.append({**twice, "number": "CC-77"})
        other["total"] = "250.00"
        result = self.compare()
        self.assertEqual((result["same"], result["different"]), (1, ["S-4811", "S-4812", "S-4813"]))
        self.assertEqual([self.c.state(f"S-{n}") for n in range(4811, 4814)], [("stopped", "gone"), ("stopped", "twice"), ("stopped", "total")])
        self.assertEqual(self.c.details("S-4812"), {"numbers": ["CC-2", "CC-77"]})
        self.assertEqual(self.c.details("S-4813"), {"number": "CC-3", "total": 27700, "found": 25000})
        self.assertEqual(store.fact(self.c.conn, "comparison"), result)

    def test_an_order_that_has_disappeared_can_be_sent_again(self):
        self.arrive()
        self.office.documents.clear()
        self.compare()
        self.assertTrue(flow.again(self.c.conn, "S-4811", self.c.now))
        self.c.work()
        self.assertEqual((self.c.state(), self.office.created()), ("arrived", ["S-4811"]))

    def test_an_accepted_difference_is_not_asked_every_night(self):
        self.arrive()
        self.office.documents[0]["total"] = "250.00"
        self.compare()
        self.assertFalse(flow.again(self.c.conn, "S-4811", self.c.now))
        self.assertTrue(flow.settle(self.c.conn, "S-4811", self.c.now))
        self.assertEqual((self.compare()["different"], self.c.state()), ([], "arrived"))
        self.office.documents[0]["total"] = "200.00"
        self.assertEqual(self.compare()["different"], ["S-4811"])

    def test_an_order_that_arrives_during_the_comparison_does_not_look_lost(self):
        def meanwhile(method, what, body):
            answer = self.office.work(what)
            self.arrive(4812)
            return answer

        self.arrive()
        self.office.troubles = [meanwhile]
        self.assertEqual((self.compare()["different"], self.c.state("S-4812")), ([], "arrived"))

    def test_orders_older_than_the_period_are_left_alone(self):
        self.arrive(created_at="2026-12-19T23:59:00+01:00")
        self.assertEqual(self.compare(), {"at": NOON, "same": 0, "fetched": [], "different": []})
        self.arrive(4812, created_at="2026-12-20T00:00:00+01:00")
        self.assertEqual(self.compare()["same"], 1)

    def test_a_silent_software_does_not_prevent_from_making_good_the_lost_messages(self):
        self.office.troubles = [SILENCE]
        with self.assertRaises(Unreachable):
            self.compare(shopify())
        self.assertEqual((self.c.state(), store.fact(self.c.conn, "comparison")), ("waiting", None))

    def test_an_unreadable_order_of_the_list_is_shown_once(self):
        self.assertEqual(self.compare({"id": 12})["fetched"], ["M-1"])
        self.assertEqual(self.compare({"id": 12})["fetched"], [])


class Decisions(FlowTest):
    def test_nothing_can_be_decided_twice_or_out_of_turn(self):
        self.arrive()
        for decide in (flow.again, flow.settle):
            self.assertFalse(decide(self.c.conn, "S-4811", self.c.now))
            self.assertFalse(decide(self.c.conn, "S-9999", self.c.now))
        self.c.tell(shopify(financial_status="pending", order_number=4812))
        self.assertFalse(flow.again(self.c.conn, "S-4812", self.c.now))
        self.assertFalse(flow.settle(self.c.conn, "S-4812", self.c.now))

    def test_sending_again_after_a_doubt_asks_first(self):
        def recorded_then_stumbles(method, what, body):
            self.office.work(what, body)
            return Failed("HTTP 500")

        self.c.tell(shopify())
        self.office.troubles = [recorded_then_stumbles, *[Failed("HTTP 500")] * 4]
        self.c.work(60)
        self.assertEqual(self.c.state(), ("stopped", "fails"))
        flow.again(self.c.conn, "S-4811", self.c.now)
        self.c.work()
        self.assertEqual((self.c.state(), self.office.created()), ("arrived", ["S-4811"]))

    def test_the_signature_is_checked_before_anything_else(self):
        header, body = message("shopify", b"not JSON", "x", secret=b"guessed")
        with self.assertRaises(flow.Forged):
            flow.receive(self.c.conn, "shopify", header, body, b"secret", NOON)


if __name__ == "__main__":
    unittest.main()
