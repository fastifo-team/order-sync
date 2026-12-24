"""Passes the orders of the online shops on to the management software: each one once, and none forgotten.

    python3 app.py                                  the demonstration: open http://127.0.0.1:8000
    python3 app.py run                              the real thing: its settings are in the environment (see the README)
    python3 app.py compare woocommerce=orders.json  both lists side by side, every night
"""
from __future__ import annotations

import argparse
import json
import os
import tempfile
import threading
import time
import traceback
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable

import demo
import flow
import i18n
import pages
import store
import web
from mapping import ZONE
from software import Software, Unreachable
from sources import SHOPS
from texts import TEXTS

HERE = Path(__file__).resolve().parent
SECRETS = {"shopify": "SHOPIFY_SECRET", "woocommerce": "WOOCOMMERCE_SECRET"}  # in the environment, never in a file


def make_app(
    database: Path, secret: bytes, secrets: dict[str, bytes], wake: Callable[[], None], clock: Callable[[], int],
    company: demo.Company | None = None,
) -> web.App:
    """Build the application. `wake` is called when there is something to send; `company` only exists in the demonstration."""
    app = web.App(secret, HERE / "static")

    def page(view: Callable) -> Callable:
        """Give the view a database connection and the visit in progress."""

        def run(req: web.Request, **values):
            conn = store.connect(database)
            try:
                if req.method in ("GET", "HEAD"):
                    conn.execute("BEGIN")  # everything on a page is read at the same instant, whatever the others are doing
                t = i18n.Language(TEXTS, i18n.choose(req))
                ctx = pages.Context(req, conn, t, clock(), bool(company), bool(company) and company.office.silent)
                if "reference" in values:
                    values["row"] = store.order(conn, values.pop("reference"))
                    if values["row"] is None:
                        raise web.HTTPError(404)
                return view(ctx, **values)
            finally:
                conn.close()

        return run

    def on_error(req, status, text):
        return text if req.path.startswith("/hooks/") else page(lambda ctx: pages.error(ctx, status))(req)

    app.on_error = on_error

    @app.post("/hooks/{shop}", csrf=False)
    def hook(req, shop):
        """Where the shops speak to us. The signature takes the place of a password."""
        if shop not in secrets:
            raise web.HTTPError(404)
        if req.body.startswith(b"webhook_id="):  # WooCommerce tries the address before using it, without a signature
            return ""
        conn = store.connect(database)
        try:
            flow.receive(conn, shop, req.header, req.body, secrets[shop], clock())
        except flow.Forged:
            raise web.HTTPError(401) from None
        finally:
            conn.close()
        wake()  # the shop does not wait for the software: it has its answer already
        return ""

    @app.get("/")
    @page
    def today(ctx):
        return pages.today(ctx)

    @app.get("/orders")
    @page
    def orders(ctx):
        return pages.orders(ctx)

    @app.get("/orders/{reference}")
    @page
    def order(ctx, row):
        return pages.order(ctx, row)

    def decide(ctx, row, act: Callable) -> web.Response:
        if not act(ctx.conn, row["reference"], ctx.now):
            return web.Response(pages.order(ctx, store.order(ctx.conn, row["reference"]), ctx.t("act.too.late")), 409)
        wake()
        return web.redirect(pages.address(row["reference"]))

    @app.post("/orders/{reference}/again")
    @page
    def again(ctx, row):
        return decide(ctx, row, flow.again)

    @app.post("/orders/{reference}/settle")
    @page
    def settle(ctx, row):
        return decide(ctx, row, flow.settle)

    @app.post("/products")
    @page
    def learn(ctx):
        sku, code = ctx.req.form.get("sku", ""), ctx.req.form.get("code", "")
        if not sku or code not in store.fact(ctx.conn, "products", {}):
            ctx.req.session["said"] = {"key": "act.no.product"}
            return web.redirect("/")
        left = flow.name_product(ctx.conn, sku, code, ctx.now)
        wake()
        ctx.req.session["said"] = {"key": "said.learned", "n": len(left)}
        return web.redirect("/")

    if company:

        @app.post("/try")
        def play(req):
            action = demo.TRIES.get(req.form.get("what", ""))
            if not action:
                raise web.HTTPError(404)
            with company.lock:
                req.session["said"] = action(company)
            return web.redirect("/")

    return app


