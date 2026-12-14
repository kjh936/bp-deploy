# ruff: noqa: E501  (Korean messages count as double width)
"""Reading and driving VMs over SSH (design "배포 이후 VM 접속"): bp-status --json and bp-cluster-join.

The login key is deploy_ssh, derived from the site passphrase with the same Scrypt + HKDF as the VM side.
"""

from __future__ import annotations

import json
from typing import Any

from .errors import ManagerError
from .sshconn import SshConn

OVERALL = ("not_started", "running", "done", "failed", "waiting_operator")
# docs/contracts/exit-codes.md. 7 is not an error: J70 waits for the person.
EXIT_HINTS = {
    2: ("입력 검증에 실패했습니다.", "VM의 로그에서 V-xx 오류를 확인하세요."),
    3: ("입력(seed ISO, 비밀 값)을 찾지 못했습니다.", "seed ISO가 VM에 연결되어 있는지 확인하세요."),
    4: ("단계 실행에 실패했습니다.", "로그를 확인하고 [이어서 하기]로 다시 실행하세요."),
    5: ("다른 실행이 진행 중입니다.", "잠시 뒤 다시 시도하세요."),
    6: ("다른 노드를 기다리다 시간이 초과되었거나 사이트 지문이 다릅니다.", "모든 VM이 완료되었는지 확인하고 다시 실행하세요."),
    8: ("되돌리기 어려운 단계는 확인이 필요합니다.", "VM에서 --force 옵션으로 직접 실행하세요."),
}


def deploy_key_pem(master_key: bytes, site_name: str) -> str:
    from bpdeploy import derive

    return derive.derive_ssh_keypair(master_key, site_name)[0]


def parse_status(text: str) -> dict[str, Any] | None:
    """bp-status --json output (state.md section 3). None when it is not that format."""
    try:
        data = json.loads(text)
    except ValueError:
        return None
    if not isinstance(data, dict) or data.get("schema_version") != 1 or data.get("overall") not in OVERALL:
        return None
    if not isinstance(data.get("steps", {}), dict):
        return None
    return data


def read_status(conn: SshConn) -> dict[str, Any] | None:
    r = conn.run(["bp-status", "--json"], timeout=30.0)
    return parse_status(r.out) if r.out.strip() else None


def in_firstboot(status: dict[str, Any]) -> bool:
    """bp-status phase. Anything but "firstboot" (cluster-join, add-node, validate) means first-boot is over."""
    return status.get("phase", "firstboot") == "firstboot"


def stage_of(status: dict[str, Any]) -> str:
    """Screen-10 stage. Only the first-boot phase decides it; the join phase is shown apart (join_of)."""
    if not in_firstboot(status):
        return "done"
    return {"done": "done", "failed": "failed"}.get(status["overall"], "firstboot")


def join_of(status: dict[str, Any]) -> dict[str, Any] | None:
    """Join-phase state (running/failed/waiting_operator/done and the step) from bp-status, or None in first-boot."""
    if in_firstboot(status):
        return None
    report = status.get("report") if isinstance(status.get("report"), dict) else {}
    err = report.get("error") if isinstance(report.get("error"), dict) else {}
    return {
        "phase": status.get("phase"),
        "state": status["overall"],
        "step": report.get("failed_step") or status.get("current_step") or "",
        "exit_code": err.get("exit_code", status.get("exit_code")),
        "message": err.get("message") or "",
        "hint": err.get("hint") or report.get("next_action") or "",
    }


def join_waiting_hc(status: dict[str, Any]) -> bool:
    """J70 is waiting for the person to register H&C."""
    return status.get("phase") == "cluster-join" and status["overall"] == "waiting_operator"


def error_of(status: dict[str, Any]) -> dict[str, Any] | None:
    """VmStatus.error from the report of a failed first-boot."""
    if status["overall"] != "failed" or not in_firstboot(status):
        return None
    report = status.get("report") if isinstance(status.get("report"), dict) else {}
    err = report.get("error") if isinstance(report.get("error"), dict) else {}
    step = report.get("failed_step") or status.get("current_step") or ""
    return {
        "code": "step_failed",
        "step": step,
        "message": err.get("message") or f"{step} 단계가 실패했습니다.",
        "hint": err.get("hint") or report.get("next_action") or "VM 콘솔과 로그를 확인한 뒤 [재시도]를 누르세요.",
        "exit_code": err.get("exit_code", status.get("exit_code")),
    }



def failure(rc: int) -> ManagerError:
    msg, hint = EXIT_HINTS.get(rc, (f"종료 코드 {rc}로 실패했습니다.", "로그를 확인하세요."))
    return ManagerError(502, "cluster_join_failed", msg, hint, {"exit_code": rc})
