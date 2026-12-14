"""bpdeploy.runner: shared machinery of bin/bp-firstboot and bin/bp-cluster-join.

    Paths            install root, /etc, /var/lib, log and lock locations (overridable by BP_* env for tests)
    Lock             non-blocking /run/bp-deploy.lock (exit code 5 when taken)
    playbook_command / playbook_env   how ansible-playbook is called (no secret on the command line)
    translate_exit   ansible-playbook exit code + bp_state callback files -> exit code 0, 2..8
    write_step_state / write_report   state/<step>.json and report.json written from Python (F00, F05)

Contracts: docs/contracts/state.md, exit-codes.md. Python 3.9 compatible, standard library + PyYAML only.
"""

from __future__ import annotations

import fcntl
import json
import os
import subprocess
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from .errors import EXIT_OK, EXIT_OPERATOR, EXIT_STEP_FAILED, VALID_ERROR_CODES
from .fsutil import atomic_write

TOOL_VERSION = "0.1.0"
SCHEMA_VERSION = 1

FIRSTBOOT_STEPS = ["F00", "F05", "F10", "F15", "F20", "F25", "F30", "F35", "F40", "F45", "F50", "F55", "F60", "F65"]
FIRSTBOOT_STEPS += ["F70", "F75", "F80", "F90"]
PYTHON_STEPS = ("F00", "F05")
PYTHON_STEP_NAMES = {"F00": "inputs", "F05": "validate"}
JOIN_STEPS = ["J00", "J10", "J15", "J20", "J30", "J40", "J50", "J60", "J70", "J80", "J90"]
JOIN_BEFORE_CONFIRM = JOIN_STEPS[: JOIN_STEPS.index("J70") + 1]  # J00..J70 (J70 stops and waits for the operator)
JOIN_CONFIRM = ["J80", "J90"]
JOIN_LOCAL = ["J20", "J40", "J50", "J60", "J70"]  # single mode (design: bp-cluster-join-local.service)


@dataclass
class Paths:
    """All locations in one place. BP_ROOT, BP_ETC_DIR, BP_VAR_DIR, BP_LOG_DIR, BP_LOCK_FILE override the defaults."""

    root: Path = field(
        default_factory=lambda: Path(os.environ.get("BP_ROOT") or Path(__file__).resolve().parent.parent)
    )
    etc: Path = field(default_factory=lambda: Path(os.environ.get("BP_ETC_DIR", "/etc/bp-deploy")))
    var: Path = field(default_factory=lambda: Path(os.environ.get("BP_VAR_DIR", "/var/lib/bp-deploy")))
    log_dir: Path = field(default_factory=lambda: Path(os.environ.get("BP_LOG_DIR", "/var/log/bp-deploy")))
    lock: Path = field(default_factory=lambda: Path(os.environ.get("BP_LOCK_FILE", "/run/bp-deploy.lock")))

    @property
    def ansible_dir(self) -> Path:
        return self.root / "ansible"

    @property
    def state_dir(self) -> Path:
        return self.var / "state"

    @property
    def report(self) -> Path:
        return self.var / "report.json"

    @property
    def inventory(self) -> Path:
        return self.etc / "inventory.yml"

    def log_file(self, phase: str) -> Path:
        return self.log_dir / ("firstboot.log" if phase == "firstboot" else "join.log")


