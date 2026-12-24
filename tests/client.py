"""A visitor for the tests: it calls the application directly, keeps its cookies and fills forms."""
from __future__ import annotations

import io
import re
from urllib.parse import urlencode


class Page:
    def __init__(self, status: int, headers: list[tuple[str, str]], body: bytes):
        self.status, self.headers, self.body = status, dict(headers), body
        self.text = body.decode("utf-8", "replace")
        self.location = self.headers.get("Location")


class Client:
    def __init__(self, app):
        self.app, self.cookie, self.csrf = app, "", ""

    def request(self, method: str, url: str, body: bytes = b"", **headers: str) -> Page:
        path, _, query = url.partition("?")
        environ = {
            "REQUEST_METHOD": method,
            "PATH_INFO": path,
            "QUERY_STRING": query,
            "CONTENT_LENGTH": str(len(body)),
            "wsgi.input": io.BytesIO(body),
            "wsgi.url_scheme": "http",
            "HTTP_COOKIE": self.cookie,
            **headers,
        }
        answer = {}

        def start_response(status, response_headers):
            answer.update(status=int(status[:3]), headers=response_headers)

        content = b"".join(self.app(environ, start_response))
        page = Page(answer["status"], answer["headers"], content)
        if "Set-Cookie" in page.headers:
            self.cookie = page.headers["Set-Cookie"].split(";")[0]
        token = re.search(r'name="_csrf" value="([^"]+)"', page.text)
        self.csrf = token[1] if token else self.csrf
        return page

    def get(self, url: str, **headers: str) -> Page:
        return self.request("GET", url, **headers)

    def post(self, url: str, data=(), token: bool = True) -> Page:
        pairs = list(data.items() if isinstance(data, dict) else data)
        if token:
            pairs.append(("_csrf", self.csrf))
        kind = "application/x-www-form-urlencoded"
        return self.request("POST", url, urlencode(pairs).encode(), CONTENT_TYPE=kind)
