"""The pages as people use them, and the address where the shops speak to us."""
import io
import json
import os
import re
import string
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from datetime import date
from html.parser import HTMLParser
from pathlib import Path
from unittest import mock

import app
import demo
import flow
import store
from software import Software, Unreachable
from tests.client import Client
from tests.samples import NOON, SECRET, Connector, Stand_in, later, message, reply, shopify, woocommerce
from texts import TEXTS

DAY = date(2026, 12, 23)
VOID = {"meta", "link", "img", "input", "br"}


class Checker(HTMLParser):
    """Every tag that is opened is closed, in the right order, and no identifier is used twice."""

    def __init__(self, text):
        super().__init__()
        self.open, self.ids = [], []
        self.feed(text)
        assert not self.open, self.open

    def handle_starttag(self, tag, attributes):
        self.ids += [value for name, value in attributes if name == "id"]
        assert len(self.ids) == len(set(self.ids)), self.ids
        assert not any(name == "style" for name, _ in attributes), (tag, attributes)
        if tag not in VOID:
            self.open.append(tag)

    def handle_startendtag(self, tag, attributes):
        pass

    def handle_endtag(self, tag):
        assert self.open and self.open.pop() == tag, tag


def words(page):
    """What a person reads."""
    text = re.sub(r"<(script|title)\b.*?</\1>", "", page.text, flags=re.S)
    text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", text)).replace("&#x27;", "'").replace("&quot;", '"').replace("&amp;", "&")
    return text.replace(" .", ".").replace(" )", ")").replace("( ", "(")


