"""Screens 10-12. Stage 1 keeps the contract paths and returns 501 for everything that acts."""

from __future__ import annotations

import json

from fastapi import APIRouter, Request

from ..errors import ManagerError, not_implemented
from .deps import st
from .validate_routes import compute_review

router = APIRouter(prefix="/api")


def _read_ledger(request: Request) -> dict | None:
    state = st(request)
    state.require_project()
    assert state.project_path is not None
    path = state.project_path.parent / "deploy-ledger.json"
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise ManagerError(
            500,
            "bad_ledger",
            "배포 기록 파일을 읽을 수 없습니다.",
            "deploy-ledger.json을 확인하세요. 파일을 직접 지우지 마세요.",
        ) from None


@router.post("/deploy", status_code=202)
def deploy(request: Request) -> dict:
    review = compute_review(st(request))
    if not review["can_deploy"]:
        raise ManagerError(
            422, "cannot_deploy", "검증 오류가 있어 배포할 수 없습니다.", "9단계의 오류를 고친 뒤 다시 시도하세요.",
            {"findings": review["findings"]},
        )  # fmt: skip
    raise not_implemented("배포")


@router.get("/deploy/status")
def deploy_status(request: Request) -> dict:
    ledger = _read_ledger(request)
    if ledger is None:
        return {"deploy_id": None, "cluster_join_started": False, "vms": []}
    vms = [
        {"slot": r.get("slot"), "hostname": r.get("name"), "stage": "pending", "firstboot": None, "error": None}
        for r in ledger.get("resources", [])
        if r.get("kind") == "vm"
    ]
    return {
        "deploy_id": ledger.get("deploy_id"),
        "cluster_join_started": bool(ledger.get("cluster_join_started")),
        "vms": vms,
    }


@router.get("/deploy/ledger")
def deploy_ledger(request: Request) -> dict:
    ledger = _read_ledger(request)
    if ledger is None:
        raise ManagerError(404, "no_ledger", "배포 기록이 없습니다.", "아직 배포하지 않았습니다.")
    return ledger
