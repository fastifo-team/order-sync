# Order sync

**The orders of a Shopify or WooCommerce shop enter the management software by themselves: each one once, and none forgotten, even after a breakdown.**

[Version française](README.fr.md). A demonstration by [Fastifo](https://fastifo.com): the company Orvane, its shops and its customers are invented.

![24 hours of orders. Each thread goes from the purchase in the shop to its arrival in the software; the slanted ones had to wait while the software was silent](docs/en.png)

## What it changes

- **Nobody types orders again.** Customer, products, delivery and VAT arrive in the software as soon as the order is paid.
- **A breakdown costs nothing.** In this demonstration the software is silent for nine hours during the night. Ten orders wait, then leave by themselves when it comes back.
- **What the shop forgot to say is found.** A shop's messages can get lost: [Shopify itself says so](https://shopify.dev/docs/apps/build/webhooks). Comparing the list of the shop with the one of the software finds the missing orders, and sends them.
- **A doubt goes to a person.** Unknown product, order changed or cancelled too late, total that does not add up: the order stops, with the reason and what to do.

## Try to break it

You need Python 3.10 or later, and nothing else. On Windows, write `python` instead of `python3`, and run `pip install tzdata` once: Windows has no list of time zones.

```bash
git clone https://github.com/fastifo-team/order-sync.git
cd order-sync
python3 app.py
```

Then open http://127.0.0.1:8000. A row of buttons plays everything that goes wrong in real life:

| You click on | What happens |
|---|---|
| The software stops, then A customer buys | The order waits. It leaves when the software is back |
| Its answer gets lost | Did the order arrive or not? The connector asks before it sends again: one order, not two |
| The same message comes twice | The second one changes nothing |
| A message gets lost | Comparing both lists finds the order |
| An unknown product | The order stops. A person says once which product it is, and the next orders pass |
| A customer cancels | The order is already in the software: a person is asked to cancel it there |
| A false order | It is not signed by the shop: refused |

![An order: its lines on both sides, what happened to it, and what the shop wrote](docs/detail-en.png)

## With a real shop

The settings are in the environment, never in a file:

| Variable | What it is |
|---|---|
| `SHOPIFY_SECRET`, `WOOCOMMERCE_SECRET` | The secret with which the shop signs its messages. One of the two is enough |
| `SOFTWARE_URL`, `SOFTWARE_TOKEN` | The address of the management software, and the key to speak to it |

`python3 app.py run` starts the connector on 127.0.0.1. In the shop, add webhooks for the orders created and updated, to the address `/hooks/shopify` or `/hooks/woocommerce`. That address is the only one to open to the internet, since the pages have no sign-in. With nginx:

```nginx
location /hooks/ {
    proxy_pass http://127.0.0.1:8000;
}
```

Once a night, give it the lists that the shops export through their API:

```bash
python3 app.py compare shopify=shopify.json woocommerce=woocommerce.json --days 7
```

## In your company

[software.py](software.py) is the only file that knows the management software. We would write it for yours, whatever its name, as long as it has an API or accepts files.

This demonstration was written from the documentation of Shopify and WooCommerce, and tested with orders in their formats. It has not yet been connected to a real shop. It knows euros and French VAT rates. Partial refunds are not passed on. How long the details of the customers are kept has to be decided with you: here nothing is erased.

## Inside

Python, with its standard library only.

| File | What it holds |
|---|---|
| [sources.py](sources.py) | Reads the messages of the shops, and checks their signature |
| [mapping.py](mapping.py) | Turns an order into a document of the software: codes, VAT, rounding |
| [flow.py](flow.py) | What leaves, what waits, what needs a person |
| [software.py](software.py) | Speaks to the management software |
| [store.py](store.py) | Messages kept word for word, orders and their story, in SQLite |
| [app.py](app.py), [pages.py](pages.py), [texts.py](texts.py) | The pages, in English and in French |
| [demo.py](demo.py) | The invented shops and software, with a clock that can be moved |
| [web.py](web.py), [i18n.py](i18n.py) | The small base shared by our demonstrations |

`python3 -m unittest` runs the 131 tests. Among them: a power cut just before an order leaves, another just after, and two programs that pick the same order at the same instant.

## Contact

Does somebody in your company copy orders from one screen to another? [Write to us](https://fastifo.com/contact).

© 2026 Fastifo. You may read and run this code to judge our work. For any other use, [ask us](LICENSE).
