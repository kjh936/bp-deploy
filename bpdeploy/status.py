"""bpdeploy.status: `bp-status` (state.md section 3). Read-only; the deployment manager runs it over SSH.

collect(paths)  -> dict in the exact `bp-status --json` shape
render(doc)     -> human readable table (Korean)
"""

from __future__ import annotations

from typing import Any

import yaml

from .errors import EXIT_OK, EXIT_OPERATOR, EXIT_STEP_FAILED
from .runner import SCHEMA_VERSION, Paths, read_node_name, read_report, read_states

TERMINAL_STEP = {"firstboot": "F90", "cluster-join": "J90", "add-node": None}


def _site_fingerprint(paths: Paths, report: dict[str, Any] | None) -> str | None:
    if report and isinstance(report.get("site_fingerprint"), str):
        return report["site_fingerprint"]
    try:
        with open(paths.etc / "group_vars" / "all.yml", encoding="utf-8") as fh:
            doc = yaml.safe_load(fh)
        value = doc.get("bp_site_fingerprint") if isinstance(doc, dict) else None
        return value if isinstance(value, str) else None
    except (OSError, yaml.YAMLError):
        return None


def _step_sort_key(step: str) -> tuple[int, str]:
    return (0 if step.startswith("F") else 1, step)


def collect(paths: Paths) -> dict[str, Any]:
    states = read_states(paths.state_dir)
    report = read_report(paths)

    phase: str | None = None
    if states:
        latest = max(states, key=lambda s: s["_mtime"])
        phase = latest.get("playbook") if isinstance(latest.get("playbook"), str) else None
    if phase is None and report and isinstance(report.get("phase"), str):
        phase = report["phase"]
    mine = [s for s in states if s.get("playbook") == phase] if phase else []
    by_step = {s["step"]: s for s in mine}

    current = next(
        (s for s in sorted(mine, key=lambda s: _step_sort_key(s["step"])) if s.get("status") == "running"), None
    )
    failed = [s for s in mine if s.get("status") == "failed"]
    waiting = [s for s in mine if s.get("status") == "waiting_operator"]
    report_here = report if report and report.get("phase") == phase else None
    terminal = TERMINAL_STEP.get(phase or "")

    exit_code: int | None = None
    if not mine:
        overall = "not_started"
    elif current is not None:
        overall, exit_code = "running", None
    elif failed:
        overall = "failed"
        err = failed[-1].get("error") if isinstance(failed[-1].get("error"), dict) else {}
        exit_code = err.get("exit_code") if isinstance(err.get("exit_code"), int) else EXIT_STEP_FAILED
    elif waiting:
        overall, exit_code = "waiting_operator", EXIT_OPERATOR
    elif (terminal and by_step.get(terminal, {}).get("status") == "done") or (
        report_here and report_here.get("result") == "success"
    ):
        overall, exit_code = "done", EXIT_OK
    else:
        overall = "running"  # between steps, or the run was interrupted (reboot): the manager keeps waiting
    if exit_code is None and overall in ("done", "failed", "waiting_operator") and report_here:
        code = report_here.get("exit_code")
        exit_code = code if isinstance(code, int) else exit_code

    return {
        "schema_version": SCHEMA_VERSION,
        "node_name": (report or {}).get("node_name") or read_node_name(paths),
        "site_fingerprint": _site_fingerprint(paths, report),
        "phase": phase,
        "overall": overall,
        "current_step": current["step"] if current else None,
        "steps": {s["step"]: s.get("status") for s in sorted(mine, key=lambda s: _step_sort_key(s["step"]))},
        "exit_code": exit_code,
        "report": report,
        "_detail": sorted(mine, key=lambda s: _step_sort_key(s["step"])),
    }


def public(doc: dict[str, Any]) -> dict[str, Any]:
    """The JSON shape from state.md section 3 (drops the private `_detail` key)."""
    return {k: v for k, v in doc.items() if not k.startswith("_")}


_OVERALL_KO = {
    "not_started": "시작 전",
    "running": "진행 중",
    "done": "완료",
    "failed": "실패",
    "waiting_operator": "운영자 확인 대기",
}
_STATUS_KO = {
    "pending": "대기",
    "running": "진행 중",
    "done": "완료",
    "failed": "실패",
    "skipped": "건너뜀",
    "waiting_operator": "운영자 확인 대기",
}


def render(doc: dict[str, Any]) -> str:
    lines = [
        f"노드: {doc.get('node_name') or '-'}   사이트 지문: {doc.get('site_fingerprint') or '-'}",
        f"단계 묶음: {doc.get('phase') or '-'}   전체 상태: {_OVERALL_KO.get(doc['overall'], doc['overall'])}"
        + (f"   종료 코드: {doc['exit_code']}" if doc.get("exit_code") is not None else ""),
    ]
    detail = doc.get("_detail") or []
    if detail:
        lines.append("")
        lines.append(f"{'단계':<6}{'이름':<14}{'상태':<18}{'시간(초)':>9}{'변경':>6}{'시도':>6}")
        for s in detail:
            dur = s.get("duration_s")
            status_text = _STATUS_KO.get(str(s.get("status")), str(s.get("status")))
            lines.append(
                f"{s['step']:<6}{str(s.get('name') or ''):<14}{status_text:<18}"
                f"{('-' if dur is None else format(dur, '.1f')):>9}{s.get('changed', 0):>6}{s.get('attempts', 0):>6}"
            )
    for s in detail:
        err = s.get("error")
        if s.get("status") == "failed" and isinstance(err, dict):
            lines += [
                "",
                f"[{s['step']} {s.get('name') or ''}] 실패 (종료 코드 {err.get('exit_code', EXIT_STEP_FAILED)})",
            ]
            lines.append(f"무엇이: {err.get('message', '-')}")
            lines.append(f"다음 할 일: {err.get('hint', '-')}")
    report = doc.get("report")
    if isinstance(report, dict):
        if report.get("next_action"):
            lines += ["", f"다음 할 일: {report['next_action']}"]
        if report.get("log"):
            lines.append(f"로그: {report['log']}")
    return "\n".join(lines)