def demonstrate(port: int, language: str) -> None:
    with tempfile.TemporaryDirectory() as folder:
        database = Path(folder, "orders.db")
        company = demo.Company(database, datetime.now(ZONE).date(), language)
        secret = web.load_secret(Path(folder, "secret.key"))
        try:
            web.serve(make_app(database, secret, demo.SECRETS, company.work, lambda: company.now, company), port)
        finally:
            company.conn.close()


# ---------------------------------------------------------------- the real thing


def software() -> Software:
    url, token = os.environ.get("SOFTWARE_URL"), os.environ.get("SOFTWARE_TOKEN")
    if not (url and token):
        raise SystemExit("SOFTWARE_URL and SOFTWARE_TOKEN say where the management software is, and with which key to speak to it.")
    return Software(url, token)


def open_database(folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    conn = store.connect(folder / "orders.db")
    if store.fact(conn, "start") is None:
        store.learn(conn, start=int(time.time()))  # older orders are not ours
    conn.close()
    return folder / "orders.db"


def keep_sending(database: Path, destination: Software, bell: threading.Event, stop: threading.Event) -> None:
    """The other half of the program: it sends while the pages answer. It rings at each message, and looks by itself too."""
    conn = store.connect(database)
    while not stop.is_set():
        bell.clear()
        try:
            flow.work(conn, destination, lambda: int(time.time()))
        except Exception:  # a full disk, for instance: tell it and go on
            traceback.print_exc()
        if not stop.is_set():
            bell.wait(10)
    conn.close()


def run(port: int, folder: Path) -> None:
    secrets = {shop: os.environ[name].encode() for shop, name in SECRETS.items() if os.environ.get(name)}
    if not secrets:
        raise SystemExit(f"Give the secret of at least one shop: {' or '.join(SECRETS.values())}.")
    destination, database, bell, stop = software(), open_database(folder), threading.Event(), threading.Event()
    sender = threading.Thread(target=keep_sending, args=(database, destination, bell, stop), daemon=True)
    sender.start()
    web.serve(make_app(database, web.load_secret(folder / "secret.key"), secrets, bell.set, lambda: int(time.time())), port)
    stop.set(), bell.set()
    sender.join(60)  # the order that is leaving finishes its journey


def compare(files: list[str], days: int, folder: Path) -> bool:
    """The files hold the lists given by the API of each shop, as they are. True if nothing needs a person."""
    orders = []
    for file in files:
        shop, _, path = file.partition("=")
        if shop not in SHOPS:
            raise SystemExit(f"{file}: write shopify=FILE or woocommerce=FILE.")
        if not Path(path).is_file():
            raise SystemExit(f"There is no file {path}.")
        found = json.loads(Path(path).read_text(encoding="utf-8"))
        orders += [(shop, order) for order in (found["orders"] if isinstance(found, dict) else found)]
    now, conn = int(time.time()), store.connect(open_database(folder))
    try:
        result = flow.compare(conn, orders, software(), (datetime.now(ZONE) - timedelta(days=days)).date(), now)
    except Unreachable as error:
        raise SystemExit(f"The software does not answer ({error}). Its list has not been compared.") from None
    finally:
        conn.close()
    print(f"{result['same']} the same on both sides")
    for found in ("fetched", "different"):
        print(f"{len(result[found])} {found}:", ", ".join(result[found]) or "none")
    return not result["different"]


def main() -> None:
    parser = argparse.ArgumentParser(description="Passes the orders of online shops on to a management software.")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--lang", choices=list(i18n.LANGUAGES), default="en", help="language of the invented products")
    parser.add_argument("--data", type=Path, default=HERE / "data", help="folder of the database, for run and compare")
    actions = parser.add_subparsers(dest="action")
    actions.add_parser("run", help="receive the messages of the shops and send the orders")
    side = actions.add_parser("compare", help="compare the list of the shops with the one of the software")
    side.add_argument("files", nargs="+", metavar="SHOP=FILE")
    side.add_argument("--days", type=int, default=7)
    options = parser.parse_args()
    if options.action == "run":
        run(options.port, options.data)
    elif options.action == "compare":
        raise SystemExit(0 if compare(options.files, options.days, options.data) else 1)
    else:
        demonstrate(options.port, options.lang)


if __name__ == "__main__":
    main()
