"""Token, Host and Origin checks (T-22). The server listens on 127.0.0.1 only."""

from __future__ import annotations

import secrets

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from .errors import ManagerError


def new_token() -> str:
    """32 random bytes, URL safe. A new one for every run."""
    return secrets.token_urlsafe(32)


def allowed_hosts(port: int) -> set[str]:
    return {f"127.0.0.1:{port}", f"localhost:{port}"}


def install_security(app: FastAPI, token: str, port: int) -> None:
    hosts = allowed_hosts(port)
    origins = {f"http://{h}" for h in hosts}

    @app.middleware("http")
    async def guard(request: Request, call_next):  # type: ignore[no-untyped-def]
        err: ManagerError | None = None
        host = request.headers.get("host", "")
        origin = request.headers.get("origin")
        if host.lower() not in hosts:
            err = ManagerError(
                403, "bad_host", "허용되지 않은 접속 주소입니다.", "exe가 연 주소(127.0.0.1)로 접속하세요."
            )
        elif origin is not None and origin.lower() not in origins:
            err = ManagerError(
                403, "bad_origin", "허용되지 않은 출처의 요청입니다.", "exe가 연 화면에서만 사용할 수 있습니다."
            )
        elif request.url.path.startswith("/api/"):
            given = request.headers.get("x-bp-token", "")
            if not given or not secrets.compare_digest(given.encode(), token.encode()):
                err = ManagerError(
                    401, "bad_token", "접속 토큰이 없거나 올바르지 않습니다.", "exe가 연 주소로 다시 접속하세요."
                )
        if err is not None:
            return JSONResponse(err.body(), status_code=err.status)
        return await call_next(request)
