from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, Field

from ..errors import ManagerError
from ..hypervisor.base import KINDS
from ..project import HypervisorEntry
from ..state import AppState
from .deps import st

router = APIRouter(prefix="/api/hypervisors")


def view(state: AppState, entry: HypervisorEntry) -> dict[str, Any]:
    data = entry.model_dump(mode="json")
    data["trusted"] = entry.trusted_fingerprint is not None
    data["password_set"] = entry.id in state.hv_passwords
    return data


def find(state: AppState, hv_id: str) -> HypervisorEntry:
    project = state.require_project()
    for h in project.hypervisors:
        if h.id == hv_id:
            return h
    raise ManagerError(404, "hypervisor_not_found", "하이퍼바이저를 찾을 수 없습니다.", "목록을 새로 고치세요.")


class HypervisorIn(BaseModel):
    kind: str
    address: str
    port: int | None = None
    username: str
    password: str | None = Field(default=None, repr=False)


def _check(body: HypervisorIn) -> None:
    if body.kind not in KINDS:
        raise ManagerError(
            400, "bad_kind", "하이퍼바이저 종류가 올바르지 않습니다.", "kvm, esxi, vcenter 중에서 고르세요."
        )
    if not body.address.strip() or not body.username.strip():
        raise ManagerError(400, "bad_hypervisor", "주소와 계정을 입력하세요.", "")
    if body.port is not None and not 1 <= body.port <= 65535:
        raise ManagerError(400, "bad_port", "포트 번호가 올바르지 않습니다.", "1~65535 사이로 입력하세요.")


@router.get("")
def list_hypervisors(request: Request) -> list[dict]:
    state = st(request)
    return [view(state, h) for h in state.require_project().hypervisors]


@router.post("", status_code=201)
def add(body: HypervisorIn, request: Request) -> dict:
    state = st(request)
    _check(body)
    with state.lock:
        project = state.require_project()
        n = 1
        while any(h.id == f"{body.kind}-{n:02d}" for h in project.hypervisors):
            n += 1
        entry = HypervisorEntry(
            id=f"{body.kind}-{n:02d}", kind=body.kind, address=body.address.strip(),
            port=body.port or (22 if body.kind == "kvm" else 443), username=body.username.strip(),
        )  # fmt: skip
        project.hypervisors.append(entry)
        if body.password:
            state.hv_passwords[entry.id] = body.password
        state.save_project()
        return view(state, entry)


@router.put("/{hv_id}")
def update(hv_id: str, body: HypervisorIn, request: Request) -> dict:
    state = st(request)
    _check(body)
    with state.lock:
        entry = find(state, hv_id)
        if body.kind != entry.kind:
            raise ManagerError(400, "kind_locked", "하이퍼바이저 종류는 바꿀 수 없습니다.", "삭제 후 다시 등록하세요.")
        port = body.port or entry.port
        if (body.address.strip(), port) != (entry.address, entry.port):
            entry.trusted_fingerprint = None  # a new endpoint needs a new fingerprint check
            state.seen_fingerprints.pop(hv_id, None)
        entry.address, entry.port, entry.username = body.address.strip(), port, body.username.strip()
        if body.password:  # no password in the request keeps the one in memory
            state.hv_passwords[hv_id] = body.password
        state.save_project()
        return view(state, entry)


@router.delete("/{hv_id}", status_code=204)
def delete(hv_id: str, request: Request) -> Response:
    state = st(request)
    with state.lock:
        project = state.require_project()
        entry = find(state, hv_id)
        if any(s.hypervisor_id == hv_id for s in project.servers):
            raise ManagerError(
                409,
                "hypervisor_in_use",
                "서버 설정에서 사용 중인 하이퍼바이저입니다.",
                "5단계에서 배치를 바꾼 뒤 삭제하세요.",
            )
        project.hypervisors.remove(entry)
        state.hv_passwords.pop(hv_id, None)
        state.seen_fingerprints.pop(hv_id, None)
        state.save_project()
    return Response(status_code=204)


@router.post("/{hv_id}/test")
def test(hv_id: str, request: Request) -> dict:
    state = st(request)
    entry = find(state, hv_id)
    hv = state.hypervisor(hv_id)
    try:
        fingerprint, kind = hv.probe_fingerprint()  # no login before the person trusts it (D-33)
        state.seen_fingerprints[hv_id] = fingerprint
        trusted = entry.trusted_fingerprint == fingerprint
        out: dict[str, Any] = {
            "ok": True, "fingerprint": fingerprint, "fingerprint_kind": kind, "trusted": trusted, "info": None,
        }  # fmt: skip
        if trusted:
            info = hv.info()
            out["info"] = {
                "version": info.version, "free_disk_gb": info.free_disk_gb, "free_memory_gb": info.free_memory_gb,
                "standalone_esxi": info.standalone_esxi, "cpu_avx": info.cpu_avx,
            }  # fmt: skip
        return out
    finally:
        hv.close()


class TrustIn(BaseModel):
    fingerprint: str


@router.post("/{hv_id}/trust")
def trust(hv_id: str, body: TrustIn, request: Request) -> dict:
    state = st(request)
    with state.lock:
        entry = find(state, hv_id)
        if state.seen_fingerprints.get(hv_id) != body.fingerprint:
            raise ManagerError(
                409, "fingerprint_not_seen", "연결 테스트에서 확인한 지문과 다릅니다.",
                "[연결 테스트]를 다시 실행하고 화면에 표시된 지문을 확인하세요.",
            )  # fmt: skip
        entry.trusted_fingerprint = body.fingerprint
        state.save_project()
        return view(state, entry)


@router.get("/{hv_id}/inventory")
def inventory(hv_id: str, request: Request) -> dict:
    state = st(request)
    entry = find(state, hv_id)
    if entry.trusted_fingerprint is None:
        raise ManagerError(
            409, "not_trusted", "지문을 확인하지 않은 하이퍼바이저입니다.", "[연결 테스트] 후 지문을 확인하세요."
        )
    hv = state.hypervisor(hv_id)
    try:
        return hv.inventory()
    finally:
        hv.close()
