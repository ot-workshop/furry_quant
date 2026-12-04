"""Restricted same-origin forwarding for a personal formula preview."""

from __future__ import annotations

import argparse
import json
import ssl
from datetime import datetime, timezone
from ipaddress import IPv4Address
from pathlib import Path
from threading import Timer

import httpx
import uvicorn
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect, Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from finance_quant.web.client_connection import while_connected

_DRAFT = b"/api/v1/formulas/draft"
_ALLOWED_WRITES = {_DRAFT, b"/api/v1/formulas", b"/api/v1/formulas/validate", b"/api/v1/formulas/preview"}
_REQUEST_HEADERS = ("accept", "accept-encoding", "if-none-match", "if-modified-since", "range", "idempotency-key")
_RESPONSE_HEADERS = {
    b"content-type",
    b"content-length",
    b"cache-control",
    b"content-encoding",
    b"content-disposition",
    b"etag",
    b"last-modified",
    b"vary",
    b"accept-ranges",
    b"content-range",
}
_MAX_BODY = 65536


def _grant(path: Path) -> tuple[set[str], datetime]:
    decision = json.loads(path.read_bytes())
    peers = {str(IPv4Address(peer)) for peer in decision["peers"]}
    expires = datetime.fromisoformat(decision["expires"])
    if expires.tzinfo is None:
        raise ValueError("Preview grant must include a time zone")
    return peers, expires


def _denial(status: int, detail: str) -> JSONResponse:
    return JSONResponse({"detail": detail}, status_code=status, headers={"Cache-Control": "no-store"})


def mobile_preview(bind: IPv4Address, port: int, upstream_port: int, grant: Path) -> ASGIApp:
    host = f"{bind}:{port}"
    origin = f"http://{host}"
    upstream = httpx.URL(f"http://127.0.0.1:{upstream_port}")
    # HTTPX prepares a TLS context even for this plaintext upstream. Load roots
    # once, outside request handling, so asset requests cannot block each other.
    tls_context = ssl.create_default_context()

    async def route(scope: Scope, receive: Receive, send: Send) -> None:
        request = Request(scope, receive)

        async def deny(status: int, detail: str) -> None:
            await _denial(status, detail)(scope, receive, send)

        try:
            peers, expires = await run_in_threadpool(_grant, grant)
        except (KeyError, OSError, TypeError, ValueError):
            peers, expires = set(), datetime.now(timezone.utc)
        if not request.client or request.client.host not in peers or datetime.now(timezone.utc) >= expires:
            await deny(403, "此手机的试用连接尚未授权，或已到期。")
            return
        if request.headers.get("host") != host:
            await deny(400, "请使用试用链接中的内网地址。")
            return
        path = scope["raw_path"]
        if not path.startswith(b"/") or path.startswith(b"//"):
            await deny(400, "无效请求路径。")
            return

        headers = {key: request.headers[key] for key in _REQUEST_HEADERS if key in request.headers}
        body = None
        if request.method == "POST":
            if path not in _ALLOWED_WRITES or request.headers.get("origin") != origin:
                await deny(403, "手机入口仅接收生成、校验、试算和保存的同源请求。")
                return
            media_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
            if media_type != "application/json" or "transfer-encoding" in request.headers:
                await deny(415, "请求需要 JSON 正文。")
                return
            try:
                length = int(request.headers.get("content-length", "0"))
            except ValueError:
                await deny(400, "无效正文长度。")
                return
            if not 0 < length <= _MAX_BODY:
                await deny(413, "请求正文超出试用范围。")
                return
            try:
                body = await request.body()
            except ClientDisconnect:
                return
            headers.update({"origin": str(upstream), "content-type": "application/json"})
        elif request.method not in {"GET", "HEAD"}:
            await deny(405, "试用入口不支持此请求方法。")
            return

        query = scope["query_string"]
        url = upstream.copy_with(raw_path=path + (b"?" + query if query else b""))
        is_draft = request.method == "POST" and path == _DRAFT
        timeout = httpx.Timeout(45.0, read=None if is_draft else 45.0)

        async def forward() -> None:
            started = False
            try:
                async with (
                    httpx.AsyncClient(timeout=timeout, trust_env=False, verify=tls_context) as client,
                    client.stream(request.method, url, content=body, headers=headers) as reply,
                ):
                    await send(
                        {
                            "type": "http.response.start",
                            "status": reply.status_code,
                            "headers": [
                                (key.lower(), value)
                                for key, value in reply.headers.raw
                                if key.lower() in _RESPONSE_HEADERS
                            ],
                        }
                    )
                    started = True
                    if request.method != "HEAD":
                        async for chunk in reply.aiter_raw():
                            await send({"type": "http.response.body", "body": chunk, "more_body": True})
                    await send({"type": "http.response.body", "body": b""})
            except httpx.HTTPError:
                if started:
                    raise
                await deny(502, "暂时无法读取试用服务，请重试。")

        await while_connected(receive, forward())

    return route


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bind", required=True, type=IPv4Address, help="Specific preview interface")
    parser.add_argument("--port", required=True, type=int)
    parser.add_argument("--upstream-port", required=True, type=int, help="API port on 127.0.0.1")
    parser.add_argument("--grant", required=True, type=Path, help="JSON file containing peers and expires")
    args = parser.parse_args()
    if args.bind.is_unspecified or args.bind.is_multicast:
        parser.error("--bind must name a single interface address")
    if not all(1 <= port <= 65535 for port in (args.port, args.upstream_port)):
        parser.error("ports must be between 1 and 65535")
    _, expires = _grant(args.grant)
    seconds = (expires - datetime.now(timezone.utc)).total_seconds()
    if not 0 < seconds <= 8 * 60 * 60:
        parser.error("preview grant must expire within the next 8 hours")
    app = mobile_preview(args.bind, args.port, args.upstream_port, args.grant)
    server = uvicorn.Server(
        uvicorn.Config(
            app,
            host=str(args.bind),
            port=args.port,
            proxy_headers=False,
            access_log=False,
            lifespan="off",
            timeout_graceful_shutdown=5,
        )
    )

    def expire() -> None:
        server.should_exit = True

    timer = Timer(seconds, expire)
    timer.daemon = True
    timer.start()
    try:
        server.run()
    finally:
        timer.cancel()


if __name__ == "__main__":
    main()
