"""Screen 9: review."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request

from .. import catalogs, validation
from ..errors import ManagerError
from ..state import AppState
from .deps import st

router = APIRouter(prefix="/api")


def _resources(state: AppState) -> tuple[list[dict[str, Any]], list[validation.Finding], bool]:
    """Per hypervisor need vs free, ENV-AVX warnings, and whether every hypervisor is trusted."""
    project = state.require_project()
    os_gb = ((catalogs.topologies().get("sizes") or {}).get("app") or {}).get("disk_gb", {}).get("os", 50)
    resources: list[dict[str, Any]] = []
    findings: list[validation.Finding] = []
    all_trusted = True
    used = sorted({s.hypervisor_id for s in project.servers if s.hypervisor_id})
    for hv_id in used:
        entry = next((h for h in project.hypervisors if h.id == hv_id), None)
        if entry is None:
            all_trusted = False
            continue
        mine = [s for s in project.servers if s.hypervisor_id == hv_id]
        need = {
            "vcpu": sum(s.vcpu for s in mine),
            "memory_gb": sum(s.memory_gb for s in mine),
            "disk_gb": sum(s.data_disk_gb + (os_gb if s.full_copy else 0) for s in mine),
        }
        row: dict[str, Any] = {"hypervisor_id": hv_id, "enough": False, "cpu_avx": None, "need": need, "free": {}}
        try:
            hv = state.hypervisor(hv_id)
            try:
                fingerprint, _kind = hv.probe_fingerprint()
                state.seen_fingerprints[hv_id] = fingerprint
                if entry.trusted_fingerprint != fingerprint:
                    all_trusted = False  # no login before trust (D-33): resources unknown
                    resources.append(row)
                    continue
                info = hv.info()
            finally:
                hv.close()
            row["free"] = {"memory_gb": info.free_memory_gb, "disk_gb": info.free_disk_gb}
            row["enough"] = info.free_memory_gb >= need["memory_gb"] and info.free_disk_gb >= need["disk_gb"]
            row["cpu_avx"] = info.cpu_avx
            if info.cpu_avx is False:
                findings.append(validation.finding(
                    "ENV-AVX", "WARN", f"hypervisors.{hv_id}",
                    f"{entry.address}의 CPU에 avx 플래그가 없습니다.",
                    "MongoDB 5.0 이상은 AVX가 필요합니다. 다른 호스트를 쓰세요.",
                ))  # fmt: skip
        except ManagerError:
            all_trusted = False
        resources.append(row)
    if not used:
        all_trusted = False
    return resources, findings, all_trusted


def compute_review(state: AppState) -> dict[str, Any]:
    project = state.require_project()
    answer = validation.build_answer(project)
    result = validation.run_validator(answer, site_fingerprint=validation.compute_fingerprint(state, answer))
    resources, env_findings, all_trusted = _resources(state)
    result = validation.merge(result, validation.manager_findings(project) + env_findings)
    result["resources"] = resources
    result["vms"] = [
        {
            "slot": s.slot, "hostname": s.hostname, "ip": s.ip, "vcpu": s.vcpu, "memory_gb": s.memory_gb,
            "disks_gb": [d for d in (s.data_disk_gb,) if d],
        }
        for s in project.servers
    ]  # fmt: skip
    result["can_deploy"] = bool(result["ok"] and state.passphrase is not None and all_trusted and project.servers)
    return result


@router.post("/validate")
def validate(request: Request) -> dict:
    return compute_review(st(request))
