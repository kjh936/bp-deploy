# ruff: noqa: E501  (Korean messages count as double width)
"""Is this add-node server already in the cluster? (D-79, state.md section 7)

The durable facts: the `cluster-joined` marker on the new VM (written by add-node as its last step) and the `done` list in
the controller's add-node-pending.json. Before resume, retry and deleting an open add-node slot the manager asks both;
a server that is in refuses with 409 already_joined and the ledger is corrected (add_node_done) so the normal rules apply.
"""

from __future__ import annotations

import json
from typing import Any

from .errors import ManagerError
from .ledger import is_open_add_node
from .state import AppState

MARKER_PATH = "/var/lib/bp-deploy/markers/cluster-joined"
PENDING_PATH = "/etc/bp-deploy/add-node-pending.json"


def _cat(state: AppState, ip: str, key: str, path: str) -> tuple[bool, str | None]:
    """(reachable, text or None when the file is missing)."""
    try:
        conn = state.vm_connect(ip, key)
    except ManagerError:
        return False, None
    try:
        r = conn.run(["cat", path], timeout=30.0)
    except ManagerError:
        return False, None
    finally:
        conn.close()
    return True, (r.out if r.rc == 0 else None)


def pending_lists(text: str | None) -> tuple[list[str], list[str]]:
    """(pending, done) from add-node-pending.json. The old format {"targets": [...]} counts as pending."""
    try:
        data = json.loads(text or "")
    except ValueError:
        return [], []
    if not isinstance(data, dict):
        return [], []
    pend = data["pending"] if "pending" in data else data.get("targets")
    return [str(x) for x in pend or []], [str(x) for x in data.get("done") or []]


def joined_state(state: AppState, controller_ip: str, key: str, hostname: str, ip: str) -> str:
    """"joined", "not_joined" or "unknown" (the VM does not answer and the controller's done list lacks it)."""
    vm_ok, marker = _cat(state, ip, key, MARKER_PATH)
    if marker is not None:
        return "joined"
    _ctl_ok, text = _cat(state, controller_ip, key, PENDING_PATH)
    if hostname in pending_lists(text)[1]:
        return "joined"
    return "not_joined" if vm_ok else "unknown"


def guard_slot(state: AppState, slot: str, *, deleting: bool) -> None:
    """Refuse (409) to touch an open add-node slot whose server is already in the cluster. With deleting=True an
    unanswered VM also refuses (fail closed), unless there is no VM resource to protect."""
    from .deploy import DeployService

    deploy = DeployService(state)
    ledger = deploy.ledger()
    mine = [r for r in ledger.live_resources() if r.get("slot") == slot]
    if not mine or not all(is_open_add_node(r) for r in mine):
        return
    if any(r.get("add_node_abandoned") for r in mine):  # abandoned on the controller: it checked the marker itself
        return
    vms = [r for r in mine if r.get("kind") == "vm" and r.get("state") == "created" and r.get("ref")]
    if not vms:
        return  # the VM does not exist: nothing to protect
    # the ledger values, written when the VM was made, are the identity; project.servers can be edited afterwards
    hostname, ip = str(vms[0].get("hostname") or ""), str(vms[0].get("ip") or "")
    if not hostname or not ip:
        raise ManagerError(
            409, "join_state_unknown", f"{slot}의 호스트 이름이나 IP가 배포 기록에 없어 클러스터에 들어갔는지 확인할 수 없습니다.",
            "확인 없이는 이 서버를 건드리지 않습니다. 컨트롤러에서 이 서버의 가입 여부를 직접 확인하세요.",
        )  # fmt: skip
    key = deploy._need_key()  # noqa: SLF001
    got = joined_state(state, deploy.controller().ip, key, hostname, ip)
    if got == "joined":
        ledger.mark_add_node_done({slot})
        raise ManagerError(
            409, "already_joined", f"{hostname}은(는) 이미 클러스터에 들어간 서버입니다.",
            "이 서버는 지우거나 다시 만들 수 없습니다. 기록을 완료로 고쳤습니다.",
        )  # fmt: skip
    if got == "unknown" and deleting:
        raise ManagerError(
            409, "join_state_unknown", f"{hostname}에 접속할 수 없어 클러스터에 들어갔는지 확인할 수 없습니다.",
            "VM을 켜고 접속되는지 확인한 뒤 다시 시도하세요. 확인 없이는 지우지 않습니다.",
        )  # fmt: skip



def open_add_node_slots(state: AppState) -> set[str]:
    """Slots with unfinished, not abandoned add-node resources, once cluster-join has started (empty before that)."""
    from .deploy import DeployService

    ledger = DeployService(state).ledger()
    data = ledger.read()
    if data is None or not data.get("cluster_join_started"):
        return set()
    return {
        str(r["slot"]) for r in ledger.live_resources()
        if r.get("slot") and is_open_add_node(r) and not r.get("add_node_abandoned")
    }


def refuse_add_node_edit(state: AppState, new_servers: list[Any]) -> None:
    """put_topology / put_servers must not drop or change an open add-node slot (409). The caller holds state.lock."""
    held = open_add_node_slots(state)
    if not held:
        return
    old = {s.slot: s.model_dump() for s in state.require_project().servers if s.slot in held}
    new = {s.slot: s.model_dump() for s in new_servers if s.slot in held}
    changed = sorted(sl for sl, v in old.items() if new.get(sl) != v)
    if changed:
        raise ManagerError(
            409, "add_node_slot_locked", f"증설 중인 서버({', '.join(changed)})는 지우거나 바꿀 수 없습니다.",
            "증설을 끝내거나 [증설 포기]를 한 뒤에 고치세요.",
        )  # fmt: skip
