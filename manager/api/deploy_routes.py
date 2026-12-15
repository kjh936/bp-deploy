"""Screens 10-12: deploy, status, ledger, retry, cleanup (preview -> confirm -> delete), cluster-join, H&C confirm."""

from __future__ import annotations

from fastapi import APIRouter, Request
from pydantic import BaseModel

from .. import cleanup
from ..deploy import DeployService
from ..errors import ManagerError
from .deps import st
from .validate_routes import compute_review

router = APIRouter(prefix="/api")


@router.post("/deploy", status_code=202)
def deploy(request: Request) -> dict:
    state = st(request)
    review = compute_review(state)
    if not review["can_deploy"]:
        raise ManagerError(
            422, "cannot_deploy", "검증 오류가 있어 배포할 수 없습니다.", "9단계의 오류를 고친 뒤 다시 시도하세요.",
            {"findings": review["findings"]},
        )  # fmt: skip
    return {"job_id": DeployService(state).start().id}


@router.get("/deploy/status")
def deploy_status(request: Request) -> dict:
    return DeployService(st(request)).status()


@router.get("/deploy/ledger")
def deploy_ledger(request: Request) -> dict:
    data = DeployService(st(request)).ledger().read()
    if data is None:
        raise ManagerError(404, "no_ledger", "배포 기록이 없습니다.", "아직 배포하지 않았습니다.")
    return data


class CleanupPreviewIn(BaseModel):
    mode: str
    slot: str | None = None


@router.post("/deploy/cleanup/preview")
def cleanup_preview(body: CleanupPreviewIn, request: Request) -> dict:
    state = st(request)
    return cleanup.preview(state, DeployService(state).ledger(), body.mode, body.slot)


class CleanupIn(BaseModel):
    confirm_id: str


@router.post("/deploy/cleanup", status_code=202)
def cleanup_run(body: CleanupIn, request: Request) -> dict:
    state = st(request)
    return {"job_id": cleanup.start(state, DeployService(state).ledger(), body.confirm_id).id}


@router.post("/deploy/vms/{slot}/retry", status_code=202)
def vm_retry(slot: str, request: Request) -> dict:
    return {"job_id": DeployService(st(request)).retry(slot).id}


class ClusterJoinIn(BaseModel):
    from_step: str | None = None


@router.post("/cluster-join", status_code=202)
def cluster_join(request: Request, body: ClusterJoinIn | None = None) -> dict:
    job = DeployService(st(request)).cluster_join(body.from_step if body else None)
    return {"job_id": job.id}


@router.post("/hc-confirm", status_code=202)
def hc_confirm(request: Request) -> dict:
    return {"job_id": DeployService(st(request)).hc_confirm().id}
