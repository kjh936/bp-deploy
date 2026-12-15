from __future__ import annotations

from fastapi import APIRouter, Request

from .. import __version__, catalogs
from ..errors import ManagerError
from .deps import st

router = APIRouter(prefix="/api")


@router.get("/app")
def app_info(request: Request) -> dict:
    try:
        import bpdeploy

        bp_version = bpdeploy.__version__
    except ImportError:
        bp_version = None
    state = st(request)
    return {
        "version": __version__,
        "bpdeploy_version": bp_version,
        "log_dir": str(state.log_dir),
        "project_open": state.project is not None,
    }


@router.post("/app/shutdown", status_code=202)
def shutdown(request: Request) -> dict:
    state = st(request)
    if state.jobs.any_active():
        raise ManagerError(
            409, "jobs_running", "실행 중인 작업이 있어 종료할 수 없습니다.", "작업이 끝난 뒤 다시 시도하세요."
        )
    state.shutdown_requested = True
    callback = getattr(request.app.state, "on_shutdown", None)
    if callback:
        callback()
    return {"shutdown": True}


@router.get("/catalog")
def catalog() -> dict:
    return {"topologies": catalogs.topologies(), "presets": catalogs.presets()}
