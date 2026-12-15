# ruff: noqa: E501  (Korean messages count as double width)
"""Cleanup after a failed deploy (design "배포 실패 시 정리"). Three ways, all deleting only what deploy-ledger.json lists:

- 이어서 하기            -> DeployService.retry()           (nothing is deleted)
- 실패한 VM만 다시 만들기 -> preview(mode="recreate_vm") + run(), then POST /api/deploy again
- 이번 배포 전체 정리     -> preview(mode="all") + run()
- seed ISO 분리·삭제      -> preview(mode="seed_iso") + run(): after cluster-join the seed ISOs (they may hold the site
                              passphrase, D-43) are ejected from the VMs and deleted. The VMs themselves are not touched.

Rules (CLAUDE.md rule 7, T-23):
- Nothing is deleted without a preview that the person saw and confirmed (confirm_id from preview()).
- Resources are found by `ref` from the ledger, never by name. A VM with the same name that is not in the ledger survives.
- After cluster-join has started, "all" is refused, and so is recreate_vm except for the open resources of a failed
  add-node (ledger added_by add_node, not add_node_done; D-73) (partial deletion of replicated DBs makes things worse).
- An entry without a ref (state "creating", never confirmed) is closed in the ledger without touching the hypervisor.
"""

from __future__ import annotations

import secrets
from typing import Any

from .errors import ManagerError
from .hypervisor.base import Hypervisor
from .jobs import ACTIVE, Job, JobContext
from .ledger import Ledger, is_open_add_node
from .state import AppState

LIVE = ("creating", "created", "delete_failed")
MODES = ("recreate_vm", "all", "seed_iso")
# Delete in this order: rules and VMs first (they use the rest), the uploaded image last.
ORDER = {"drs_rule": 0, "vm": 1, "seed_iso": 2, "disk": 3, "image": 4}
BUSY_KINDS = ("deploy", "vm_retry", "cluster_join", "hc_confirm", "cleanup", "add_node")


def _need_ledger(ledger: Ledger) -> dict[str, Any]:
    data = ledger.read()
    if data is None:
        raise ManagerError(404, "no_ledger", "배포 기록이 없습니다.", "아직 배포하지 않았습니다.")
    return data


def _check_mode(mode: str, data: dict[str, Any], slot: str | None = None) -> None:
    if mode not in MODES:
        raise ManagerError(400, "bad_mode", "정리 방식이 올바르지 않습니다.", "recreate_vm, all, seed_iso 중에서 고르세요.")
    if mode == "seed_iso" and not data.get("cluster_join_started"):
        raise ManagerError(
            409, "join_not_done", "클러스터 구성이 끝나기 전에는 seed ISO를 지울 수 없습니다.",
            "11, 12단계를 마친 뒤(H&C 등록 완료) 다시 시도하세요.",
        )  # fmt: skip
    if mode == "recreate_vm" and data.get("cluster_join_started"):
        # D-73: after the join started only a new VM of a failed add-node may be deleted and made again
        mine = [r for r in data["resources"] if r.get("slot") == slot and r.get("state") in LIVE]
        if not mine or not all(is_open_add_node(r) for r in mine):
            raise ManagerError(
                409, "cluster_join_started", "클러스터 구성이 시작되어 이 VM을 다시 만들 수 없습니다.",
                "증설 도중 실패한 새 서버만 다시 만들 수 있습니다. 기존 서버는 11단계에서 실패 단계부터 [이어서 하기]만 쓰세요.",
            )  # fmt: skip
    if mode == "all" and data.get("cluster_join_started"):
        raise ManagerError(
            409, "cluster_join_started", "클러스터 구성이 시작되어 전체 정리를 할 수 없습니다.",
            "DB 복제가 걸린 상태라 일부만 지우면 더 꼬입니다. 실패 단계부터 [이어서 하기]만 쓰세요.",
        )  # fmt: skip


def preview(state: AppState, ledger: Ledger, mode: str, slot: str | None) -> dict[str, Any]:
    """The list the person must confirm. Nothing is deleted here."""
    data = _need_ledger(ledger)
    _check_mode(mode, data, slot)
    if mode == "recreate_vm" and slot:
        from .joinguard import guard_slot

        guard_slot(state, slot, deleting=True)  # an add-node server that is already in the cluster is never deleted
    live = [r for r in data["resources"] if r.get("state") in LIVE]
    if mode == "seed_iso":
        live = [r for r in live if r["kind"] == "seed_iso"]
    if mode == "recreate_vm":
        if not slot:
            raise ManagerError(400, "need_slot", "다시 만들 VM(슬롯)을 지정하세요.", "")
        live = [r for r in live if r.get("slot") == slot]
    if not live:
        raise ManagerError(404, "no_resources", "지울 자원이 기록에 없습니다.", f"{slot}에 지울 자원이 기록에 없습니다." if mode == "recreate_vm" else "이미 모두 정리되었습니다.")
    confirm_id = "c-" + secrets.token_hex(8)
    state.cleanup_previews[confirm_id] = {"mode": mode, "slot": slot, "ids": [r["id"] for r in live]}
    return {"confirm_id": confirm_id, "resources": live}


