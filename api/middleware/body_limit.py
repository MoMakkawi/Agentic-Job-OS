"""Pure ASGI middleware enforcing maximum HTTP request body size."""

from __future__ import annotations

import json
import uuid

from starlette.types import ASGIApp, Message, Receive, Scope, Send


def _current_request_id(scope: Scope) -> str:
    state = scope.get("state") or {}
    req_id = state.get("request_id")
    if req_id:
        return str(req_id)
    for raw_k, raw_v in scope.get("headers") or []:
        if raw_k.lower() == b"x-request-id":
            val = raw_v.decode("latin-1", errors="ignore").strip()
            if val:
                return val[:64]
    return f"req_{uuid.uuid4().hex[:12]}"


class _BodyTooLarge(Exception):
    pass


class BodySizeLimitMiddleware:
    """Rejects requests whose Content-Length or streamed body exceeds `max_bytes`."""

    def __init__(self, app: ASGIApp, max_bytes: int = 1_048_576) -> None:
        self.app = app
        self.max_bytes = max(1024, int(max_bytes))

    async def _send_413(self, scope: Scope, send: Send) -> None:
        req_id = _current_request_id(scope)
        payload = json.dumps(
            {
                "error": {
                    "code": "PAYLOAD_TOO_LARGE",
                    "message": f"Request body exceeds maximum allowed size ({self.max_bytes} bytes).",
                    "request_id": req_id,
                }
            }
        ).encode("utf-8")
        await send(
            {
                "type": "http.response.start",
                "status": 413,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(payload)).encode("ascii")),
                    (b"x-request-id", req_id.encode("latin-1")),
                ],
            }
        )
        await send({"type": "http.response.body", "body": payload})

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        # Fast-reject via Content-Length header when provided
        for raw_k, raw_v in scope.get("headers") or []:
            if raw_k.lower() == b"content-length":
                try:
                    if int(raw_v.decode("ascii").strip()) > self.max_bytes:
                        await self._send_413(scope, send)
                        return
                except ValueError:
                    pass
                break

        # Guard against chunked / missing Content-Length streaming payloads
        received_bytes = 0
        response_started = False

        async def _guarded_receive() -> Message:
            nonlocal received_bytes
            message = await receive()
            if message["type"] == "http.request":
                body = message.get("body") or b""
                received_bytes += len(body)
                if received_bytes > self.max_bytes:
                    raise _BodyTooLarge()
            return message

        async def _tracking_send(message: Message) -> None:
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, _guarded_receive, _tracking_send)
        except _BodyTooLarge:
            if not response_started:
                await self._send_413(scope, send)
