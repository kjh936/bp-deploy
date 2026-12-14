"""T-05: bp_state callback. Runs real ansible-playbook against localhost with the callback enabled.

Checks the files the callback writes (state/<step>.json, report.json, log lines, console, /etc/issue) and that fake
secrets never show up in any of them. Paths are redirected with BP_* environment variables.
"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

import pytest

pytest.importorskip("ansible.plugins.callback")  # not the repo directory ansible/
pytestmark = pytest.mark.skipif(shutil.which("ansible-playbook") is None, reason="ansible-playbook is not installed")

from .ansible_helpers import (  # noqa: E402
    ALL_SECRETS,
    CALLBACK_FILE,
    SECRET_PEM,
    SECRET_PEM_BODY,
    Env,
    bp_state,
)


@pytest.fixture()
def env(tmp_path: Path) -> Env:
    return Env(tmp_path)


HEADER = """---
- name: test
  hosts: all
  gather_facts: false
  vars_files:
    - {secrets}
  tasks:
"""


def play(env: Env, tasks: str) -> str:
    return HEADER.format(secrets=env.etc / "ansible-secrets.yml") + tasks


OK_TASKS = """
    - name: Step J00 changes one thing
      ansible.builtin.command: /bin/true
      changed_when: true
      tags: [J00]

    - name: Step J00 does not change
      ansible.builtin.command: /bin/true
      changed_when: false
      tags: [J00]

    - name: Step J10 skipped by when
      ansible.builtin.debug:
        msg: never
      when: false
      tags: [J10]

    - name: Step J20 warns
      ansible.builtin.debug:
        msg: "[WARN V-14] 시간 동기화가 늦습니다."
      tags: [J20]