class PagesTest(unittest.TestCase):
    """The connector as for real, without the invented company."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name, "orders.db")
        self.c = Connector(self.path)
        self.addCleanup(self.c.conn.close)
        self.rung = 0
        self.app = app.make_app(self.path, b"x" * 32, {"shopify": SECRET, "woocommerce": SECRET}, self.ring, lambda: self.c.now)
        self.visitor = self.visit()

    def ring(self):
        self.rung += 1

    def visit(self, language="en"):
        client = Client(self.app)
        client.get("/?lang=" + language)
        return client

    def hook(self, shop, content, **more):
        header, body = message(shop, content, **more)
        names = ["X-Shopify-Hmac-Sha256", "X-Shopify-Topic", "X-Shopify-Webhook-Id", "X-WC-Webhook-Signature", "X-WC-Webhook-Topic"]
        headers = {"HTTP_" + name.upper().replace("-", "_"): header(name) for name in names if header(name)}
        return Client(self.app).request("POST", "/hooks/" + shop, body, CONTENT_TYPE="application/json", **headers)

    def stopped(self, reason, **details):
        self.c.tell(shopify())
        row = {"state": "stopped", "reason": reason, "details": json.dumps(details)}
        store.update(self.c.conn, "S-4811", **row)


class Hooks(PagesTest):
    def test_a_signed_message_is_taken_at_once_and_wakes_the_sender(self):
        for shop, content, reference in (("shopify", shopify(), "S-4811"), ("woocommerce", woocommerce(), "W-1207")):
            answer = self.hook(shop, content)
            self.assertEqual((answer.status, answer.text, self.c.state(reference)), (200, "", "waiting"))
        self.assertEqual((self.rung, self.c.office.calls), (2, []))

    def test_a_forged_message_is_refused_in_a_few_words(self):
        answer = self.hook("shopify", shopify(), secret=b"guessed")
        self.assertEqual((answer.status, answer.text, self.rung, self.c.count("messages")), (401, "Unauthorized", 0, 0))
        self.assertEqual(Client(self.app).request("POST", "/hooks/shopify", b"{}").status, 401)

    def test_only_the_shops_that_are_connected_are_heard(self):
        self.assertEqual(self.hook("shopify", shopify()).status, 200)
        lonely = app.make_app(self.path, b"x" * 32, {"woocommerce": SECRET}, self.ring, lambda: NOON)
        self.assertEqual(Client(lonely).request("POST", "/hooks/shopify", b"{}").status, 404)
        self.assertEqual(Client(self.app).request("POST", "/hooks/elsewhere", b"{}").status, 404)
        self.assertEqual(Client(self.app).get("/hooks/shopify").status, 405)

    def test_woocommerce_can_try_the_address_before_using_it(self):
        answer = Client(self.app).request("POST", "/hooks/woocommerce", b"webhook_id=12", CONTENT_TYPE="application/x-www-form-urlencoded")
        self.assertEqual((answer.status, self.c.count("messages"), self.rung), (200, 0, 0))

    def test_a_message_that_could_not_be_kept_is_not_said_to_be_received(self):
        with mock.patch.object(flow, "receive", side_effect=OSError("disk full")), mock.patch("web.traceback.print_exc"):
            self.assertEqual(self.hook("shopify", shopify()).status, 500)


class Pages(PagesTest):
    def test_an_empty_start(self):
        self.assertIn("No order in the last 24 hours", words(self.visitor.get("/")))
        self.assertIn("No order yet.", words(self.visitor.get("/orders")))
        self.assertNotIn("<svg class=\"threads\"", self.visitor.get("/").text)

    def test_nothing_of_the_demonstration_in_the_real_thing(self):
        page = self.visitor.get("/")
        self.assertNotIn("Try to break it", words(page))
        self.assertNotIn("invented", words(page))
        self.assertEqual(self.visitor.post("/try", {"what": "buy"}).status, 404)

    def test_the_state_of_things_in_one_sentence(self):
        def title(language="en"):
            return re.search(r"<h1>(.*?)</h1>\s*<p>(.*?)</p>", self.visit(language).get("/").text).groups()

        self.c.tell(shopify())
        self.assertEqual(title(), ("1 order is leaving for the software", "Everything else has arrived."))
        self.c.work()
        self.assertEqual(title(), ("Every order is in the software", "1 order in 24 hours. The last one arrived at 12:00."))
        self.c.tell(shopify(4812, currency="CHF"))
        self.c.work()
        self.assertEqual(title(), ("1 order needs you", "1 other of the last 24 hours is in the software."))
        self.c.office.troubles = [Unreachable("timed out")]
        self.c.tell(shopify(4813))
        self.c.work()
        self.assertEqual(title(), (
            "The software no longer answers", "Nothing is lost: 1 order is waiting and will leave by itself. Next try at 12:01."))
        self.assertEqual(title("fr"), (
            "Le logiciel ne répond plus", "Rien n&#x27;est perdu\xa0: 1 commande attend et partira toute seule. Prochain essai à 12:01."))

    def test_an_expired_key_is_named(self):
        self.c.office.troubles = [reply(401)]
        self.c.tell(shopify())
        self.c.work()
        self.assertIn("The software refuses our key", words(self.visitor.get("/")))

    def test_each_reason_says_what_to_do_in_both_languages(self):
        reasons = {
            "unknown": ({"sku": "NEW", "name": "Lune bench"}, "“Lune bench”", "product"),
            "currency": ({"currency": "CHF"}, "CHF", "settle"),
            "sums": ({"total": 27700, "found": 27600}, "€276.00 line by line, €277.00 paid", "settle"),
            "vat": ({"name": "Lune bench", "net": 10000, "tax": 2100}, "€21.00 of VAT on €100.00", "settle"),
            "refused": ({"why": "Blocked"}, "“Blocked”", "again settle"),
            "fails": ({"why": "HTTP 500", "n": 5}, "5 failures in a row (HTTP 500)", "again settle"),
            "cancelled": ({"number": "CC-1", "changes": ["state"]}, "Cancel CC-1 there", "settle"),
            "changed": ({"number": None, "changes": ["lines", "buyer"]},
                        "the order there as well. What has changed: the articles or the prices, the customer's details", "settle"),
            "gone": ({"number": "CC-1"}, "CC-1 has disappeared", "again settle"),
            "twice": ({"numbers": ["CC-1", "CC-2"]}, "CC-1, CC-2: delete", "settle"),
            "total": ({"number": "CC-1", "total": 27700, "found": 25000}, "€277.00 in the shop, €250.00 in CC-1", "settle"),
            "bug": ({"why": "KeyError: 'x'"}, "KeyError: 'x'", "again settle"),
        }
        self.assertEqual({*reasons, "unreadable"}, {key.removeprefix("why.") for key in TEXTS if key.startswith("why.")})
        french = self.visit("fr")
        for reason, (details, text, choices) in reasons.items():
            self.stopped(reason, **details)
            for page in (self.visitor.get("/"), self.visitor.get("/orders/S-4811")):
                self.assertIn(text, words(page), reason)
                given = [name for name, mark in (("product", 'action="/products"'), ("again", "/again"), ("settle", "/settle")) if mark in page.text]
                self.assertEqual(" ".join(given), choices, reason)
                Checker(page.text)
            self.assertIn(TEXTS[f"why.{reason}"][1].partition("{")[0].strip(" «"), words(french.get("/")), reason)

    def test_an_unreadable_message_has_its_page_too(self):
        self.c.tell(b"<strange>", identity="x")
        page = self.visitor.get("/orders/M-1")
        self.assertIn("Message M-1", words(page))
        self.assertIn("&lt;strange&gt;", page.text)
        self.visitor.post("/orders/M-1/settle")
        self.assertIn("A person has dealt with it.", words(self.visitor.get("/orders/M-1")))
        self.assertIn("Dealt with by hand", words(self.visitor.get("/orders")))
        Checker(self.visitor.get("/").text)

    def test_what_a_customer_writes_stays_text(self):
        evil = '"><script>alert(1)</script>'
        content = shopify(email=evil)
        content["billing_address"].update(first_name=evil, last_name="", address1=evil)
        content["line_items"][0].update(sku=evil, title=evil)
        self.c.tell(content)
        self.c.work()
        for address in ("/", "/orders", "/orders/S-4811", "/orders?q=" + "%22%3E%3Cscript%3E"):
            page = self.visitor.get(address)
            self.assertEqual(page.status, 200)
            self.assertNotIn("<script>alert", page.text)
            self.assertNotIn('q" value=""><script>', page.text)
            Checker(page.text)

    def test_the_story_of_an_order(self):
        self.c.tell(shopify())
        self.c.tell(shopify(), identity="message-1")
        self.c.work()
        page = self.visitor.get("/orders/S-4811")
        story = re.findall(r'<li class="(\w+)"><time>(.*?)</time><p>(.*?)</p>', page.text)
        self.assertEqual(story, [
            ("step", "12:00", "Bought on Shopify"), ("step", "12:00", "The shop says that it is paid"),
            ("step", "12:00", "The same message comes again: nothing to do"), ("tied", "12:00", "Recorded in the software: CC-1"),
        ])
        self.assertIn("In the software under the number CC-1, as soon as it was bought.", words(page))
        self.assertIn("&quot;order_number&quot;: 4811", page.text)
        self.assertIn("40 rue de la Gare, 37000 Tours, FR", words(page))

    def test_the_lines_face_each_other(self):
        self.c.tell(woocommerce(), "woocommerce")
        ties = r'<th scope="row">(.*?)</th><td class="(.*?)"><span>(.*?)</span><i></i><span>(.*?)</span>'
        page = self.visitor.get("/orders/W-1207")
        self.assertEqual(re.findall(ties, page.text), [("Alba chair", "tie", "alba-oak", "CH-0142"), ("Carrier", "tie", "", "PORT")])
        content = shopify(total_price="276.99")
        content["line_items"][0]["sku"] = "NEW"
        self.c.tell(content)
        page = self.visitor.get("/orders/S-4811")
        self.assertEqual(re.findall(ties, page.text)[0], ("Alba chair", "tie loose", "NEW", "unknown"))
        self.assertIn("Rounding of the shop -€0.01", words(page))

    def test_an_order_not_sent_says_why(self):
        cases = (("unpaid", {"financial_status": "pending"}, "It will leave as soon as the shop says that it is paid."),
                 ("cancelled", {"cancelled_at": later(1)}, "the software has never seen it"),
                 ("before", {}, "It was bought before the connector was started"))
        for number, (reason, changes, text) in enumerate(cases, 4811):
            store.learn(self.c.conn, start=NOON + 60 if reason == "before" else 0)
            self.c.tell(shopify(number, **changes))
            self.assertIn(text, words(self.visitor.get(f"/orders/S-{number}")))
            self.assertIn(TEXTS["is." + reason][0], words(self.visitor.get("/orders")))
        self.assertIn("Send it to the software", words(self.visitor.get("/orders/S-4813")))

    def test_dates_say_the_day_when_it_is_not_today(self):
        self.c.tell(shopify())
        self.c.now += 24 * 3600
        self.assertIn("yesterday 12:00", words(self.visitor.get("/orders")))
        self.c.now += 24 * 3600
        self.assertIn("23 Dec, 12:00", words(self.visitor.get("/orders")))
        self.assertIn("23 déc. à 12:00", words(self.visit("fr").get("/orders")))


class Actions(PagesTest):
    def test_choosing_the_product_sends_the_orders_that_waited_for_it(self):
        for number in range(4811, 4819):
            content = shopify(number)
            content["line_items"][0].update(sku="LUNE", title="Lune bench")
            self.c.tell(content)
        self.c.work()
        page = self.visitor.get("/")
        self.assertIn("S-4816 Lina Moulin, €277.00 and 2 more", words(page))
        self.assertEqual(page.text.count('action="/products"'), 1)  # one question for all of them
        self.assertIn('<option value="TB-0210">Nil table (TB-0210)</option>', page.text)
        self.assertEqual(self.visitor.post("/products", {"sku": "LUNE", "code": "TB-0210"}).location, "/")
        self.assertIn("Learned. 8 orders have left for the software.", words(self.visitor.get("/")))
        self.c.work()
        self.assertEqual((len(self.c.office.created()), self.rung), (8, 1))

    def test_only_a_product_of_the_software_can_be_chosen(self):
        for form in ({"sku": "LUNE", "code": ""}, {"sku": "LUNE", "code": "NOPE"}, {"sku": "", "code": "CH-0142"}, {}):
            self.visitor.get("/orders/S-4811")
            self.visitor.csrf = self.key()
            self.assertEqual(self.visitor.post("/products", form).status, 303)
            self.assertIn("Choose a product in the list.", words(self.visitor.get("/")))
        self.assertEqual(self.c.count("codes"), 1)

    def key(self):
        """The key of the forms, taken from a page that has one."""
        self.stopped("currency", currency="CHF")
        return re.search(r'name="_csrf" value="([^"]+)"', self.visitor.get("/orders/S-4811").text)[1]

    def test_settling_and_sending_again(self):
        self.stopped("refused", why="Blocked")
        self.visitor.get("/orders/S-4811")
        self.assertEqual(self.visitor.post("/orders/S-4811/again").location, "/orders/S-4811")
        self.assertEqual((self.c.state(), self.rung), ("waiting", 1))
        self.assertIn("It is waiting for the software to answer.", words(self.visitor.get("/orders/S-4811")))
        late = self.visitor.post("/orders/S-4811/settle")
        self.assertEqual(late.status, 409)
        self.assertIn("Someone has already dealt with this order.", words(late))
        self.stopped("refused", why="Blocked")
        self.visitor.post("/orders/S-4811/settle")
        self.assertEqual(self.c.state(), ("aside", "settled"))

    def test_a_forged_form_does_nothing(self):
        self.stopped("refused", why="Blocked")
        for address in ("/orders/S-4811/again", "/orders/S-4811/settle", "/products"):
            page = self.visitor.post(address, token=False)
            self.assertEqual(page.status, 403)
            self.assertIn("This form has expired.", words(page))
        self.assertEqual(self.c.state(), ("stopped", "refused"))

    def test_everything_on_a_page_is_read_at_the_same_instant(self):
        with mock.patch.object(app.pages, "today", lambda ctx: str(ctx.conn.in_transaction)):
            self.assertEqual(self.visitor.get("/").text, "True")

    def test_an_unknown_address_answers_in_the_language_of_the_visitor(self):
        for address in ("/orders/S-1", "/nothing"):
            page = self.visit("fr").get(address)
            self.assertEqual(page.status, 404)
            self.assertIn("Il n'y a rien à cette adresse.", words(page))


class List(PagesTest):
    def found(self, address):
        return re.findall(r'<th scope="row"><a href="/orders/([^"]+)"', self.visitor.get(address).text)

    def test_an_order_is_found_by_its_number_its_customer_or_its_number_in_the_software(self):
        self.c.tell(shopify())
        self.c.tell(woocommerce(), "woocommerce")
        self.c.work()
        cases = {"4811": ["S-4811"], "vertige": ["W-1207"], "CC-2": ["W-1207"], "%": [], "_": [], "\\": [], "": ["W-1207", "S-4811"]}
        for asked, found in cases.items():
            self.assertEqual(self.found("/orders?q=" + asked.replace("%", "%25")), found, asked)
        self.assertIn("No order matches “%”.", words(self.visitor.get("/orders?q=%25")))

    def test_long_lists_are_cut_into_pages(self):
        for number in range(4801, 4921):
            self.c.tell(shopify(number, created_at=later(number - 4800)))
        first, last = self.found("/orders"), self.found("/orders?page=2")
        self.assertEqual((first[0], len(first), len(last), last[-1]), ("S-4920", 50, 20, "S-4801"))
        self.assertIn("/orders?q=lina&amp;page=1", self.visitor.get("/orders?q=lina").text)
        pages = [words(self.visitor.get(f"/orders?page={n}")) for n in range(3)]
        self.assertEqual([("Newer" in page, "Older" in page) for page in pages], [(False, True), (True, True), (True, False)])
        for odd in ("-1", "x", "9" * 30, "²"):
            self.assertEqual(self.found("/orders?page=" + odd)[:1], ["S-4920"], odd)


class Threads(PagesTest):
    def lines(self, kind="thread"):
        text = self.visitor.get("/").text
        if kind == "thread":
            found = re.findall(
                r'<g class="thread (\w+)" data-href="/orders/([^"]+)".*?<line x1="([-\d.]+)%" y1="7" x2="([-\d.]+)%" y2="(\d+)"/>', text)
            return {reference: (state, float(x1), float(x2), int(y2)) for state, reference, x1, x2, y2 in found}
        return [(float(a), float(b), int(y)) for a, b, y in re.findall(rf'<line class="{kind}" x1="([-\d.]+)%" x2="([-\d.]+)%" y1="(\d+)"', text)]

    def test_a_thread_goes_from_the_purchase_to_the_arrival(self):
        self.c.tell(shopify())  # at 12:00: the picture goes from 13:00 the day before to 13:00
        self.c.tell(shopify(4812, currency="CHF"))
        self.c.work()
        self.c.tell(shopify(4813, created_at=later(-0)))
        self.c.now += 1800
        lines = self.lines()
        self.assertEqual(lines["S-4811"], ("arrived", 95.83, 95.83, 243))
        self.assertEqual(lines["S-4812"], ("stopped", 95.83, 95.83, 125))
        self.assertEqual(lines["S-4813"], ("waiting", 95.83, round(95.833 + 0.62 * 2.0833, 2), 153))
        self.assertEqual(self.lines("rod"), [(0, 97.92, 7), (0, 97.92, 243)])

    def test_the_rod_of_the_software_is_missing_while_it_is_silent(self):
        for started, ended in ((NOON - 30 * 3600, NOON - 20 * 3600), (NOON - 12 * 3600, NOON - 11 * 3600), (NOON - 3600, None)):
            self.c.conn.execute("INSERT INTO silences (started, ended, reason) VALUES (?, ?, 'timed out')", (started, ended))
        store.learn(self.c.conn, closed_until=NOON + 60)
        self.c.tell(shopify())
        self.assertEqual(self.lines("gap"), [(0, 12.5, 243), (45.83, 50, 243), (91.67, 95.83, 243)])
        self.assertEqual(self.lines("rod"), [(0, 95.83, 7), (12.5, 45.83, 243), (50, 91.67, 243)])
        self.assertIn("No answer for 10 h", words(self.visitor.get("/")))

    def test_only_the_last_24_hours_are_drawn(self):
        self.c.tell(shopify(created_at="2026-12-22T12:59:00+01:00"))
        self.c.tell(shopify(4812, created_at="2026-12-22T13:00:00+01:00"))
        self.assertEqual(set(self.lines()), {"S-4812"})
        self.c.work()  # the first one has arrived in the meantime: it belongs to the picture
        self.assertEqual(set(self.lines()), {"S-4811", "S-4812"})
        self.assertLess(self.lines()["S-4811"][1], 0)

    def test_a_shop_whose_clock_is_a_little_ahead(self):
        self.c.tell(shopify(created_at=later(2)))
        self.assertEqual(self.lines()["S-4811"], ("waiting", 95.83, 95.83, 153))
        self.c.work()
        self.assertEqual(self.lines()["S-4811"], ("arrived", 95.83, 95.83, 243))
        self.assertIn("Every order is in the software", words(self.visitor.get("/")))

    def test_an_order_dealt_with_by_hand_is_tied_and_an_unpaid_one_has_no_thread(self):
        self.stopped("currency", currency="CHF")
        flow.settle(self.c.conn, "S-4811", NOON)
        self.c.tell(shopify(4812, financial_status="pending"))
        self.assertEqual(self.lines(), {"S-4811": ("aside", 95.83, 95.83, 243)})

    def test_everything_is_said_without_the_picture(self):
        self.c.tell(shopify())
        self.c.work()
        page = self.visitor.get("/").text
        self.assertIn('aria-label="The orders of the last 24 hours: 1. 0 had to wait, 0 still waiting, 0 stopped.', page)
        self.assertIn('data-tip="S-4811 · Lina Moulin · €277.00" data-more="Bought at 12:00, recorded at once"', page)


class Demonstration(unittest.TestCase):
    """The invented company, played through the pages."""

    def play(self, language="en"):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = Path(folder.name, "orders.db")
        company = demo.Company(path, DAY, language)
        self.addCleanup(company.conn.close)
        visitor = Client(app.make_app(path, b"x" * 32, demo.SECRETS, company.work, lambda: company.now, company))
        visitor.get("/?lang=" + language)
        return company, visitor

    def attempt(self, visitor, what):
        self.assertEqual(visitor.post("/try", {"what": what}).location, "/")
        page = visitor.get("/")
        Checker(page.text)
        return re.search(r'<p class="said" role="status">(.*?)( <a|</p>)', page.text)[1].replace("&#x27;", "'"), page

    def test_the_day_before(self):
        company, visitor = self.play()
        page = visitor.get("/")
        self.assertIn("2 orders need you The 50 others of the last 24 hours are in the software.", words(page))
        self.assertIn("It is 14:05 here", words(page))
        self.assertIn("No answer for 9 h 3 min", words(page))
        self.assertIn("1 order had never been announced: it has been fetched ( S-4821", words(page).replace("(S", "( S"))
        self.assertEqual(company.office.stumbles, 0)
        references = [d["reference"] for d in company.office.documents]
        self.assertEqual((len(references), len(set(references))), (54, 54))
        totals = {d["reference"]: d["total"] for d in company.office.documents}
        for row in company.conn.execute("SELECT * FROM orders WHERE number IS NOT NULL"):
            self.assertEqual(totals[row["reference"]], f"{row['total'] / 100:.2f}")

    def test_everything_the_visitor_can_try(self):
        company, visitor = self.play()
        expected = {
            "buy": "W-1224 has been bought and is already in the software, as CC26-02435.",
            "answer": "The software recorded S-4850, but its answer got lost. The connector asked before sending it again: one order, not two.",
            "twice": "The shop sent S-4851 twice. The second message changed nothing.",
            "lose": "A customer has bought W-1225, but the message of the shop got lost: nothing shows here. Compare both lists.",
            "compare": "Both lists have been compared.",
            "novelty": "S-4852 contains a product that the software does not know. The connector stops it instead of guessing.",
            "cancel": "The customer of W-1225 has cancelled, but the order is already in the software: a person must cancel it there.",
            "forge": "Refused: the signature is not the one of the shop. Nothing was kept.",
        }
        for what, sentence in expected.items():
            said, page = self.attempt(visitor, what)
            self.assertEqual(said, sentence)
            if what == "compare":
                self.assertIn("W-1225", words(page))
        references = [d["reference"] for d in company.office.documents]
        self.assertEqual(len(references), len(set(references)))
        self.assertEqual({*expected, "stop", "start"}, {*demo.TRIES})
        self.assertIn("Try to break it", words(page))
        self.assertNotIn("9999", visitor.get("/orders").text)

    def test_a_breakdown_played_by_the_visitor(self):
        company, visitor = self.play("fr")
        self.assertIn("Le logiciel est arrêté.", self.attempt(visitor, "stop")[0])
        for n in range(1, 4):
            said, page = self.attempt(visitor, "buy")
            self.assertIn("attend\xa0: le logiciel ne répond plus depuis 14:35.", said)
            self.assertIn(f"{n} commande{'s' if n > 1 else ''} attend", words(page))
        self.assertIn("sa liste sera comparée à son retour", self.attempt(visitor, "compare")[0])
        for what in ("answer", "novelty", "twice"):
            self.attempt(visitor, what)
        said, page = self.attempt(visitor, "start")
        self.assertRegex(said, r"Le logiciel est revenu à \d\d:\d\d. Le connecteur a frappé à \d\d:\d\d\s: 6 commandes sont passées.")
        self.assertIn("besoin de vous", words(page))
        self.assertEqual(company.waiting(), 0)
        self.assertEqual(len(company.office.documents), 54 + 5)  # the sixth one contains an unknown product

    def test_the_software_comes_back_although_nobody_was_waiting(self):
        _, visitor = self.play()
        self.attempt(visitor, "stop")
        self.assertEqual(self.attempt(visitor, "start")[0], "The software is back. No order was waiting.")

    def test_a_product_named_by_the_visitor_is_known_from_then_on(self):
        company, visitor = self.play()
        page = visitor.get("/")
        self.assertIn("Lune bench", words(page))
        visitor.post("/products", {"sku": "LUNE-2026", "code": "BA-0044"})
        self.assertIn("Learned. 1 order has left for the software.", words(visitor.get("/")))
        self.assertEqual(store.order(company.conn, "S-4839")["state"], "arrived")
        self.attempt(visitor, "novelty")
        self.assertIn("Dune armchair", words(visitor.get("/")))

    def test_cancelling_until_there_is_nothing_left(self):
        company, visitor = self.play()
        company.conn.execute("UPDATE orders SET state = 'aside', reason = 'settled' WHERE state = 'arrived'")
        self.assertEqual(self.attempt(visitor, "cancel")[0], "There is no order left to cancel.")

    def test_an_unknown_action(self):
        _, visitor = self.play()
        self.assertEqual(visitor.post("/try", {"what": "__init__"}).status, 404)
        self.assertEqual(visitor.post("/try", {"what": "buy"}, token=False).status, 403)

    def test_every_page_in_both_languages(self):
        for language in ("en", "fr"):
            company, visitor = self.play(language)
            other = TEXTS["nav.orders"][language == "en"]
            every = [f"/orders/{row[0]}" for row in company.conn.execute("SELECT reference FROM orders")]
            for address in ("/", "/orders", "/orders?q=S-48", *every):
                page = visitor.get(address)
                self.assertEqual(page.status, 200, address)
                Checker(page.text)
                self.assertNotIn(other, words(page))
                self.assertNotRegex(words(page), r"\{\w*\}|None|\|")


class RealThing(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name, "data")

    def test_it_says_which_settings_are_missing(self):
        for settings, text in (({}, "SHOPIFY_SECRET or WOOCOMMERCE_SECRET"), ({"SHOPIFY_SECRET": "x"}, "SOFTWARE_URL and SOFTWARE_TOKEN")):
            with mock.patch.dict(os.environ, settings, clear=True), self.assertRaises(SystemExit) as end:
                app.run(8000, self.folder)
            self.assertIn(text, str(end.exception))

    def test_the_first_start_sets_the_date_from_which_orders_are_ours(self):
        with mock.patch.object(app.time, "time", return_value=NOON):
            path = app.open_database(self.folder)
        with mock.patch.object(app.time, "time", return_value=NOON + 999):
            app.open_database(self.folder)
        conn = store.connect(path)
        self.assertEqual(store.fact(conn, "start"), NOON)
        conn.close()

    def test_the_bell_makes_the_orders_leave_while_the_pages_answer(self):
        path, bell, done, office = app.open_database(self.folder), threading.Event(), threading.Event(), Stand_in()
        work = office.work

        def call(method, url, headers, body, timeout):
            answer = work(method + " " + url.partition("/api")[2], body)
            done.set()
            return answer

        conn = store.connect(path)
        store.learn(conn, start=0, products=office.products)
        header, body = message("shopify", shopify())
        stop, destination = threading.Event(), Software("https://software.example/api", "key", call)
        sender = threading.Thread(target=app.keep_sending, args=(path, destination, bell, stop), daemon=True)
        sender.start()
        flow.receive(conn, "shopify", header, body, SECRET, NOON)
        bell.set()
        self.assertTrue(done.wait(5))
        self.assertEqual(office.created(), ["S-4811"])
        stop.set(), bell.set()
        sender.join(5)
        self.assertFalse(sender.is_alive())
        conn.close()

    def test_both_lists_are_compared_from_the_files_of_the_shops(self):
        c = Connector(app.open_database(self.folder), now=int(app.time.time()))
        store.learn(c.conn, start=0)
        moment = {"created_at": "2026-12-23T12:00:00+01:00"}
        c.tell(shopify(**moment)), c.work()
        files = [self.folder / "a.json", self.folder / "b.json"]
        files[0].write_text(json.dumps({"orders": [shopify(), shopify(4812)]}), encoding="utf-8")
        files[1].write_text(json.dumps([woocommerce()]), encoding="utf-8")

        def compare():
            out = io.StringIO()
            with mock.patch.object(app, "software", return_value=c.software), redirect_stdout(out):
                fine = app.compare([f"shopify={files[0]}", f"woocommerce={files[1]}"], 36500, self.folder)
            return fine, out.getvalue().splitlines()

        self.assertEqual(compare(), (True, ["1 the same on both sides", "2 fetched: S-4812, W-1207", "0 different: none"]))
        c.office.documents.clear()
        self.assertEqual(compare(), (False, ["0 the same on both sides", "0 fetched: none", "1 different: S-4811"]))
        for wrong, told in (("orders.json", "write shopify=FILE"), ("elsewhere=a.json", "write shopify=FILE"), ("shopify=b", "no file b")):
            with self.assertRaisesRegex(SystemExit, told):
                app.compare([wrong], 7, self.folder)
        c.conn.close()


class Texts(unittest.TestCase):
    def test_both_languages_have_the_same_blanks_and_the_same_plurals(self):
        for key, (english, french) in TEXTS.items():
            blanks = [{name for _, name, _, _ in string.Formatter().parse(text) if name} for text in (english, french)]
            self.assertEqual(blanks[0], blanks[1], key)
            self.assertEqual(english.count("|"), french.count("|"), key)

    def test_every_text_is_used(self):
        code = "".join(Path(app.HERE, name).read_text(encoding="utf-8") for name in ("pages.py", "app.py", "demo.py"))
        families = ("why.", "do.", "is.", "order.", "step.", "try.", "both.", "change.", "said.", "error.", "when.", "short.")
        unused = [key for key in TEXTS if f'"{key}"' not in code and not key.startswith(families)]
        self.assertEqual(unused, [])


if __name__ == "__main__":
    unittest.main()
