"""A small web layer on top of Python's standard library.

Routes, forms, signed sessions, protection against forged requests and safe HTML,
so that this demo starts with one command and nothing to install.
The application is plain WSGI: it also runs behind gunicorn, uWSGI or mod_wsgi.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import html
import json
import mimetypes
import os
import re
import secrets
import socketserver
import traceback
from email import message_from_bytes
from http import HTTPStatus
from http.cookies import CookieError, SimpleCookie
from pathlib import Path
from typing import Any, Callable, Iterable
from urllib.parse import parse_qs, urlencode
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server

MAX_BODY = 5 * 1024 * 1024
SECURITY_HEADERS = [
    (
        "Content-Security-Policy",
        "default-src 'self'; img-src 'self' data: blob:; object-src 'none'; "
        "base-uri 'none'; form-action 'self'; frame-ancestors 'self'",
    ),
    ("X-Content-Type-Options", "nosniff"),
    ("Referrer-Policy", "same-origin"),
]


# ---------------------------------------------------------------- safe HTML


class Safe(str):
    """HTML that has already been escaped."""


def esc(value: Any) -> Safe:
    """Escape a value for HTML. Lists are joined, None gives nothing, Safe text is kept."""
    if isinstance(value, Safe):
        return value
    if value is None:
        return Safe("")
    if isinstance(value, str) or not isinstance(value, Iterable):
        return Safe(html.escape(str(value)))
    return Safe("".join(esc(item) for item in value))


def tpl(template: str, **values: Any) -> Safe:
    """Fill an HTML template. Every value is escaped unless it is already Safe."""
    return Safe(template.format(**{name: esc(value) for name, value in values.items()}))


# ---------------------------------------------------------------- requests and responses


class HTTPError(Exception):
    def __init__(self, status: int, message: str = ""):
        super().__init__(message or HTTPStatus(status).phrase)
        self.status = status


class Upload:
    def __init__(self, name: str, content: bytes):
        self.name = os.path.basename(name.replace("\\", "/"))[-120:]
        self.content = content


class Request:
    def __init__(self, environ: dict, secret: bytes):
        self.environ = environ
        self.method = environ["REQUEST_METHOD"].upper()
        self.path = environ.get("PATH_INFO") or "/"
        self.query = _flatten(environ.get("QUERY_STRING", ""))
        self.body = self._read_body()
        self.form, self.files = self._read_form()
        self._secret = secret
        self._saved = self._read_cookie()
        self.session = json.loads(self._saved)

    def header(self, name: str) -> str:
        key = name.upper().replace("-", "_")
        return self.environ.get(key if key.startswith("CONTENT_") else "HTTP_" + key, "")

    def json(self) -> Any:
        try:
            return json.loads(self.body)
        except ValueError:
            raise HTTPError(400, "This is not valid JSON.") from None

    # The session travels in a signed cookie: readable by the visitor, impossible to change.

    def csrf_token(self) -> str:
        return self.session.setdefault("csrf", secrets.token_urlsafe(18))

    def csrf_ok(self) -> bool:
        expected = self.session.get("csrf", "")
        given = self.form.get("_csrf", "") or self.header("X-CSRF")
        return bool(expected) and hmac.compare_digest(given.encode(), expected.encode())

    def cookie_header(self) -> list[tuple[str, str]]:
        current = json.dumps(self.session, sort_keys=True)
        if current == self._saved:
            return []
        payload = base64.urlsafe_b64encode(current.encode()).decode().rstrip("=")
        secure = "; Secure" if self.environ.get("wsgi.url_scheme") == "https" else ""
        value = f"session={payload}.{self._sign(payload)}; Path=/; HttpOnly; SameSite=Lax{secure}"
        return [("Set-Cookie", value)]

    def _sign(self, payload: str) -> str:
        return hmac.new(self._secret, payload.encode(), hashlib.sha256).hexdigest()

    def _read_cookie(self) -> str:
        try:
            raw = SimpleCookie(self.environ.get("HTTP_COOKIE", ""))["session"].value
            payload, signature = raw.rsplit(".", 1)
            if hmac.compare_digest(signature.encode(), self._sign(payload).encode()):
                return base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)).decode()
        except (KeyError, ValueError, CookieError):
            pass
        return "{}"

    def _read_body(self) -> bytes:
        try:
            length = int(self.environ.get("CONTENT_LENGTH") or 0)
        except ValueError:
            raise HTTPError(400) from None
        if length > MAX_BODY:
            raise HTTPError(413, "This file is too large (5 MB at most).")
        body = self.environ["wsgi.input"].read(length) if length > 0 else b""
        if len(body) < length:
            raise HTTPError(400, "The connection was cut before the end.")
        return body

    def _read_form(self) -> tuple[dict[str, str], dict[str, Upload]]:
        kind = self.environ.get("CONTENT_TYPE", "")
        if kind.startswith("application/x-www-form-urlencoded"):
            self.lists = parse_qs(self.body.decode("utf-8", "replace"), keep_blank_values=True)
            return {key: values[-1] for key, values in self.lists.items()}, {}
        self.lists = {}
        if not kind.startswith("multipart/form-data"):
            return {}, {}
        files = {}
        message = message_from_bytes(b"Content-Type: " + kind.encode("latin-1") + b"\r\n\r\n" + self.body)
        for part in message.get_payload() if message.is_multipart() else []:
            name = part.get_param("name", header="content-disposition")
            content = part.get_payload(decode=True) or b""
            if part.get_filename() is None:
                self.lists.setdefault(name, []).append(content.decode("utf-8", "replace"))
            elif content:
                files[name] = Upload(part.get_filename(), content)
        return {key: values[-1] for key, values in self.lists.items()}, files


class Response:
    def __init__(
        self,
        body: str | bytes = "",
        status: int = 200,
        content_type: str = "text/html; charset=utf-8",
        headers: Iterable[tuple[str, str]] = (),
    ):
        self.body = body.encode() if isinstance(body, str) else body
        self.status = status
        self.headers = [("Content-Type", content_type), *headers]


def redirect(path: str) -> Response:
    """Send the visitor to another page of this site, never elsewhere."""
    if not path.startswith("/") or path.startswith(("//", "/\\")):
        path = "/"
    return Response(status=303, headers=[("Location", path)])


def as_json(value: Any, status: int = 200) -> Response:
    """Never kept: without network, a browser may hand an old answer to the program, as if the server had just spoken."""
    return Response(json.dumps(value, ensure_ascii=False), status, "application/json; charset=utf-8", [("Cache-Control", "no-store")])


def with_query(path: str, **values: Any) -> str:
    kept = {name: value for name, value in values.items() if value not in ("", None)}
    return path + ("?" + urlencode(kept) if kept else "")


def _flatten(text: str) -> dict[str, str]:
    return {key: values[-1] for key, values in parse_qs(text, keep_blank_values=True).items()}


# ---------------------------------------------------------------- application


class App:
    """A list of routes. A view receives the request and returns HTML or a Response."""

    def __init__(self, secret: bytes, static: Path | None = None, on_error: Callable | None = None):
        self.secret = secret
        self.static = static.resolve() if static else None
        self.on_error = on_error
        self.routes: list[tuple[str, re.Pattern, Callable, bool]] = []

    def route(self, method: str, pattern: str, csrf: bool = True) -> Callable:
        """`/orders/{number}` gives a text to the view, `/requests/{id:int}` a whole number."""
        regex = ""
        for i, part in enumerate(re.split(r"\{([\w:]+)\}", pattern)):
            name, _, kind = part.partition(":")
            allowed = "[0-9]{1,9}" if kind else "[^/]+"
            regex += f"(?P<{name}>{allowed})" if i % 2 else re.escape(part)
        whole = set(re.findall(r"\{(\w+):int\}", pattern))

        def register(view: Callable) -> Callable:
            def call(req: Request, **found: str) -> Any:
                return view(req, **{k: int(v) if k in whole else v for k, v in found.items()})

            self.routes.append((method, re.compile(regex), call, csrf))
            return view

        return register

    def get(self, pattern: str) -> Callable:
        return self.route("GET", pattern)

    def post(self, pattern: str, csrf: bool = True) -> Callable:
        return self.route("POST", pattern, csrf)

    def dispatch(self, req: Request) -> Response:
        if self.static and req.path.startswith("/static/"):
            return self._static_file(req.path.removeprefix("/static/"))
        method = "GET" if req.method == "HEAD" else req.method
        path_exists = False
        for route_method, regex, view, csrf in self.routes:
            match = regex.fullmatch(req.path)
            if not match:
                continue
            path_exists = True
            if route_method != method:
                continue
            if method == "POST" and csrf and not req.csrf_ok():
                raise HTTPError(403, "This form has expired. Go back, reload the page and try again.")
            result = view(req, **match.groupdict())
            return result if isinstance(result, Response) else Response(result)
        raise HTTPError(405 if path_exists else 404)

    def __call__(self, environ: dict, start_response: Callable) -> list[bytes]:
        req, cookies = None, []
        try:
            req = Request(environ, self.secret)
            response = self.dispatch(req)
            cookies = req.cookie_header()
        except HTTPError as error:
            response = self._error(req, error.status, str(error))
        except Exception:
            traceback.print_exc()
            response = self._error(req, 500, "Something went wrong on our side.")
        headers = [*response.headers, *cookies, *SECURITY_HEADERS]
        headers.append(("Content-Length", str(len(response.body))))
        start_response(f"{response.status} {HTTPStatus(response.status).phrase}", headers)
        return [b"" if environ["REQUEST_METHOD"] == "HEAD" else response.body]

    def _error(self, req: Request | None, status: int, message: str) -> Response:
        if self.on_error and req:
            return Response(self.on_error(req, status, message), status)
        return Response(tpl("<!doctype html><title>{s}</title><p>{m}</p>", s=status, m=message), status)

    def _static_file(self, name: str) -> Response:
        path = (self.static / name).resolve()
        if not path.is_relative_to(self.static) or not path.is_file():
            raise HTTPError(404)
        kind = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        if kind.startswith("text/") or kind.endswith("javascript"):
            kind += "; charset=utf-8"
        return Response(path.read_bytes(), 200, kind, [("Cache-Control", "public, max-age=3600")])


def load_secret(path: Path) -> bytes:
    """Read the key that signs sessions; create it the first time, readable by its owner only."""
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as file:
            file.write(secrets.token_bytes(32))
    return path.read_bytes()


# ---------------------------------------------------------------- local server


class _Server(socketserver.ThreadingMixIn, WSGIServer):
    daemon_threads = True

    def server_bind(self) -> None:
        """Python would ask the network for the name of this machine: some Macs take half a minute to answer."""
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]
        self.setup_environ()


class _Handler(WSGIRequestHandler):
    def log_message(self, *args: Any) -> None:
        """Stay quiet: the demo prints only what matters."""


def serve(app: App, port: int, host: str = "127.0.0.1") -> None:
    try:
        server = make_server(host, port, app, _Server, _Handler)
    except (OSError, OverflowError) as error:  # most of the time, another program is already there
        raise SystemExit(f"Port {port} cannot be used ({getattr(error, 'strerror', None) or error}). Try another one: --port 8010") from None
    with server:
        print(f"Open http://{host}:{port} in your browser. Press Ctrl+C to stop.")
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print("\nStopped.")
