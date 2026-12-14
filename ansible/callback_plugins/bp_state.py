"""bp_state: step state JSON, report.json, log summary lines and console/issue display.

Contracts: docs/contracts/state.md (state/<step>.json, report.json), docs/contracts/exit-codes.md
(fail msg format, exit codes). Design: docs/design.md "로깅", "멱등성", "오류 처리와 종료 코드".

Standard library only, Python 3.9 compatible (it runs inside ansible-playbook on the VM).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import time
from datetime import datetime

from ansible.plugins.callback import CallbackBase

from ansible import constants as C
from ansible import context

DOCUMENTATION = r"""
    name: bp_state
    type: notification
    short_description: Writes bp-deploy step states, report.json, log lines and console/issue text
    description:
      - One state file per step tag (F10, J10 ...) under C(<BP_VAR_DIR>/state).
      - A run summary in C(<BP_VAR_DIR>/report.json).
      - Never records secrets (no_log results are not recorded; values from ansible-secrets.yml are replaced by C(***)).
    requirements:
      - enable in ansible.cfg with C(callbacks_enabled = bp_state)
    notes:
      - "Environment (all optional): BP_PHASE, BP_ETC_DIR, BP_VAR_DIR, BP_LOG_FILE, BP_RUN_STARTED, BP_CHECK_MODE,
        BP_CONSOLE_PATH, BP_ISSUE_PATH, BP_SECRETS_FILE, BP_IMAGE_RELEASE_FILE."
      - "Markers in ansible.builtin.debug msg: '[WARN <code>] text' adds a warning, '[W7] text' stops the run as
        waiting_operator (exit code 7). fail msg '[E<code>] 무엇이: ... 왜: ... 다음 할 일: ...' sets the exit code."
