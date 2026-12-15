"""FastAPI app factory. Served on 127.0.0.1 only; every /api call needs the run token."""

from __future__ import annotations

import logging
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import __version__
from .api import register
from .errors import ManagerError
from .hypervisor.base import HypervisorFactory
from .security import install_security
from .state import AppState, SshConnect, VmConnect

WEB_DIR = Path(__file__).resolve().parent / "web"
log = logging.getLogger("bp-deploy-manager")


class NoCacheStatic(StaticFiles):
    async def get_response(self, path, scope):  # type: ignore[no-untyped-def]
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-store"
        return response


def create_app(
    token: str,
    port: int,
    log_dir: Path,
    factory: HypervisorFactory | None = None,
    vm_connect: VmConnect | None = None,
    ssh_connect: SshConnect | None = None,
) -> FastAPI:
    app = FastAPI(
        title="bp-deploy-manager", version=__version__,
        docs_url=None, redoc_url=None, openapi_url=None,  # no self-describing endpoints
    )  # fmt: skip
    app.state.bp = AppState(
        token=token, port=port, log_dir=log_dir, factory=factory, vm_connect=vm_connect, ssh_connect=ssh_connect
    )

    @app.exception_handler(ManagerError)
    async def manager_error(_: Request, exc: ManagerError) -> JSONResponse:
        return JSONResponse(exc.body(), status_code=exc.status)

    @app.exception_handler(RequestValidationError)
    async def bad_request(_: Request, exc: RequestValidationError) -> JSONResponse:
        # Field names only. Never echo the submitted values (they may be passwords).
        fields = ", ".join(".".join(str(p) for p in e["loc"][1:]) or str(e["loc"][0]) for e in exc.errors())
        err = ManagerError(400, "bad_request", "요청 형식이 올바르지 않습니다.", f"확인할 항목: {fields}")
        return JSONResponse(err.body(), status_code=400)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = {404: "not_found", 405: "method_not_allowed"}.get(exc.status_code, "http_error")
        msg = "요청한 항목을 찾을 수 없습니다." if exc.status_code == 404 else "요청을 처리할 수 없습니다."
        return JSONResponse(ManagerError(exc.status_code, code, msg).body(), status_code=exc.status_code)

    @app.exception_handler(Exception)
    async def internal(_: Request, exc: Exception) -> JSONResponse:
        log.error("unhandled %s", type(exc).__name__)  # type only: messages may hold user input
        err = ManagerError(500, "internal_error", "내부 오류가 발생했습니다.", "로그를 확인하세요.")
        return JSONResponse(err.body(), status_code=500)

    register(app)

    @app.get("/", include_in_schema=False)
    def index() -> FileResponse:
        return FileResponse(WEB_DIR / "index.html", headers={"Cache-Control": "no-store"})

    app.mount("/static", NoCacheStatic(directory=WEB_DIR), name="static")
    install_security(app, token, port)  # added last so it wraps everything
    return app