"""


# ---------------------------------------------------------------------------------------- success


def test_success_writes_state_report_log_console_issue(env: Env) -> None:
    proc = env.run(play(env, OK_TASKS))
    assert proc.returncode == 0, proc.stdout + proc.stderr

    j00 = env.state("J00")
    assert j00["schema_version"] == 1
    assert (j00["step"], j00["name"], j00["playbook"]) == ("J00", "preflight", "cluster-join")
    assert j00["status"] == "done"
    assert j00["changed"] == 1
    assert j00["attempts"] == 1
    assert j00["error"] is None
    assert j00["input_hash"].startswith("sha256:")
    assert j00["started"] and j00["finished"] and j00["duration_s"] is not None
    assert j00["log"] == str(env.log)

    assert env.state("J10")["status"] == "skipped"
    j20 = env.state("J20")
    assert j20["warnings"] == [{"code": "V-14", "message": "시간 동기화가 늦습니다."}]

    report = env.report()
    assert report["schema_version"] == 1
    assert report["phase"] == "cluster-join"
    assert report["result"] == "success"
    assert report["exit_code"] == 0
    assert report["node_name"] == "bp-db1"
    assert report["site_name"] == "acme-seoul"
    assert report["site_fingerprint"] == "3fa91c0d"
    assert report["started"] == "2026-12-14T13:04:01+09:00"
    assert report["image"] == {"bp_version": "5.1.0", "image_name": "bp-5.1.0-ol9.6-b03", "build": "b03"}
    assert [s["step"] for s in report["steps"]] == ["J00", "J10", "J20"]
    assert report["warnings"] == [{"code": "V-14", "step": "J20", "message": "시간 동기화가 늦습니다."}]
    assert report["failed_step"] is None
    assert report["error"] is None

    log = env.log.read_text(encoding="utf-8")
    assert " INFO J00 preflight  Step J00 changes one thing ... changed" in log
    assert " INFO J10 config-db-repl  Step J10 skipped by when ... skipped" in log
    assert " WARN J20 mongo-rs  V-14 시간 동기화가 늦습니다." in log

    assert "[J00 preflight] 진행 중" in env.console.read_text(encoding="utf-8")
    issue = env.issue.read_text(encoding="utf-8")
    assert issue.startswith("Oracle Linux Server\n")  # original text is kept
    assert "==== bp-deploy ====" in issue
    assert "[cluster-join] 완료" in issue


@pytest.mark.parametrize(
    ("mode", "needle"),
    [("single", "재부팅 뒤 cluster-join이 자동 실행"), ("ha", "컨트롤러에서 'bp-cluster-join'")],
)
def test_firstboot_success_block_has_node_fingerprint_and_next_step(env: Env, mode: str, needle: str) -> None:
    gv = env.etc / "group_vars" / "all.yml"
    gv.write_text(gv.read_text(encoding="utf-8") + f"bp_mode: {mode}\n", encoding="utf-8")
    proc = env.run(play(env, OK_TASKS), name="firstboot")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    issue = env.issue.read_text(encoding="utf-8")
    assert "[firstboot] 완료" in issue
    assert "노드: bp-db1" in issue
    assert "사이트 지문: 3fa91c0d" in issue
    assert needle in issue


def test_attempts_increase_and_changed_is_last_run(env: Env) -> None:
    assert env.run(play(env, OK_TASKS)).returncode == 0
    second = OK_TASKS.replace("changed_when: true", "changed_when: false")
    assert env.run(play(env, second)).returncode == 0
    j00 = env.state("J00")
    assert j00["attempts"] == 2
    assert j00["changed"] == 0
    assert env.issue.read_text(encoding="utf-8").count("==== bp-deploy ====") == 1  # block replaced, not duplicated


def test_untagged_playbook_names_are_ignored(env: Env) -> None:
    proc = env.run(play(env, OK_TASKS), name="image-build")
    assert proc.returncode == 0
    assert not (env.var / "report.json").exists()
    assert not (env.var / "state").exists()


def test_bp_phase_overrides_playbook_name(env: Env) -> None:
    proc = env.run(play(env, OK_TASKS), name="whatever", extra_env={"BP_PHASE": "firstboot"})
    assert proc.returncode == 0
    assert env.state("J00")["playbook"] == "firstboot"
    assert env.report()["phase"] == "firstboot"


def test_check_mode_writes_no_state(env: Env) -> None:
    proc = env.run(play(env, OK_TASKS), "--check")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert not (env.var / "state").exists()
    assert not (env.var / "report.json").exists()
    assert env.issue.read_text(encoding="utf-8") == "Oracle Linux Server\n\\S \\r\n"
    assert "check 모드" in env.log.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------------------- failures

FAIL_E8 = """
    - name: Step J00 ok
      ansible.builtin.debug:
        msg: fine
      tags: [J00]

    - name: Stop because J10 needs force
      ansible.builtin.fail:
        msg: |-
          [E8] 무엇이: slave에 이미 데이터가 있습니다.
          왜: 덤프를 복원하면 기존 설정이 지워집니다.
          다음 할 일: 'bp-cluster-join --from J10 --force J10'으로 다시 실행하세요.
      tags: [J10]

    - name: Never reached
      ansible.builtin.debug:
        msg: no
      tags: [J20]
"""


def test_fail_with_exit_code_marker(env: Env) -> None:
    proc = env.run(play(env, FAIL_E8))
    assert proc.returncode != 0
    j10 = env.state("J10")
    assert j10["status"] == "failed"
    assert j10["error"]["exit_code"] == 8
    assert j10["error"]["message"] == "slave에 이미 데이터가 있습니다. 왜: 덤프를 복원하면 기존 설정이 지워집니다."
    assert j10["error"]["hint"] == "'bp-cluster-join --from J10 --force J10'으로 다시 실행하세요."
    assert not env.has_state("J20")
    report = env.report()
    assert report["result"] == "failed"
    assert report["exit_code"] == 8
    assert report["failed_step"] == "J10"
    assert report["error"]["exit_code"] == 8
    assert report["next_action"] == j10["error"]["hint"]
    issue = env.issue.read_text(encoding="utf-8")
    assert "[J10 config-db-repl] 실패 (종료 코드 8)" in issue
    assert "ERROR J10 config-db-repl" in env.log.read_text(encoding="utf-8")


def test_fail_without_marker_is_exit_code_4(env: Env) -> None:
    tasks = """
    - name: Plain failure
      ansible.builtin.fail:
        msg: something broke
      tags: [J40]
