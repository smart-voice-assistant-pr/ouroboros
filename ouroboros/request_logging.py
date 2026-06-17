from __future__ import annotations

import json
import logging
import logging.handlers
import pathlib
import time
import traceback
from urllib.parse import parse_qs, urlencode

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from ouroboros.config import get_request_log_config

log = logging.getLogger("ouroboros.requests")

_LOGGED_PREFIXES = ("/api/", "/auth/")

_SECRET_PATH_PREFIXES = ("/auth/",)
_SECRET_PATHS = {"/api/settings"}

_SECRET_KEY_HINTS = ("password", "token", "secret", "api_key", "apikey", "key", "authorization")

_REDACTED = "[redacted]"


def init_request_logger(log_dir: pathlib.Path) -> None:
    """Attach a rotating file handler for request logs (idempotent)."""
    target = pathlib.Path(log_dir) / "requests.log"
    for handler in log.handlers:
        if isinstance(handler, logging.handlers.RotatingFileHandler) and \
                pathlib.Path(getattr(handler, "baseFilename", "")) == target.resolve():
            return
    log_dir.mkdir(parents=True, exist_ok=True)
    handler = logging.handlers.RotatingFileHandler(
        target, maxBytes=2 * 1024 * 1024, backupCount=3, encoding="utf-8",
    )
    handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))
    log.addHandler(handler)
    log.setLevel(logging.INFO)
    log.propagate = False


def _is_logged_path(path: str) -> bool:
    return any(path.startswith(prefix) for prefix in _LOGGED_PREFIXES)


def _is_secret_path(path: str) -> bool:
    return path in _SECRET_PATHS or any(path.startswith(p) for p in _SECRET_PATH_PREFIXES)


def _is_secret_key(key: str) -> bool:
    low = key.lower()
    return any(hint in low for hint in _SECRET_KEY_HINTS)


def _redact_query(query: str, path: str) -> str:
    if not query:
        return ""
    if _is_secret_path(path):
        return _REDACTED
    try:
        params = parse_qs(query, keep_blank_values=True)
    except Exception:
        return _REDACTED
    redacted = {
        key: [_REDACTED] if _is_secret_key(key) else values
        for key, values in params.items()
    }
    return urlencode(redacted, doseq=True)


def _redact_json(value: object) -> object:
    if isinstance(value, dict):
        return {
            key: (_REDACTED if _is_secret_key(str(key)) else _redact_json(val))
            for key, val in value.items()
        }
    if isinstance(value, list):
        return [_redact_json(item) for item in value]
    return value


def _format_body(raw: bytes, path: str, max_body: int) -> str:
    """Return a log-safe, redacted, length-capped rendering of a body."""
    if _is_secret_path(path):
        return _REDACTED
    if not raw:
        return ""
    try:
        parsed = json.loads(raw.decode("utf-8"))
        text = json.dumps(_redact_json(parsed), ensure_ascii=False, separators=(",", ":"))
    except Exception:
        text = raw.decode("utf-8", "replace")
    if max_body and len(text) > max_body:
        return f"{text[:max_body]}…(truncated, {len(text)} chars total)"
    return text


class RequestLoggingMiddleware:
    """Log endpoint requests, responses, and unhandled exceptions."""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "") or "/"
        cfg = get_request_log_config()
        if not cfg["enabled"] or not _is_logged_path(path):
            await self.app(scope, receive, send)
            return

        method = str(scope.get("method", "GET") or "GET")
        query = _redact_query(scope.get("query_string", b"").decode("latin-1"), path)
        capture_bodies = bool(cfg["bodies"])
        max_body = int(cfg["max_body"])

        req_chunks: list[bytes] = []
        req_size = 0

        async def wrapped_receive() -> Message:
            nonlocal req_size
            message = await receive()
            if message["type"] == "http.request":
                body = message.get("body", b"") or b""
                req_size += len(body)
                if capture_bodies and sum(len(c) for c in req_chunks) < max_body:
                    req_chunks.append(body)
            return message

        status_code = 0
        resp_chunks: list[bytes] = []
        resp_size = 0

        async def wrapped_send(message: Message) -> None:
            nonlocal status_code, resp_size
            if message["type"] == "http.response.start":
                status_code = int(message.get("status", 0))
            elif message["type"] == "http.response.body":
                body = message.get("body", b"") or b""
                resp_size += len(body)
                if capture_bodies and sum(len(c) for c in resp_chunks) < max_body:
                    resp_chunks.append(body)
            await send(message)

        started = time.perf_counter()
        target = f"{method} {path}" + (f"?{query}" if query else "")
        try:
            await self.app(scope, wrapped_receive, wrapped_send)
        except Exception:
            elapsed_ms = (time.perf_counter() - started) * 1000.0
            log.error(
                "%s -> EXCEPTION after %.1fms\n%s",
                target, elapsed_ms, traceback.format_exc().rstrip(),
            )
            raise
        else:
            elapsed_ms = (time.perf_counter() - started) * 1000.0
            extra = ""
            if capture_bodies:
                req_body = _format_body(b"".join(req_chunks), path, max_body)
                resp_body = _format_body(b"".join(resp_chunks), path, max_body)
                if req_body:
                    extra += f" req_body={req_body}"
                if resp_body:
                    extra += f" resp_body={resp_body}"
            log.info(
                "%s -> %d in %.1fms (req=%dB resp=%dB)%s",
                target, status_code, elapsed_ms, req_size, resp_size, extra,
            )
