"""Screens 4-8: topology, servers, common, passphrase, options."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, Field

from .. import catalogs, validation
from ..errors import ManagerError
from ..project import Common, Options, Server
from .deps import st
from .project_routes import project_view

router = APIRouter(prefix="/api")

MIN_PASSPHRASE = 12  # V-24


class TopologyIn(BaseModel):
    topology: str
    single_slot: str | None = None


@router.put("/project/topology")
def put_topology(body: TopologyIn, request: Request) -> dict:
    state = st(request)
    catalog = catalogs.topologies()["topologies"]
    if body.topology not in catalog:
        raise ManagerError(400, "bad_topology", "알 수 없는 토폴로지입니다.", "목록에서 고르세요.")
    topo = catalog[body.topology]
    slots: dict[str, Any] = topo.get("slots") or {}
    sizes = catalogs.topologies().get("sizes") or {}
    with state.lock:
        project = state.require_project()
        single_slot = None
        if body.topology == "single":
            single_slot = body.single_slot or "aio"
            if single_slot not in slots:
                raise ManagerError(400, "bad_single_slot", "single 슬롯은 aio 또는 aio-full입니다.", "")
            slots = {single_slot: slots[single_slot]}
        old = {s.slot: s for s in project.servers}
        new: list[Server] = []
        if body.topology == "custom":
            new = list(project.servers)  # custom keeps what the person typed; slots are free-form
        else:
            for slot, sd in slots.items():
                if slot in old:
                    new.append(old[slot])
                    continue
                size = sizes.get(sd.get("size", "")) or {}
                new.append(Server(
                    slot=slot, vcpu=size.get("vcpu", 0), memory_gb=size.get("memory_gb", 0),
                    data_disk_gb=(size.get("disk_gb") or {}).get("data", 0),
                ))  # fmt: skip
        project.topology, project.single_slot, project.servers = body.topology, single_slot, new
        state.save_project()
    return project_view(state)


@router.put("/project/servers")
def put_servers(body: list[Server], request: Request) -> dict:
    state = st(request)
    with state.lock:
        project = state.require_project()
        known = {h.id for h in project.hypervisors}
        slots = [s.slot for s in body]
        if len(set(slots)) != len(slots):
            raise ManagerError(400, "duplicate_slot", "슬롯 이름이 중복되었습니다.", "슬롯마다 한 줄만 두세요.")
        for s in body:
            if s.hypervisor_id is not None and s.hypervisor_id not in known:
                raise ManagerError(
                    400, "bad_hypervisor_id", "등록되지 않은 하이퍼바이저를 골랐습니다.", "2단계에서 먼저 등록하세요."
                )
        project.servers = body
        state.save_project()
        findings = validation.manager_findings(project)
    return {"project": project_view(state), "findings": findings}


@router.put("/project/common")
def put_common(body: Common, request: Request) -> dict:
    state = st(request)
    with state.lock:
        state.require_project().common = body
        state.save_project()
    return project_view(state)


class PassphraseIn(BaseModel):
    passphrase: str = Field(repr=False)
    confirm: str = Field(repr=False)


@router.put("/session/passphrase")
def put_passphrase(body: PassphraseIn, request: Request) -> dict:
    state = st(request)
    state.require_project()
    findings = []
    if len(body.passphrase) < MIN_PASSPHRASE:
        findings.append(
            validation.finding(
                "V-24",
                "ERROR",
                "passphrase",
                f"암호문구는 {MIN_PASSPHRASE}자 이상이어야 합니다.",
                "더 길게 입력하세요.",
            )
        )
    elif body.passphrase != body.confirm:
        findings.append(
            validation.finding(
                "V-24", "ERROR", "passphrase", "암호문구와 확인 값이 일치하지 않습니다.", "같은 값을 두 번 입력하세요."
            )
        )
    if findings:
        raise ManagerError(422, "V-24", findings[0]["message"], findings[0]["hint"], {"findings": findings})
    state.passphrase = body.passphrase
    return {"passphrase_set": True, "site_fingerprint": None}  # fingerprint: wired when bpdeploy.derive is ready


@router.delete("/session/passphrase", status_code=204)
def delete_passphrase(request: Request) -> Response:
    st(request).passphrase = None
    return Response(status_code=204)


@router.put("/project/options")
def put_options(body: Options, request: Request) -> dict:
    state = st(request)
    if body.vmware_input not in (None, "ovf_properties", "seed_iso", "guestinfo"):
        raise ManagerError(
            400,
            "bad_vmware_input",
            "VMware 입력 방식이 올바르지 않습니다.",
            "ovf_properties, seed_iso, guestinfo 중에서 고르세요.",
        )
    with state.lock:
        project = state.require_project()
        used = {s.hypervisor_id for s in project.servers}
        standalone = [h for h in project.hypervisors if h.kind == "esxi" and (not used or h.id in used)]
        if body.vmware_input == "ovf_properties" and standalone:
            raise ManagerError(
                422, "esxi_ovf_properties", "ESXi 단독에서는 OVF 속성을 VM에 전달할 수 없습니다.",
                "seed ISO 또는 guestinfo를 고르세요.",
            )  # fmt: skip
        project.options = body
        state.save_project()
    return project_view(state)
