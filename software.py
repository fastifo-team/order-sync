"""The management software, seen through its API. This is the only file to rewrite for another software.

    GET  /products                  [{"code", "name"}]
    GET  /orders?reference=S-4811   [{"number", "reference", "total"}], empty if it does not have it
    GET  /orders?since=2026-12-01   the same, for all the orders dated from that day
    POST /orders                    the document made by mapping.py; gives back {"number"}

What matters is to tell apart three kinds of failure, because they do not call for the same answer:
the software does not answer (everybody waits), it stumbles on this order (try again), it refuses it (a person must look).
"""
from __future__ import annotations

import http.client
import json
import urllib.error
import urllib.request
from datetime import date
from typing import Any, Callable
from urllib.parse import quote

from sources import cents

Answer = tuple[int, Callable[[str], Any], bytes]


class Unreachable(Exception):
    """The software does not answer. It may have received the order all the same."""

    def __init__(self, reason: str, wait: int = 0):
        super().__init__(reason)
        self.wait = wait  # seconds, when the software asks for some rest


class Failed(Exception):
    """The software has stumbled on this order. It may have recorded it all the same."""


class Refused(Exception):
    """The software has read the order and does not want it."""


def over_http(method: str, url: str, headers: dict[str, str], body: bytes | None, timeout: float) -> Answer:
    try:
        with urllib.request.urlopen(urllib.request.Request(url, body, headers, method=method), timeout=timeout) as answer:
            return answer.status, answer.headers.get, answer.read()
    except urllib.error.HTTPError as error:
        with error:
            return error.code, error.headers.get, error.read()
    except (OSError, http.client.HTTPException) as error:
        raise Unreachable(str(getattr(error, "reason", error)) or type(error).__name__) from None


def a_list(found: Any) -> list:
    if not isinstance(found, list):
        raise TypeError("A list was expected.")
    return found


class Software:
    def __init__(self, url: str, token: str, call: Callable[..., Answer] = over_http, timeout: float = 10):
        self.url, self.token, self.call, self.timeout = url.rstrip("/"), token, call, timeout

    def products(self) -> dict[str, str]:
        return self._ask("GET", "/products", read=lambda found: {str(p["code"]): str(p["name"]) for p in a_list(found)})

    def find(self, reference: str) -> str | None:
        """The number of an order that the software already has. Asked each time we are not sure.

        Only an empty list means that it does not have it: with any other strange answer, we would send the order twice.
        """
        def read(found: Any) -> str | None:
            return str(found[0]["number"]) if a_list(found) else None

        try:
            return self._ask("GET", f"/orders?reference={quote(reference, safe='')}", read=read)
        except Refused as refusal:  # the question is refused, not the order
            raise Failed(str(refusal)) from None

    def create(self, document: dict) -> str:
        return self._ask("POST", "/orders", document, read=lambda found: str(found["number"]))

    def orders(self, since: date) -> list[dict]:
        def read(found: Any) -> list[dict]:
            return [{"number": str(o["number"]), "reference": o["reference"], "total": cents(str(o["total"]))} for o in a_list(found)]

        return self._ask("GET", f"/orders?since={since}", read=read)

    def _ask(self, method: str, path: str, content: Any = None, *, read: Callable[[Any], Any]) -> Any:
        headers = {"Authorization": "Bearer " + self.token, "Content-Type": "application/json", "Accept": "application/json"}
        body = None if content is None else json.dumps(content).encode()
        status, header, answer = self.call(method, self.url + path, headers, body, self.timeout)
        if status in (401, 403):  # nothing to do with the order: our key has expired or has been changed
            raise Unreachable("key")
        if status in (429, 502, 503, 504):
            wait = header("Retry-After") or ""
            raise Unreachable(f"HTTP {status}", int(wait) if wait.isdecimal() else 0)
        if status >= 500:
            raise Failed(f"HTTP {status}")
        try:
            found = json.loads(answer)
        except ValueError:
            raise Failed(f"HTTP {status}, unreadable answer") from None
        if status >= 400:
            raise Refused(str(found.get("error") or f"HTTP {status}") if isinstance(found, dict) else f"HTTP {status}")
        try:
            return read(found)
        except (ArithmeticError, IndexError, KeyError, TypeError, ValueError):
            raise Failed(f"HTTP {status}, unexpected answer") from None