"""
    assert env.run(play(env, tasks)).returncode != 0
    assert env.state("J40")["error"]["exit_code"] == 4
    assert env.report()["exit_code"] == 4
    assert env.report()["failed_step"] == "J40"


def test_failed_command_is_exit_code_4(env: Env) -> None:
    tasks = """
    - name: Command that fails
      ansible.builtin.command: /bin/false
      changed_when: false
      tags: [J50]
"""
    assert env.run(play(env, tasks)).returncode != 0
    assert env.state("J50")["status"] == "failed"
    assert env.report()["exit_code"] == 4


def test_ignored_failure_does_not_fail_the_step(env: Env) -> None:
    tasks = """
    - name: Allowed to fail
      ansible.builtin.command: /bin/false
      changed_when: false
      ignore_errors: true
      tags: [J60]

    - name: Then fine
      ansible.builtin.debug:
        msg: ok
      tags: [J60]
"""
    assert env.run(play(env, tasks)).returncode == 0
    assert env.state("J60")["status"] == "done"
    assert env.report()["exit_code"] == 0


def test_retries_are_logged_and_ignored_final_failure_keeps_step_done(env: Env) -> None:
    missing = env.work / "never-created"
    tasks = f"""
    - name: Wait for a file that never appears
      ansible.builtin.command: test -e {missing}
      register: bp_test_wait
      changed_when: false
      until: bp_test_wait.rc == 0
      retries: 2
      delay: 1
      ignore_errors: true
      tags: [J00]

    - name: Next task in the same step
      ansible.builtin.debug:
        msg: continue
      tags: [J00]
"""
    assert env.run(play(env, tasks)).returncode == 0
    assert env.state("J00")["status"] == "done"
    log = env.log.read_text(encoding="utf-8")
    assert "Wait for a file that never appears ... retry 2/3" in log
    assert "failed (ignored)" in log


# ---------------------------------------------------------------------------------------- waiting operator

WAITING = """
    - name: Checklist is ready
      ansible.builtin.debug:
        msg: |-
          [W7] 무엇이: H&C 등록 체크리스트를 만들었습니다.
          다음 할 일: Service Provider에서 등록한 뒤 'bp-cluster-join --confirm hc'를 실행하세요.
      tags: [J70]

    - name: Stop the run and wait for the operator
      ansible.builtin.meta: end_play
      tags: [J70]

    - name: After the stop
      ansible.builtin.debug:
        msg: no
      tags: [J80]
"""


def test_waiting_operator_is_exit_code_7(env: Env) -> None:
    proc = env.run(play(env, WAITING))
    assert proc.returncode == 0, proc.stdout + proc.stderr
    j70 = env.state("J70")
    assert j70["status"] == "waiting_operator"
    assert j70["error"] is None
    assert not env.has_state("J80")
    report = env.report()
    assert report["result"] == "waiting_operator"
    assert report["exit_code"] == 7
    assert report["failed_step"] is None
    assert report["next_action"] == "Service Provider에서 등록한 뒤 'bp-cluster-join --confirm hc'를 실행하세요."
    assert "운영자 확인 필요" in env.issue.read_text(encoding="utf-8")


def test_j90_state_is_not_created_before_j90_starts(env: Env) -> None:
    assert env.run(play(env, WAITING)).returncode == 0
    assert not env.has_state("J90")


# ---------------------------------------------------------------------------------------- T-05 secrets

LEAKY = """
    - name: Use secrets quietly
      ansible.builtin.command: "echo {{{{ bp_secrets.mariadb.root_password }}}} {{{{ bp_secrets.redis.password }}}}"
      changed_when: true
      no_log: true
      tags: [J10]

    - name: Fail loudly with a secret in the message
      ansible.builtin.fail:
        msg: |-
          [E4] 무엇이: 로그인 실패 {{{{ bp_secrets.mariadb.root_password }}}}
          다음 할 일: 비밀번호 {{{{ bp_secrets.redis.password }}}} 를 확인하세요.
      tags: [J20]