class Lock:
    """Non-blocking exclusive lock (same file as the image tools, so nothing runs at the same time)."""

    def __init__(self, path: Path | str) -> None:
        self.path = str(path)
        self._fh: Any = None

    def acquire(self) -> bool:
        try:
            os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
            self._fh = open(self.path, "w")  # noqa: SIM115
            fcntl.flock(self._fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            if self._fh is not None:
                self._fh.close()
                self._fh = None
            return False
        return True

    def release(self) -> None:
        if self._fh is not None:
            self._fh.close()
            self._fh = None

    def is_held_elsewhere(self) -> bool:
        """True when another process holds the lock (used by bp-status; takes and drops the lock briefly)."""
        probe = Lock(self.path)
        if probe.acquire():
            probe.release()
            return False
        return True


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


# ---------------------------------------------------------------- ansible-playbook call


def playbook_command(
    paths: Paths,
    playbook: str,
    *,
    tags: list[str] | None = None,
    force: list[str] | None = None,
    check: bool = False,
    debug: bool = False,
    local: bool = False,
    limit: str | None = None,
    extra_vars: dict[str, Any] | None = None,
    executable: str | None = None,
) -> list[str]:
    """Command line for ansible-playbook. Only non-secret values are passed (secrets come from vars_files)."""
    cmd = [executable or os.environ.get("BP_ANSIBLE_PLAYBOOK", "ansible-playbook")]
    cmd += ["-i", str(paths.inventory)]
    if local:
        cmd += ["-c", "local"]
    cmd.append(str(paths.ansible_dir / "playbooks" / playbook))
    if tags:
        cmd += ["--tags", ",".join(tags)]
    if limit:
        cmd += ["--limit", limit]
    if check:
        cmd += ["--check", "--diff"]
    if debug:
        cmd.append("-vv")
    variables = {"bp_force": list(force or [])}
    variables.update(extra_vars or {})
    cmd += ["-e", json.dumps(variables, ensure_ascii=False, sort_keys=True)]
    return cmd


def playbook_env(paths: Paths, phase: str, *, started: str, check: bool) -> dict[str, str]:
    """Environment for ansible-playbook and the bp_state callback.

    ANSIBLE_CONFIG / ANSIBLE_LOG_PATH follow the design. The BP_* variables tell the callback where to write
    (its defaults are the same paths, so it also works without them).
    """
    env = dict(os.environ)
    env["ANSIBLE_CONFIG"] = str(paths.ansible_dir / "ansible.cfg")
    env["ANSIBLE_LOG_PATH"] = str(paths.log_file(phase))
    env.setdefault("ANSIBLE_FORCE_COLOR", "0")
    env.update(
        {
            "BP_PHASE": phase,
            "BP_ETC_DIR": str(paths.etc),
            "BP_VAR_DIR": str(paths.var),
            "BP_LOG_FILE": str(paths.log_file(phase)),
            "BP_RUN_STARTED": started,
            "BP_CHECK_MODE": "1" if check else "0",
        }
    )
    return env


def run_playbook(cmd: list[str], env: dict[str, str], cwd: Path) -> int:
    """Run ansible-playbook with the console attached. Returns its raw exit code (127 when it is missing)."""
    paths_log = env.get("ANSIBLE_LOG_PATH")
    if paths_log:
        os.makedirs(os.path.dirname(paths_log), exist_ok=True)
    try:
        return subprocess.run(  # noqa: S603
            cmd, env=env, cwd=str(cwd) if cwd.is_dir() else None, stdin=subprocess.DEVNULL, check=False
        ).returncode
    except FileNotFoundError:
        return 127


# ---------------------------------------------------------------- state files


def _read_json(path: Path) -> Any:
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def read_states(state_dir: Path) -> list[dict[str, Any]]:
    """All state/<step>.json files as dicts, with the file mtime added as `_mtime`."""
    out: list[dict[str, Any]] = []
    if not state_dir.is_dir():
        return out
    for path in sorted(state_dir.glob("*.json")):
        doc = _read_json(path)
        if isinstance(doc, dict) and isinstance(doc.get("step"), str):
            try:
                doc["_mtime"] = path.stat().st_mtime
            except OSError:
                continue
            out.append(doc)
    return out


def write_step_state(
    paths: Paths,
    step: str,
    *,
    status: str,
    started: str,
    finished: str | None,
    duration_s: float | None,
    input_hash: str = "",
    error: dict[str, Any] | None = None,
    warnings: list[dict[str, str]] | None = None,
) -> None:
    """state/<step>.json for the Python steps F00 and F05 (same keys as the bp_state callback)."""
    path = paths.state_dir / f"{step}.json"
    previous = _read_json(path)
    old_attempts = previous.get("attempts", 0) if isinstance(previous, dict) else 0
    attempts = old_attempts + 1 if status == "running" else max(old_attempts, 1)
    doc = {
        "schema_version": SCHEMA_VERSION,
        "step": step,
        "name": PYTHON_STEP_NAMES[step],
        "playbook": "firstboot",
        "status": status,
        "input_hash": input_hash,
        "started": started,
        "finished": finished,
        "duration_s": duration_s,
        "attempts": attempts,
        "changed": 0,
        "warnings": warnings or [],
        "error": error,
        "log": str(paths.log_file("firstboot")),
    }
    atomic_write(path, json.dumps(doc, ensure_ascii=False, indent=2) + "\n", 0o644)


def read_report(paths: Paths) -> dict[str, Any] | None:
    doc = _read_json(paths.report)
    return doc if isinstance(doc, dict) else None


def write_report(
    paths: Paths,
    *,
    phase: str,
    exit_code: int,
    started: str,
    finished: str,
    duration_s: float,
    error: dict[str, Any] | None,
    failed_step: str | None,
    next_action: str | None,
    node_name: str | None = None,
    steps: list[dict[str, Any]] | None = None,
    warnings: list[dict[str, str]] | None = None,
) -> None:
    """report.json written by the entry point only when the callback could not (Python failure, missing report)."""
    old = read_report(paths) or {}
    keep = old if old.get("phase") == phase else {}
    result = "success" if exit_code == EXIT_OK else ("waiting_operator" if exit_code == EXIT_OPERATOR else "failed")
    doc = {
        "schema_version": SCHEMA_VERSION,
        "tool_version": TOOL_VERSION,
        "phase": phase,
        "node_name": node_name or keep.get("node_name"),
        "site_name": keep.get("site_name"),
        "cluster_name": keep.get("cluster_name"),
        "site_fingerprint": keep.get("site_fingerprint"),
        "result": result,
        "exit_code": exit_code,
        "started": started,
        "finished": finished,
        "duration_s": duration_s,
        "image": keep.get("image"),
        "steps": steps or [],
        "warnings": warnings or [],
        "failed_step": failed_step,
        "error": error,
        "log": str(paths.log_file(phase)),
        "next_action": next_action,
    }
    atomic_write(paths.report, json.dumps(doc, ensure_ascii=False, indent=2) + "\n", 0o644)


def read_node_name(paths: Paths) -> str | None:
    """NODE_NAME from /etc/bp-deploy/node.env."""
    try:
        with open(paths.etc / "node.env", encoding="utf-8") as fh:
            for line in fh:
                key, sep, value = line.strip().partition("=")
                if sep and key == "NODE_NAME":
                    return value.strip().strip("'\"") or None
    except OSError:
        pass
    return None


# ---------------------------------------------------------------- exit code translation


@dataclass
class Outcome:
    code: int
    failed_step: str | None = None
    step_name: str | None = None
    message: str | None = None
    hint: str | None = None


def _valid_code(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value in VALID_ERROR_CODES


def translate_exit(rc: int, paths: Paths, phase: str, run_started_ts: float) -> Outcome:
    """Map ansible-playbook's exit code plus the callback's files to exit-codes.md (0, 2..8).

    Only files written during this run count (mtime >= run start). Priority:
      1. a `failed` step of this phase: its error.exit_code (4 when absent or invalid)
      2. a fresh report.json with a nonzero exit_code (callback decided, e.g. 6, 7, 8)
      3. a `waiting_operator` step (J70): 7
      4. ansible rc 0: 0, anything else: 4
    """
    fresh = [
        s for s in read_states(paths.state_dir) if s["_mtime"] >= run_started_ts - 0.05 and s.get("playbook") == phase
    ]
    failed = sorted((s for s in fresh if s.get("status") == "failed"), key=lambda s: s["_mtime"])
    if failed:
        step = failed[-1]
        err = step.get("error") if isinstance(step.get("error"), dict) else {}
        code = err.get("exit_code") if _valid_code(err.get("exit_code")) else EXIT_STEP_FAILED
        return Outcome(code, step["step"], step.get("name"), err.get("message"), err.get("hint"))

    report = read_report(paths)
    report_fresh = False
    if report is not None:
        try:
            report_fresh = paths.report.stat().st_mtime >= run_started_ts - 0.05 and report.get("phase") == phase
        except OSError:
            report_fresh = False
    if report_fresh and report is not None:
        code = report.get("exit_code")
        if _valid_code(code) and code != EXIT_OK:
            err = report.get("error") if isinstance(report.get("error"), dict) else {}
            return Outcome(code, report.get("failed_step"), None, err.get("message"), err.get("hint"))

    waiting = [s for s in fresh if s.get("status") == "waiting_operator"]
    if waiting:
        return Outcome(EXIT_OPERATOR, waiting[-1]["step"], waiting[-1].get("name"))
    if rc == 0:
        return Outcome(EXIT_OK)
    return Outcome(EXIT_STEP_FAILED)


def render_failure(outcome: Outcome, log: Path, default_hint: str) -> str:
    """Three-line console form (exit-codes.md section 3) for a failure that the callback did not print itself."""
    step = (
        f"[{outcome.failed_step}{' ' + outcome.step_name if outcome.step_name else ''}] " if outcome.failed_step else ""
    )
    lines = [f"{step}실패 (종료 코드 {outcome.code})"]
    lines.append(f"무엇이: {outcome.message or 'ansible-playbook 실행이 실패했습니다.'}")
    lines.append(f"다음 할 일: {outcome.hint or default_hint}")
    lines.append(f"로그: {log}")
    return "\n".join(lines)


def sync_report(paths: Paths, phase: str, outcome: Outcome, run_started: str, run_started_ts: float) -> None:
    """Make report.json agree with the exit code the entry point returns (the manager reads exit_code there).

    The callback normally writes report.json. If it is missing, stale, or its exit_code differs from the
    translated one, patch (or create) it so `bp-status --json` and the manager see the same code.
    """
    report = read_report(paths)
    try:
        fresh = (
            report is not None
            and paths.report.stat().st_mtime >= run_started_ts - 0.05
            and report.get("phase") == phase
        )
    except OSError:
        fresh = False
    if fresh and report is not None and report.get("exit_code") == outcome.code:
        return
    finished = now_iso()
    err = None
    if outcome.code not in (EXIT_OK, EXIT_OPERATOR):
        err = {
            "exit_code": outcome.code,
            "message": outcome.message or "ansible-playbook 실행이 실패했습니다.",
            "hint": outcome.hint or "로그를 확인한 뒤 같은 명령을 다시 실행하세요.",
        }
    if fresh and report is not None:
        report["exit_code"] = outcome.code
        report["result"] = (
            "success"
            if outcome.code == EXIT_OK
            else ("waiting_operator" if outcome.code == EXIT_OPERATOR else "failed")
        )
        if err and not report.get("error"):
            report["error"] = err
        if outcome.failed_step and not report.get("failed_step"):
            report["failed_step"] = outcome.failed_step
        atomic_write(paths.report, json.dumps(report, ensure_ascii=False, indent=2) + "\n", 0o644)
        return
    write_report(
        paths,
        phase=phase,
        exit_code=outcome.code,
        started=run_started,
        finished=finished,
        duration_s=max(0.0, round(datetime.now().timestamp() - run_started_ts, 1)),
        error=err,
        failed_step=outcome.failed_step,
        next_action=err["hint"] if err else None,
        node_name=read_node_name(paths),
    )