"""

SCHEMA_VERSION = 1
TOOL_VERSION = "0.1.0"
PHASES = ("firstboot", "cluster-join", "add-node")
STEP_RE = re.compile(r"^[FJ][0-9]{2}$")
VALID_CODES = (2, 3, 4, 5, 6, 7, 8)
MASK = "***"
ISSUE_BEGIN = "==== bp-deploy ===="
ISSUE_END = "==== /bp-deploy ===="
MAX_TEXT = 600

# Step ID -> design name (docs/design.md F and J tables, state.md `name`).
STEP_NAMES = {
    "F00": "inputs",
    "F05": "validate",
    "F10": "identity",
    "F15": "network",
    "F20": "time",
    "F25": "os-tuning",
    "F30": "firewall",
    "F35": "storage",
    "F40": "bp-config",
    "F45": "mariadb",
    "F50": "mongo",
    "F55": "redis",
    "F60": "users-auth",
    "F65": "web",
    "F70": "elastic",
    "F75": "bp-autostart",
    "F80": "db-create",
    "F90": "finalize",
    "J00": "preflight",
    "J10": "config-db-repl",
    "J15": "reporting-db-repl",
    "J20": "mongo-rs",
    "J30": "redis-ha",
    "J40": "users-auth",
    "J50": "bp-start",
    "J60": "web-start",
    "J70": "hc-checklist",
    "J80": "post-verify",
    "J90": "finalize",
}

DEFAULT_HINT = "원인을 고친 뒤 같은 명령을 다시 실행하세요. 자세한 내용은 로그를 확인하세요."
NO_LOG_TEXT = "no_log 작업이라 출력이 가려졌습니다."

_ERR_PREFIX = re.compile(r"^\s*\[E([0-9])\]\s*")
_WARN_MARK = re.compile(r"^\s*\[WARN(?:\s+([A-Za-z0-9._-]+))?\]\s*(.*)$", re.S)
_WAIT_MARK = re.compile(r"^\s*\[W7\]\s*(.*)$", re.S)


def now_iso():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def log_timestamp():
    return datetime.now().astimezone().strftime("%Y-%m-%dT%H:%M:%S%z")


def atomic_write_text(path, text, mode=0o644):
    """Write to a temp file in the same directory, then rename (state.md common rule)."""
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".bp_state.", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def read_json(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def read_yaml(path):
    try:
        import yaml  # ansible depends on PyYAML

        with open(path, encoding="utf-8") as fh:
            return yaml.safe_load(fh)
    except Exception:  # noqa: BLE001 - unreadable file means "no data"
        return None


def read_env_file_value(path, key):
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                name, sep, value = line.strip().partition("=")
                if sep and name == key:
                    return value.strip().strip("'\"") or None
    except OSError:
        pass
    return None


def group_mode_is_single(etc_dir):
    """True when group_vars/all.yml says bp_mode: single (the console hint differs for single and ha)."""
    data = read_yaml(os.path.join(etc_dir, "group_vars", "all.yml"))
    return isinstance(data, dict) and data.get("bp_mode") == "single"


class Masker:
    """Replaces known secret values with *** (T-05). Values come from ansible-secrets.yml."""

    MIN_LENGTH = 4

    def __init__(self):
        self._values = []

    def load_file(self, path):
        doc = read_yaml(path)
        if doc is not None:
            self.add_tree(doc)

    def add_tree(self, node):
        if isinstance(node, dict):
            for value in node.values():
                self.add_tree(value)
        elif isinstance(node, (list, tuple)):
            for value in node:
                self.add_tree(value)
        elif isinstance(node, str):
            self.add(node)

    def add(self, value):
        value = value.strip()
        if len(value) < self.MIN_LENGTH:
            return
        candidates = [value]
        if "\n" in value:  # PEM and other multi-line values: also hide every long line
            candidates += [ln.strip() for ln in value.splitlines() if len(ln.strip()) >= 8]
        for item in candidates:
            if item not in self._values:
                self._values.append(item)
        self._values.sort(key=len, reverse=True)

    def mask(self, text):
        if not isinstance(text, str):
            return text
        for value in self._values:
            if value in text:
                text = text.replace(value, MASK)
        return text


def split_error_message(raw):
    """fail msg -> (exit_code, message, hint). Format: exit-codes.md section 4."""
    code = 4
    text = raw.strip()
    match = _ERR_PREFIX.match(text)
    if match:
        if int(match.group(1)) in VALID_CODES:
            code = int(match.group(1))
        text = text[match.end() :]
    what_why = []
    hint_lines = []
    in_hint = False
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("다음 할 일:"):
            in_hint = True
            hint_lines.append(stripped[len("다음 할 일:") :].strip())
        elif in_hint:
            hint_lines.append(stripped)
        else:
            what_why.append(stripped)
    message = " ".join(what_why)
    for prefix in ("무엇이:", "무엇이 :"):
        if message.startswith(prefix):
            message = message[len(prefix) :].strip()
    hint = " ".join(hint_lines) or DEFAULT_HINT
    return code, message[:MAX_TEXT], hint[:MAX_TEXT]


class StepRecord:
    def __init__(self, step, playbook, attempts, log_path, input_hash):
        self.step = step
        self.name = STEP_NAMES.get(step, step.lower())
        self.playbook = playbook
        self.status = "running"
        self.input_hash = input_hash
        self.started = now_iso()
        self.started_mono = time.monotonic()
        self.finished = None
        self.duration_s = None
        self.attempts = attempts
        self.changed = 0
        self.ok = 0
        self.skipped = 0
        self.failed = 0
        self.warnings = []
        self.error = None
        self.waiting = False
        self.next_action = None
        self.log = log_path

    def as_state(self):
        return {
            "schema_version": SCHEMA_VERSION,
            "step": self.step,
            "name": self.name,
            "playbook": self.playbook,
            "status": self.status,
            "input_hash": self.input_hash,
            "started": self.started,
            "finished": self.finished,
            "duration_s": self.duration_s,
            "attempts": self.attempts,
            "changed": self.changed,
            "warnings": self.warnings,
            "error": self.error,
            "log": self.log,
        }

    def as_report_step(self):
        return {
            "step": self.step,
            "name": self.name,
            "status": self.status,
            "duration_s": self.duration_s,
            "changed": self.changed,
        }

    def finish(self):
        """Decide the final status from the counters (state.md: skipped = every task skipped by `when`)."""
        if self.failed:
            self.status = "failed"
        elif self.waiting:
            self.status = "waiting_operator"
        elif self.ok == 0 and self.skipped > 0:
            self.status = "skipped"
        else:
            self.status = "done"
        self.finished = now_iso()
        self.duration_s = round(time.monotonic() - self.started_mono, 1)


class CallbackModule(CallbackBase):
    CALLBACK_VERSION = 2.0
    CALLBACK_TYPE = "notification"
    CALLBACK_NAME = "bp_state"
    CALLBACK_NEEDS_ENABLED = True

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        env = os.environ
        self.etc_dir = env.get("BP_ETC_DIR", "/etc/bp-deploy")
        self.var_dir = env.get("BP_VAR_DIR", "/var/lib/bp-deploy")
        self.console_path = env.get("BP_CONSOLE_PATH", "/dev/console")
        self.issue_path = env.get("BP_ISSUE_PATH", "/etc/issue")
        self.image_release_path = env.get("BP_IMAGE_RELEASE_FILE", "/etc/bp-image-release")
        self.masker = Masker()
        self.masker.load_file(env.get("BP_SECRETS_FILE", os.path.join(self.etc_dir, "ansible-secrets.yml")))
        self.active = False
        self.check_mode = False
        self.phase = None
        self.playbook = None
        self.log_path = None
        self.run_started = None
        self.run_started_mono = time.monotonic()
        self.steps = {}  # step -> StepRecord, insertion order = execution order
        self.current = None
        self.warnings = []  # report.json warnings
        self.first_error = None  # {"step", "exit_code", "message", "hint"}
        self.node_name = None
        self.input_hash_base = None

    # ------------------------------------------------------------------ paths and small helpers

    @property
    def state_dir(self):
        return os.path.join(self.var_dir, "state")

    def _state_path(self, step):
        return os.path.join(self.state_dir, step + ".json")

    def _text(self, value):
        return self.masker.mask(value if isinstance(value, str) else str(value))

    def _step_of(self, task):
        for tag in getattr(task, "tags", None) or []:
            if isinstance(tag, str) and STEP_RE.match(tag):
                return tag
        return None

    def _compute_input_hash(self):
        digest = hashlib.sha256()
        try:
            with open(os.path.join(self.etc_dir, "answer.yaml"), "rb") as fh:
                digest.update(fh.read())
        except OSError:
            return ""
        digest.update(b"\n" + (self.node_name or "").encode("utf-8"))
        return "sha256:" + digest.hexdigest()

    def _write_state(self, rec):
        if self.check_mode:
            return
        try:
            text = json.dumps(rec.as_state(), ensure_ascii=False, indent=2) + "\n"
            atomic_write_text(self._state_path(rec.step), text)
        except OSError as exc:
            self._display.warning(f"bp_state: 상태 파일을 쓰지 못했습니다: {exc}")

    def _log_line(self, level, step, text):
        name = STEP_NAMES.get(step, "") if step else ""
        line = "{} {} {} {}  {}".format(log_timestamp(), level, step or "-", name, self._text(text))
        line = line.replace("\n", " ").replace("\r", " ")
        if not self.log_path:
            return
        try:
            os.makedirs(os.path.dirname(self.log_path) or ".", exist_ok=True)
            with open(self.log_path, "a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        except OSError:
            pass

    def _console(self, text):
        try:
            flags = os.O_WRONLY | os.O_APPEND | os.O_NONBLOCK
            if not os.path.exists(self.console_path):
                flags |= os.O_CREAT
            fd = os.open(self.console_path, flags, 0o644)
            try:
                os.write(fd, (self._text(text) + "\n").encode("utf-8"))
            finally:
                os.close(fd)
        except OSError:
            pass

    # ------------------------------------------------------------------ run lifecycle

    def v2_playbook_on_start(self, playbook):
        base = os.path.splitext(os.path.basename(getattr(playbook, "_file_name", "") or ""))[0]
        self.playbook = os.environ.get("BP_PHASE") or base
        self.active = self.playbook in PHASES
        if not self.active:
            return
        self.phase = self.playbook
        self.check_mode = bool(context.CLIARGS.get("check")) or os.environ.get("BP_CHECK_MODE") == "1"
        self.log_path = os.environ.get("BP_LOG_FILE") or os.environ.get("ANSIBLE_LOG_PATH") or C.DEFAULT_LOG_PATH
        self.run_started = os.environ.get("BP_RUN_STARTED") or now_iso()
        self.node_name = read_env_file_value(os.path.join(self.etc_dir, "node.env"), "NODE_NAME")
        self.input_hash_base = self._compute_input_hash()
        self._log_line("INFO", None, "{} 시작{}".format(self.phase, " (check 모드)" if self.check_mode else ""))

    def _enter(self, step):
        if step == self.current:
            return
        self._close_current()
        rec = self.steps.get(step)
        if rec is None:
            previous = read_json(self._state_path(step))
            attempts = 1
            if isinstance(previous, dict) and isinstance(previous.get("attempts"), int):
                attempts = previous["attempts"] + 1
            rec = StepRecord(step, self.playbook, attempts, self.log_path or "", self.input_hash_base)
            self.steps[step] = rec
        else:
            rec.status = "running"
        self.current = step
        self._write_state(rec)
        self._console(f"[{step} {rec.name}] 진행 중")
        self._log_line("INFO", step, "단계 시작")

    def _close_current(self):
        if self.current is None:
            return
        rec = self.steps[self.current]
        rec.finish()
        self._write_state(rec)
        level = "ERROR" if rec.status == "failed" else "INFO"
        self._log_line(level, rec.step, f"단계 종료: {rec.status} (changed {rec.changed}, {rec.duration_s:.1f}초)")
        self.current = None

    def v2_playbook_on_task_start(self, task, is_conditional):
        if not self.active:
            return
        step = self._step_of(task)
        if step:
            self._enter(step)

    # ------------------------------------------------------------------ task results

    def _rec_for(self, result):
        step = self._step_of(result._task)
        if step is None:
            return None
        if step not in self.steps:
            self._enter(step)
        return self.steps[step]

    def _result_text(self, result):
        """Text of a failed result. no_log results are never recorded."""
        res = result._result
        if res.get("_ansible_no_log") or getattr(result._task, "no_log", False):
            return NO_LOG_TEXT
        items = res.get("results")
        if isinstance(items, list) and res.get("msg") == "One or more items failed":
            # a loop: the useful text is in the first failed item (its own no_log flag counts)
            for item in items:
                if isinstance(item, dict) and (item.get("failed") or "exception" in item):
                    if item.get("_ansible_no_log"):
                        return NO_LOG_TEXT
                    res = item
                    break
        parts = []
        for key in ("msg", "stderr"):
            value = res.get(key)
            if isinstance(value, (list, tuple)):
                value = "\n".join(str(v) for v in value)
            if isinstance(value, str) and value.strip():
                parts.append(value.strip())
        text = "\n".join(parts) if parts else "작업이 실패했습니다."
        return self._text(text)

    def _task_label(self, result):
        return self._text(result.task_name or "task")

    def v2_runner_on_ok(self, result, **kwargs):
        if not self.active:
            return
        rec = self._rec_for(result)
        changed = bool(result._result.get("changed"))
        step = rec.step if rec else None
        outcome = "changed" if changed else "ok"
        if rec:
            rec.ok += 1
            if changed:
                rec.changed += 1
        self._check_markers(result, rec)
        self._log_line("INFO", step, f"{self._task_label(result)} ... {outcome}")

    def v2_runner_on_skipped(self, result, **kwargs):
        if not self.active:
            return
        rec = self._rec_for(result)
        if rec:
            rec.skipped += 1
        self._log_line("INFO", rec.step if rec else None, f"{self._task_label(result)} ... skipped")

    def v2_runner_on_failed(self, result, ignore_errors=False):
        if not self.active:
            return
        rec = self._rec_for(result)
        step = rec.step if rec else None
        text = self._result_text(result)
        if ignore_errors:
            self._log_line("WARN", step, f"{self._task_label(result)} ... failed (ignored)")
            return
        self._record_failure(rec, result, text, "failed")

    def v2_runner_on_unreachable(self, result, **kwargs):
        if not self.active:
            return
        rec = self._rec_for(result)
        host = result._host.get_name() if result._host else "?"
        if getattr(result._task, "ignore_unreachable", False):
            self._log_line(
                "WARN", rec.step if rec else None, f"{self._task_label(result)} ... unreachable {host} (ignored)"
            )
            return
        reason = self._result_text(result).replace("\n", " ")
        text = (
            f"[E4] 무엇이: {host}에 접속하지 못했습니다.\n"
            f"왜: {reason}\n"
            "다음 할 일: 노드가 켜져 있는지, deploy 키와 네트워크를 확인한 뒤 다시 실행하세요."
        )
        self._record_failure(rec, result, text, "unreachable")

    def v2_runner_retry(self, result):
        if not self.active:
            return
        res = result._result
        step = self._step_of(result._task)
        self._log_line(
            "INFO",
            step,
            "{} ... retry {}/{}".format(self._task_label(result), res.get("attempts", "?"), res.get("retries", "?")),
        )

    def _record_failure(self, rec, result, text, outcome):
        code, message, hint = split_error_message(text)
        if not message:
            message = f"작업 '{self._task_label(result)}'이(가) 실패했습니다."
        host = result._host.get_name() if result._host else None
        if host and code == 4 and not text.lstrip().startswith("[E"):
            message = f"[{host}] {self._task_label(result)}: {message}"
        error = {"exit_code": code, "message": self._text(message), "hint": self._text(hint)}
        step = rec.step if rec else None
        if rec:
            rec.failed += 1
            if rec.error is None:
                rec.error = error
            self._write_state(rec)
        if self.first_error is None:
            self.first_error = dict(error, step=step)
        self._log_line("ERROR", step, "{} ... {}: {}".format(self._task_label(result), outcome, error["message"]))

    def _check_markers(self, result, rec):
        """debug msg markers: [WARN <code>] adds a warning, [W7] stops as waiting_operator."""
        task = result._task
        if getattr(task, "no_log", False) or result._result.get("_ansible_no_log"):
            return
        if task.action not in ("debug", "ansible.builtin.debug"):
            return
        msg = result._result.get("msg")
        if isinstance(msg, (list, tuple)):
            msg = "\n".join(str(m) for m in msg)
        if not isinstance(msg, str):
            return
        msg = self._text(msg)
        wait = _WAIT_MARK.match(msg)
        if wait and rec is not None:
            rec.waiting = True
            hint = None
            for line in wait.group(1).splitlines():
                if line.strip().startswith("다음 할 일:"):
                    hint = line.strip()[len("다음 할 일:") :].strip()
            rec.next_action = hint or wait.group(1).strip()[:MAX_TEXT]
            return
        warn = _WARN_MARK.match(msg)
        if warn:
            entry = {"code": warn.group(1) or "WARN", "message": warn.group(2).strip()[:MAX_TEXT]}
            if rec is not None:
                rec.warnings.append(entry)
            self.warnings.append(dict(entry, step=rec.step if rec else None))
            self._log_line("WARN", rec.step if rec else None, "{} {}".format(entry["code"], entry["message"]))

    # ------------------------------------------------------------------ end of run

    def v2_playbook_on_stats(self, stats):
        if not self.active:
            return
        self._close_current()
        waiting = [r for r in self.steps.values() if r.status == "waiting_operator"]
        failed_hosts = sorted(set(list(getattr(stats, "failures", {}) or {}) + list(getattr(stats, "dark", {}) or {})))
        if self.first_error is None and failed_hosts:
            self.first_error = {
                "step": None,
                "exit_code": 4,
                "message": "ansible-playbook이 실패했습니다 (노드: {}).".format(", ".join(failed_hosts)),
                "hint": DEFAULT_HINT,
            }
        report = self._build_report(waiting)
        self._finish_outputs(report)

    def _build_report(self, waiting):
        finished = now_iso()
        error = None
        failed_step = None
        next_action = None
        if self.first_error is not None:
            code = self.first_error["exit_code"]
            error = {"exit_code": code, "message": self.first_error["message"], "hint": self.first_error["hint"]}
            failed_step = self.first_error.get("step")
            result = "failed"
            next_action = error["hint"]
        elif waiting:
            code = 7
            result = "waiting_operator"
            next_action = waiting[-1].next_action
        else:
            code = 0
            result = "success"
        group_vars = read_yaml(os.path.join(self.etc_dir, "group_vars", "all.yml"))
        group_vars = group_vars if isinstance(group_vars, dict) else {}
        image = None
        release = read_json(self.image_release_path)
        if isinstance(release, dict):
            image = {
                "bp_version": release.get("bp_version"),
                "image_name": release.get("image_name"),
                "build": release.get("build"),
            }
        return {
            "schema_version": SCHEMA_VERSION,
            "tool_version": TOOL_VERSION,
            "phase": self.phase,
            "node_name": self.node_name,
            "site_name": group_vars.get("bp_site_name"),
            "cluster_name": group_vars.get("bp_cluster_name"),
            "site_fingerprint": group_vars.get("bp_site_fingerprint"),
            "result": result,
            "exit_code": code,
            "started": self.run_started,
            "finished": finished,
            "duration_s": round(time.monotonic() - self.run_started_mono, 1),
            "image": image,
            "steps": [r.as_report_step() for r in self.steps.values()],
            "warnings": [dict(w) for w in self.warnings],
            "failed_step": failed_step,
            "error": error,
            "log": self.log_path,
            "next_action": next_action,
        }

    def _finish_outputs(self, report):
        if not self.check_mode:
            try:
                text = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
                atomic_write_text(os.path.join(self.var_dir, "report.json"), text)
            except OSError as exc:
                self._display.warning(f"bp_state: report.json을 쓰지 못했습니다: {exc}")
        block = self._render_block(report)
        self._log_line(
            "INFO" if report["exit_code"] in (0, 7) else "ERROR",
            report.get("failed_step"),
            f"결과 {report['result']} (종료 코드 {report['exit_code']})",
        )
        self._console(block)
        if not self.check_mode:
            self._update_issue(block)

    def _render_block(self, report):
        code = report["exit_code"]
        step = report.get("failed_step")
        rec = self.steps.get(step) if step else None
        if report["result"] == "failed":
            title = f"[{step or self.phase}{' ' + rec.name if rec else ''}] 실패 (종료 코드 {code})"
            err = report["error"]
            lines = [
                title,
                "무엇이: {}".format(err["message"]),
                "다음 할 일: {}".format(err["hint"]),
                "로그: {}".format(report["log"]),
            ]
        elif report["result"] == "waiting_operator":
            lines = [
                f"[{self.phase}] 운영자 확인 필요 (종료 코드 7, 오류 아님)",
                "다음 할 일: %s" % (report.get("next_action") or "체크리스트를 확인하세요."),
                "로그: {}".format(report["log"]),
            ]
        else:
            lines = [f"[{self.phase}] 완료 (종료 코드 0)"]
            if report.get("node_name"):
                lines.append("노드: {}".format(report["node_name"]))
            if report.get("site_fingerprint"):
                lines.append("사이트 지문: {}".format(report["site_fingerprint"]))
            if self.phase == "firstboot":
                single = group_mode_is_single(self.etc_dir)
                lines.append(
                    "다음 할 일: "
                    + (
                        "재부팅 뒤 cluster-join이 자동 실행됩니다. 'bp-status'로 진행을 확인하세요."
                        if single
                        else "모든 노드 first-boot가 끝나면 컨트롤러에서 'bp-cluster-join'을 실행하세요."
                    )
                )
        return self._text("\n".join(lines))

    def _update_issue(self, block):
        """Replace the bp-deploy block in /etc/issue, keep everything else."""
        try:
            with open(self.issue_path, encoding="utf-8") as fh:
                current = fh.read()
        except OSError:
            current = ""
        pattern = re.compile(re.escape(ISSUE_BEGIN) + r".*?" + re.escape(ISSUE_END) + r"\n?", re.S)
        current = pattern.sub("", current)
        if current and not current.endswith("\n"):
            current += "\n"
        new = current + f"{ISSUE_BEGIN}\n{block}\n{ISSUE_END}\n"
        try:
            atomic_write_text(self.issue_path, new)
        except OSError:
            pass