"""


def test_secret_in_a_fail_msg_is_masked_in_everything_the_callback_writes(env: Env) -> None:
    # A task author who forgets no_log leaks into ansible's own stdout/log (not ours to rewrite), so the callback's
    # own log lines go to a separate file here and only the callback's outputs are checked.
    own_log = env.base / "bp-own.log"
    proc = env.run(play(env, LEAKY.format()), extra_env={"BP_LOG_FILE": str(own_log)})
    assert proc.returncode != 0
    assert env.state("J20")["status"] == "failed"
    blob = env.all_output_files(own_log)
    for secret in ALL_SECRETS:
        assert secret not in blob
    assert "***" in env.state("J20")["error"]["message"]
    assert "***" in env.state("J20")["error"]["hint"]
    assert "***" in own_log.read_text(encoding="utf-8")


def test_no_log_task_failure_text_is_not_recorded(env: Env) -> None:
    tasks = """
    - name: Quiet failing command with secret
      ansible.builtin.command: "sh -c 'echo {{ bp_secrets.mariadb.root_password }} >&2; exit 3'"
      changed_when: false
      no_log: true
      tags: [J10]
"""
    proc = env.run(play(env, tasks), "-vvv")
    assert proc.returncode != 0
    j10 = env.state("J10")
    assert j10["status"] == "failed"
    assert j10["error"]["exit_code"] == 4
    assert "no_log" in j10["error"]["message"]
    blob = env.all_output_files() + proc.stdout + proc.stderr
    for secret in ALL_SECRETS:
        assert secret not in blob


def test_secret_in_ansible_output_for_no_log_tasks_is_zero(env: Env) -> None:
    """T-05 pass criterion: grep over log, ansible output and report.json finds nothing."""
    tasks = """
    - name: Quiet task
      ansible.builtin.command: "echo {{ bp_secrets.redis.password }}"
      changed_when: false
      no_log: true
      tags: [J30]
"""
    proc = env.run(play(env, tasks), "-vv")
    assert proc.returncode == 0
    blob = env.all_output_files() + proc.stdout + proc.stderr
    for secret in ALL_SECRETS:
        assert secret not in blob


# ---------------------------------------------------------------------------------------- unit tests


def test_split_error_message_variants() -> None:
    code, message, hint = bp_state.split_error_message("[E6] 무엇이: a. 왜: b.\n다음 할 일: c\n  d")
    assert (code, message, hint) == (6, "a. 왜: b.", "c d")
    code, message, hint = bp_state.split_error_message("plain text")
    assert (code, message, hint) == (4, "plain text", bp_state.DEFAULT_HINT)
    code, _, _ = bp_state.split_error_message("[E1] 무엇이: x")  # 1 is not a valid code
    assert code == 4
    code, _, _ = bp_state.split_error_message("[E9] 무엇이: x")
    assert code == 4


def test_masker_hides_values_and_pem_lines() -> None:
    masker = bp_state.Masker()
    masker.add_tree({"a": {"b": ["abcd1234", 12345, True, "ab"]}, "pem": SECRET_PEM})
    out = masker.mask(f"x abcd1234 y {SECRET_PEM_BODY} z ab")
    assert "abcd1234" not in out
    assert SECRET_PEM_BODY not in out
    assert "x *** y" in out
    assert out.endswith("z ab")  # values shorter than 4 characters are left alone


def test_atomic_write_leaves_no_temp_files(tmp_path: Path) -> None:
    target = tmp_path / "d" / "f.json"
    bp_state.atomic_write_text(str(target), "{}\n")
    bp_state.atomic_write_text(str(target), '{"a": 1}\n')
    assert target.read_text(encoding="utf-8") == '{"a": 1}\n'
    assert [p.name for p in target.parent.iterdir()] == ["f.json"]


def test_callback_is_python39_syntax() -> None:
    import ast

    ast.parse(CALLBACK_FILE.read_text(encoding="utf-8"), feature_version=(3, 9))
    assert sys.version_info >= (3, 9)
