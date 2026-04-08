from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path

import uvicorn
from fastapi import FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from debug_panel import get_debug_hub


log = logging.getLogger("DeepgramARI-RT")
BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
TEMPLATE_DIR = BASE_DIR / "templates"
templates = Jinja2Templates(directory=str(TEMPLATE_DIR))


async def _cleanup_loop():
    hub = get_debug_hub()
    while True:
        await asyncio.sleep(2.0)
        hub.cleanup_expired_calls()


def create_debug_app() -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        hub = get_debug_hub()
        hub.bind_loop(asyncio.get_running_loop())
        cleanup_task = asyncio.create_task(_cleanup_loop(), name="debug_hub_cleanup")
        app.state.cleanup_task = cleanup_task
        try:
            yield
        finally:
            cleanup_task.cancel()
            try:
                await cleanup_task
            except asyncio.CancelledError:
                pass

    app = FastAPI(
        title="Lucia Debug Panel",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    app.mount("/debug/static", StaticFiles(directory=str(STATIC_DIR)), name="debug-static")

    @app.get("/debug", response_class=HTMLResponse)
    async def debug_index(request: Request):
        return templates.TemplateResponse(
            name="index.html",
            request=request,
            context={
                "request": request,
                "api_base": "/debug/api",
                "ws_path": "/debug/ws",
            },
        )

    @app.get("/debug/api/calls")
    async def debug_calls():
        return {"calls": get_debug_hub().list_calls()}

    @app.get("/debug/api/calls/{call_id}")
    async def debug_call(call_id: str):
        payload = get_debug_hub().get_call(call_id)
        if payload is None:
            raise HTTPException(status_code=404, detail=f"Call not found: {call_id}")
        return payload

    @app.websocket("/debug/ws")
    async def debug_ws(websocket: WebSocket, call_id: str | None = Query(default=None)):
        await websocket.accept()
        hub = get_debug_hub()
        queue = hub.connect(call_id=call_id)
        try:
            bootstrap = {"type": "bootstrap", "calls": hub.list_calls()}
            if call_id:
                detail = hub.get_call(call_id)
                bootstrap["call"] = detail["call"] if detail else None
                bootstrap["events"] = detail["events"] if detail else []
            await websocket.send_json(bootstrap)
            while True:
                message = await queue.get()
                await websocket.send_json(message)
        except WebSocketDisconnect:
            pass
        finally:
            hub.disconnect(queue)

    return app


class EmbeddedUvicornServer(uvicorn.Server):
    def install_signal_handlers(self):
        return


@dataclass
class DebugServerHandle:
    server: EmbeddedUvicornServer
    task: asyncio.Task

    async def stop(self):
        if self.task.done():
            return
        self.server.should_exit = True
        try:
            await self.task
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Error parando el servidor del panel de debug")


async def start_debug_server(host: str, port: int) -> DebugServerHandle:
    app = create_debug_app()
    config = uvicorn.Config(
        app=app,
        host=host,
        port=port,
        loop="asyncio",
        access_log=False,
        log_level="info",
    )
    server = EmbeddedUvicornServer(config)
    task = asyncio.create_task(server.serve(), name="debug_ui_server")

    for _ in range(100):
        if task.done() or server.started:
            break
        await asyncio.sleep(0.05)

    if task.done():
        task.result()

    log.info("🧪 Panel debug disponible en http://%s:%s/debug", host, port)
    return DebugServerHandle(server=server, task=task)
