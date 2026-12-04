"""Socket-level regression for cancellation of a pending model response."""

from __future__ import annotations

import asyncio
import json
import socket
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from ipaddress import IPv4Address

import pytest
import uvicorn
from fastapi import FastAPI, Request, Response

from finance_quant.application.formula_drafts import FormulaDraftInference
from finance_quant.web.formula_library import formula_library_router
from finance_quant.web.mobile_preview import mobile_preview
from support.fakes import make_service


@asynccontextmanager
async def listen(app, factory=False):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        if factory:
            app = app(port)
        server = uvicorn.Server(
            uvicorn.Config(app, lifespan="off", log_level="error", proxy_headers=False, timeout_graceful_shutdown=2)
        )
        task = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            async with asyncio.timeout(5):
                while not server.started:
                    await asyncio.sleep(0.01)
            yield port
        finally:
            server.should_exit = True
            await task


@pytest.mark.parametrize("through_mobile", [False, True])
def test_client_disconnect_closes_waiting_model(tmp_path, monkeypatch, through_mobile):
    monkeypatch.delenv("ALLOWED_ORIGINS", raising=False)

    async def exercise():
        model_app = FastAPI()
        started = asyncio.Event()
        closed = asyncio.Event()

        @model_app.post("/model")
        async def model(request: Request):
            await request.body()
            started.set()
            while (await request.receive())["type"] != "http.disconnect":
                pass
            closed.set()
            return Response(status_code=204)

        async def send_and_close(port):
            _, writer = await asyncio.open_connection("127.0.0.1", port)
            body = b'{"description":"wait for the model"}'
            origin = f"http://127.0.0.1:{port}"
            request = (
                f"POST /api/v1/formulas/draft HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
                f"Origin: {origin}\r\nContent-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n"
            )
            try:
                writer.write(request.encode() + body)
                await writer.drain()
                await asyncio.wait_for(started.wait(), 5)
            finally:
                writer.close()
                await writer.wait_closed()
            await asyncio.wait_for(closed.wait(), 2)

        async with listen(model_app) as model_port:
            inference = FormulaDraftInference(f"http://127.0.0.1:{model_port}/model", "fixture")
            app = FastAPI()
            service = make_service(tmp_path / "runs", tmp_path / "data")
            app.include_router(formula_library_router(service, None, inference))
            async with listen(app) as api_port:
                if through_mobile:
                    grant = tmp_path / "allow.json"
                    grant.write_text(
                        json.dumps(
                            {
                                "peers": ["127.0.0.1"],
                                "expires": (datetime.now(timezone.utc) + timedelta(minutes=2)).isoformat(),
                            }
                        ),
                        encoding="utf-8",
                    )
                    async with listen(
                        lambda port: mobile_preview(IPv4Address("127.0.0.1"), port, api_port, grant), factory=True
                    ) as mobile_port:
                        await send_and_close(mobile_port)
                else:
                    await send_and_close(api_port)
            assert service.store.list()["total"] == 0

    asyncio.run(exercise())