def start(state: AppState, ledger: Ledger, confirm_id: str) -> Job:
    """Run the confirmed cleanup as a background job. The confirmation is single use."""
    plan = state.cleanup_previews.get(confirm_id)
    if plan is None:
        raise ManagerError(
            409, "confirm_required", "확인한 정리 목록이 없습니다.",
            "먼저 [정리 대상 보기]로 지울 목록을 확인한 뒤 [삭제]를 누르세요.",
        )  # fmt: skip
    data = _need_ledger(ledger)
    _check_mode(plan["mode"], data, plan.get("slot"))  # cluster-join may have started after the preview
    if plan["mode"] == "recreate_vm" and plan.get("slot"):
        from .joinguard import guard_slot

        guard_slot(state, str(plan["slot"]), deleting=True)  # the server may have joined since the preview
    if any(j.kind in BUSY_KINDS and j.state in ACTIVE for j in state.jobs.list()):
        raise ManagerError(409, "job_running", "배포나 클러스터 작업이 진행 중이라 지울 수 없습니다.", "작업이 끝난 뒤 다시 시도하세요.")
    del state.cleanup_previews[confirm_id]
    ids = list(plan["ids"])
    job = state.jobs.submit("cleanup", lambda ctx: _run(state, ledger, ctx, plan["mode"], ids))
    return job


def _run(state: AppState, ledger: Ledger, ctx: JobContext, mode: str, ids: list[str]) -> dict[str, Any]:
    data = _need_ledger(ledger)
    wanted = set(ids)
    todo = [r for r in data["resources"] if r["id"] in wanted and r.get("state") in LIVE]  # shown AND still live
    todo.sort(key=lambda r: (ORDER.get(r["kind"], 9), -int(r["id"].split("-")[-1])))
    hvs: dict[str, Hypervisor] = {}
    deleted = failed = 0
    try:
        for r in todo:
            label = f"{r['kind']} {r['name']}"
            if not r.get("ref"):
                # Never confirmed by the hypervisor: we cannot find it by ref and we never delete by name.
                ledger.update(r["id"], state="deleted")
                ctx.log(f"{label}: ref가 기록되지 않아 하이퍼바이저는 건드리지 않고 기록만 닫습니다. 같은 이름의 VM이 남아 있으면 직접 확인하세요.")
                deleted += 1
                continue
            try:
                hv_id = str(r.get("hypervisor_id"))
                hv = hvs.get(hv_id) or hvs.setdefault(hv_id, state.hypervisor(hv_id))
                if r["kind"] == "seed_iso":  # a VM may still hold the ISO in its CD-ROM: eject first
                    vm = next((x for x in data["resources"] if x["kind"] == "vm" and x.get("slot") == r.get("slot") and x.get("ref") and x.get("state") == "created"), None)
                    if vm is not None:
                        hv.detach_seed_iso(str(vm["ref"]), str(r["ref"]))
                hv.delete_resource(str(r["kind"]), str(r["ref"]), str(r.get("instance_uuid") or ""), str(r["name"]) if r["kind"] == "vm" else "")
            except ManagerError as e:
                ledger.update(r["id"], state="delete_failed")
                ctx.log(f"{label}: 삭제 실패 - {e.message} {e.hint}".strip())
                failed += 1
                continue
            ledger.update(r["id"], state="deleted")
            ctx.log(f"{label}: 삭제했습니다.")
            deleted += 1
    finally:
        for hv in hvs.values():
            hv.close()
        state.status_cache.clear()
        if mode == "seed_iso":
            pass
        elif mode == "all":
            state.deploy_runtime.clear()
        else:
            for r in todo:
                state.deploy_runtime.pop(str(r.get("slot")), None)
    if failed:
        raise ManagerError(
            502, "cleanup_incomplete", f"{failed}개 자원을 지우지 못했습니다.",
            "로그를 확인하고 하이퍼바이저 상태를 고친 뒤 [정리 대상 보기]부터 다시 하세요. 지우지 못한 항목은 기록에 남아 있습니다.",
        )  # fmt: skip
    return {"deleted": deleted, "failed": failed}
