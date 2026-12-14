"""bp-firstboot, bp-cluster-join, bp-status: fake ansible-playbook, exit code translation, lock, status JSON."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from bpdeploy import cli
from bpdeploy import runner as runner_mod
from bpdeploy.runner import Paths

ROOT = Path(__file__).resolve().parent.parent.parent

FAKE = """#!{python}
import json, os, sys, time
out = os.environ["FAKE_OUT"]
with open(out, "w") as fh:
    keys = [k for k in os.environ if k.startswith(("ANSIBLE_", "BP_"))]
    json.dump({{"argv": sys.argv[1:], "env": {{k: os.environ[k] for k in keys}}, "cwd": os.getcwd()}}, fh)
mode = os.environ.get("FAKE_MODE", "ok")
var = os.environ["BP_VAR_DIR"]
def state(step, status, playbook, error=None):
    os.makedirs(var + "/state", exist_ok=True)
    doc = {{"schema_version": 1, "step": step, "name": "x", "playbook": playbook, "status": status,
           "attempts": 1, "changed": 0, "error": error}}
    json.dump(doc, open(var + "/state/" + step + ".json", "w"))
pb = "cluster-join" if "cluster-join.yml" in " ".join(sys.argv) else "firstboot"
if mode == "fail45":
    state("F10", "done", pb)
    state("F45", "failed", pb, {{"exit_code": 4, "message": "mariadb 실패", "hint": "journalctl 확인"}})
    sys.exit(2)
if mode == "fail8":
    state("F80", "failed", pb, {{"exit_code": 8, "message": "데이터 있음", "hint": "--force F80"}})
    sys.exit(2)
if mode == "fail6":
    state("J00", "failed", pb, {{"exit_code": 6, "message": "bp-db2 대기 초과", "hint": "bp-status"}})
    sys.exit(2)
if mode == "weird":
    state("F45", "failed", pb, {{"exit_code": 99, "message": "m", "hint": "h"}})
    sys.exit(2)
if mode == "nostate":
    sys.exit(4)
if mode == "waiting":
    state("J70", "waiting_operator", pb)
    sys.exit(0)
if mode == "slow":
    time.sleep(float(os.environ.get("FAKE_SLEEP", "3")))
state("F90" if pb == "firstboot" else "J90", "done", pb)
sys.exit(0)
"""


@pytest.fixture()
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    fake = tmp_path / "fakebin" / "ansible-playbook"
    fake.parent.mkdir()
    fake.write_text(FAKE.format(python=sys.executable))
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
    dirs = {
        "etc": tmp_path / "etc",
        "var": tmp_path / "var",
        "log": tmp_path / "log",
        "lock": tmp_path / "run" / "bp-deploy.lock",
        "out": tmp_path / "out.json",
    }
    dirs["etc"].mkdir()
    (dirs["etc"] / "inventory.yml").write_text("all: {}\n")
    (dirs["etc"] / "ansible-secrets.yml").write_text("x: 1\n")
    monkeypatch.setenv("BP_ANSIBLE_PLAYBOOK", str(fake))
    monkeypatch.setenv("BP_ETC_DIR", str(dirs["etc"]))
    monkeypatch.setenv("BP_VAR_DIR", str(dirs["var"]))
    monkeypatch.setenv("BP_LOG_DIR", str(dirs["log"]))
    monkeypatch.setenv("BP_LOCK_FILE", str(dirs["lock"]))
    monkeypatch.setenv("FAKE_OUT", str(dirs["out"]))
    monkeypatch.delenv("FAKE_MODE", raising=False)
    return dirs


def _prepare_ok(argv: list[str]) -> int:
    _prepare_ok.calls.append(argv)  # type: ignore[attr-defined]
    sys.stderr.write("WARN V-16 site.vip: web이 2대인데 VIP가 없습니다.\n  → vip를 지정하세요\n")
    return 0


_prepare_ok.calls = []  # type: ignore[attr-defined]


def _prepare_fail(code: int, header: str | None = None) -> Any:
    def run(argv: list[str]) -> int:
        head = f"[{header}] 실패 (종료 코드 {code})" if header else f"실패 (종료 코드 {code})"
        sys.stderr.write(f"{head}\n무엇이: 입력이 없습니다.\n다음 할 일: seed ISO를 연결하세요.\n")
        return code

    return run


def _call(env: dict[str, Path]) -> dict[str, Any]:
    return json.loads(env["out"].read_text())


def _json(path: Path) -> Any:
    return json.loads(path.read_text())


def test_firstboot_success_args_and_env(env: dict[str, Path]) -> None:
    rc = cli.firstboot_main(["--debug", "--force", "F80"], prepare=_prepare_ok)
    assert rc == 0
    call = _call(env)
    argv = call["argv"]
    assert argv[:4] == ["-i", str(env["etc"] / "inventory.yml"), "-c", "local"]
    assert argv[4].endswith("ansible/playbooks/firstboot.yml")
    assert "-vv" in argv and "--tags" not in argv and "--check" not in argv
    assert json.loads(argv[argv.index("-e") + 1]) == {"bp_force": ["F80"]}
    assert call["env"]["ANSIBLE_CONFIG"] == str(ROOT / "ansible" / "ansible.cfg")
    assert call["env"]["ANSIBLE_LOG_PATH"] == str(env["log"] / "firstboot.log")
    assert call["env"]["BP_PHASE"] == "firstboot"
    assert call["cwd"] == str(ROOT / "ansible")
    # no password-like data on the command line
    assert not any("password" in a.lower() for a in argv)
    # F00/F05 state files written by Python
    f00, f05 = _json(env["var"] / "state/F00.json"), _json(env["var"] / "state/F05.json")
    assert f00["status"] == f05["status"] == "done" and f00["playbook"] == "firstboot" and f00["attempts"] == 1
    assert f05["warnings"] == [{"code": "V-16", "message": "web이 2대인데 VIP가 없습니다."}]
    # force passed to prepare as well
    assert "--force" in _prepare_ok.calls[-1]  # type: ignore[attr-defined]


def test_firstboot_rerun_tags_and_check(env: dict[str, Path]) -> None:
    rc = cli.firstboot_main(["--rerun", "F45", "--rerun", "f50,F55", "--check"], prepare=_prepare_ok)
    assert rc == 0
    argv = _call(env)["argv"]
    assert argv[argv.index("--tags") + 1] == "F45,F50,F55"
    assert "--check" in argv and "--diff" in argv
    assert _call(env)["env"]["BP_CHECK_MODE"] == "1"
    assert not (env["var"] / "state/F00.json").exists()  # --check records nothing


def test_firstboot_rerun_python_steps_only_skips_ansible(env: dict[str, Path]) -> None:
    assert cli.firstboot_main(["--rerun", "F05"], prepare=_prepare_ok) == 0
    assert not env["out"].exists()


def test_firstboot_unknown_step_is_usage_error(env: dict[str, Path]) -> None:
    assert cli.firstboot_main(["--rerun", "F99"], prepare=_prepare_ok) == 3
    with pytest.raises(SystemExit) as exc:
        cli.firstboot_main(["--nope"], prepare=_prepare_ok)
    assert exc.value.code == 3


@pytest.mark.parametrize(
    ("mode", "expected"),
    [("fail45", 4), ("fail8", 8), ("weird", 4), ("nostate", 4)],
)
def test_firstboot_exit_code_translation(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], mode: str, expected: int
) -> None:
    monkeypatch.setenv("FAKE_MODE", mode)
    assert cli.firstboot_main([], prepare=_prepare_ok) == expected
    report = _json(env["var"] / "report.json")
    assert report["exit_code"] == expected and report["result"] == "failed"
    err = capsys.readouterr().err
    assert f"종료 코드 {expected}" in err and "다음 할 일" in err
    if mode == "fail45":
        assert "[F45 x] 실패" in err and "mariadb 실패" in err


def test_ansible_rc_not_passed_through(env: dict[str, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_MODE", "fail45")  # ansible exits 2, but 2 means validation failure for us
    assert cli.firstboot_main([], prepare=_prepare_ok) == 4


def test_firstboot_missing_ansible(env: dict[str, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BP_ANSIBLE_PLAYBOOK", str(env["etc"] / "nothing"))
    assert cli.firstboot_main([], prepare=_prepare_ok) == 4


def test_firstboot_python_failures(env: dict[str, Path]) -> None:
    assert cli.firstboot_main([], prepare=_prepare_fail(2, "F05")) == 2
    assert not env["out"].exists()  # ansible never ran
    f05 = _json(env["var"] / "state/F05.json")
    assert f05["status"] == "failed" and f05["error"]["exit_code"] == 2
    assert f05["error"]["message"] == "입력이 없습니다." and f05["error"]["hint"] == "seed ISO를 연결하세요."
    assert _json(env["var"] / "state/F00.json")["status"] == "done"
    report = _json(env["var"] / "report.json")
    assert report["exit_code"] == 2 and report["failed_step"] == "F05" and report["phase"] == "firstboot"

    assert cli.firstboot_main([], prepare=_prepare_fail(3)) == 3
    assert _json(env["var"] / "state/F00.json")["status"] == "failed"


def test_rerun_reuses_saved_inputs_when_seed_is_gone(env: dict[str, Path]) -> None:
    assert cli.firstboot_main(["--rerun", "F45"], prepare=_prepare_fail(3)) == 0
    assert env["out"].exists()
    env["out"].unlink()
    (env["etc"] / "inventory.yml").unlink()
    assert cli.firstboot_main(["--rerun", "F45"], prepare=_prepare_fail(3)) == 3  # nothing saved: fail


def test_lock_returns_5_and_touches_nothing(env: dict[str, Path]) -> None:
    holder = runner_mod.Lock(env["lock"])
    assert holder.acquire()
    try:
        assert cli.firstboot_main([], prepare=_prepare_ok) == 5
        assert cli.cluster_join_main([]) == 5
        assert not env["out"].exists() and not (env["var"] / "state").exists()
    finally:
        holder.release()
    assert cli.firstboot_main([], prepare=_prepare_ok) == 0  # released


def test_lock_between_processes(env: dict[str, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_MODE", "slow")
    monkeypatch.setenv("FAKE_SLEEP", "5")
    code = "from bpdeploy import cli; raise SystemExit(cli.cluster_join_main([]))"
    proc = subprocess.Popen([sys.executable, "-c", code], cwd=str(ROOT), env=dict(os.environ))  # noqa: S603
    try:
        for _ in range(100):
            if env["out"].exists():
                break
            time.sleep(0.1)
        assert cli.cluster_join_main([]) == 5
    finally:
        proc.wait(timeout=30)
    assert proc.returncode == 0


def test_cluster_join_default_from_confirm_local(env: dict[str, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    def tags() -> list[str]:
        argv = _call(env)["argv"]
        return argv[argv.index("--tags") + 1].split(",")

    assert cli.cluster_join_main([]) == 0
    argv = _call(env)["argv"]
    assert argv[2].endswith("playbooks/cluster-join.yml") and "-c" not in argv
    assert tags() == ["J00", "J10", "J15", "J20", "J30", "J40", "J50", "J60", "J70"]
    assert _call(env)["env"]["ANSIBLE_LOG_PATH"] == str(env["log"] / "join.log")

    assert cli.cluster_join_main(["--from", "J20", "--force", "J10"]) == 0
    assert tags() == ["J20", "J30", "J40", "J50", "J60", "J70"]
    argv = _call(env)["argv"]
    assert json.loads(argv[argv.index("-e") + 1])["bp_force"] == ["J10"]

    for done in (env["var"] / "state").glob("J*.json"):  # --local skips ansible once J90 is done (D-50)
        done.unlink()
    assert cli.cluster_join_main(["--local"]) == 0
    assert tags() == ["J20", "J40", "J50", "J60", "J70"] and "-c" in _call(env)["argv"]
    assert "bp_confirm_hc" not in json.loads(_call(env)["argv"][_call(env)["argv"].index("-e") + 1])

    assert cli.cluster_join_main(["--cluster", "east"]) == 0
    argv = _call(env)["argv"]
    assert argv[argv.index("--limit") + 1] == "cluster_east"
    assert "bp_cluster_name" not in json.loads(argv[argv.index("-e") + 1])

    # --confirm hc needs J70 to have stopped first
    assert cli.cluster_join_main(["--confirm", "hc"]) == 4
    (env["var"] / "state" / "J90.json").unlink()
    monkeypatch.setenv("FAKE_MODE", "waiting")
    assert cli.cluster_join_main(["--local"]) == 7
    monkeypatch.delenv("FAKE_MODE")
    # D-50: J70 already waiting -> no ansible run, exit 7
    Path(os.environ["FAKE_OUT"]).unlink()
    assert cli.cluster_join_main(["--local"]) == 7
    assert not Path(os.environ["FAKE_OUT"]).exists()
    j70 = env["var"] / "state" / "J70.json"
    for old in (j70, env["var"] / "report.json"):  # files of an earlier run
        os.utime(old, (time.time() - 60, time.time() - 60))
    assert cli.cluster_join_main(["--confirm", "hc"]) == 0
    assert tags() == ["J80", "J90"]
    argv = _call(env)["argv"]
    assert "bp_confirm_hc" not in json.loads(argv[argv.index("-e") + 1])


def test_cluster_join_waiting_operator_is_7_and_report(env: dict[str, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_MODE", "waiting")
    assert cli.cluster_join_main([]) == 7
    report = _json(env["var"] / "report.json")
    assert report["exit_code"] == 7 and report["result"] == "waiting_operator" and report["phase"] == "cluster-join"


def test_cluster_join_peer_failure_6(env: dict[str, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_MODE", "fail6")
    assert cli.cluster_join_main([]) == 6


def test_cluster_join_usage_errors(env: dict[str, Path]) -> None:
    assert cli.cluster_join_main(["--from", "J20", "--confirm", "hc"]) == 3
    assert cli.cluster_join_main(["--local", "--from", "J80"]) == 3
    assert cli.cluster_join_main(["--from", "F20"]) == 3
    assert cli.cluster_join_main(["--confirm", "x"]) == 3
    (env["etc"] / "inventory.yml").unlink()
    assert cli.cluster_join_main([]) == 3


def test_stale_state_from_earlier_run_is_ignored(env: dict[str, Path]) -> None:
    state = env["var"] / "state"
    state.mkdir(parents=True)
    old = state / "F45.json"
    old.write_text(
        json.dumps(
            {
                "step": "F45",
                "playbook": "firstboot",
                "status": "failed",
                "error": {"exit_code": 8, "message": "m", "hint": "h"},
            }
        )
    )
    past = time.time() - 3600
    os.utime(old, (past, past))
    assert cli.firstboot_main([], prepare=_prepare_ok) == 0


def test_python_files_are_not_secret_bearing(env: dict[str, Path]) -> None:
    cli.firstboot_main([], prepare=_prepare_fail(2, "F05"))
    for path in (env["var"]).rglob("*.json"):
        assert "password" not in path.read_text().lower()


# ---------------------------------------------------------------- bp-status


def _status(env: dict[str, Path], capsys: pytest.CaptureFixture[str], *flags: str) -> Any:
    assert cli.status_main(list(flags)) == 0
    out = capsys.readouterr().out
    return json.loads(out) if "--json" in flags else out


def test_status_not_started(env: dict[str, Path], capsys: pytest.CaptureFixture[str]) -> None:
    doc = _status(env, capsys, "--json")
    assert doc == {
        "schema_version": 1,
        "node_name": None,
        "site_fingerprint": None,
        "phase": None,
        "overall": "not_started",
        "current_step": None,
        "steps": {},
        "exit_code": None,
        "report": None,
    }


def test_status_json_shape_running_failed_done(env: dict[str, Path], capsys: pytest.CaptureFixture[str]) -> None:
    (env["etc"] / "node.env").write_text("NODE_NAME=bp-db1\n")
    (env["etc"] / "group_vars").mkdir()
    (env["etc"] / "group_vars" / "all.yml").write_text("bp_site_fingerprint: 3fa91c0d\n")
    state = env["var"] / "state"
    state.mkdir(parents=True)

    def put(step: str, status: str, **extra: Any) -> None:
        doc = {
            "schema_version": 1,
            "step": step,
            "name": "n",
            "playbook": "firstboot",
            "status": status,
            "duration_s": 1.5,
            "changed": 0,
            "attempts": 1,
            **extra,
        }
        (state / f"{step}.json").write_text(json.dumps(doc))
        time.sleep(0.01)

    put("F00", "done")
    put("F05", "done")
    put("F45", "running")
    doc = _status(env, capsys, "--json")
    assert set(doc) == {
        "schema_version",
        "node_name",
        "site_fingerprint",
        "phase",
        "overall",
        "current_step",
        "steps",
        "exit_code",
        "report",
    }
    assert doc["node_name"] == "bp-db1" and doc["site_fingerprint"] == "3fa91c0d"
    assert doc["phase"] == "firstboot" and doc["overall"] == "running" and doc["current_step"] == "F45"
    assert doc["steps"] == {"F00": "done", "F05": "done", "F45": "running"} and doc["exit_code"] is None

    put("F45", "failed", error={"exit_code": 4, "message": "m", "hint": "h"})
    doc = _status(env, capsys, "--json")
    assert doc["overall"] == "failed" and doc["exit_code"] == 4 and doc["current_step"] is None
    text = _status(env, capsys)
    assert "실패" in text and "bp-db1" in text and "다음 할 일: h" in text

    put("F45", "done")
    put("F90", "done")
    report = {
        "schema_version": 1,
        "phase": "firstboot",
        "result": "success",
        "exit_code": 0,
        "node_name": "bp-db1",
        "site_fingerprint": "3fa91c0d",
        "log": "/var/log/bp-deploy/firstboot.log",
        "next_action": None,
    }
    (env["var"] / "report.json").write_text(json.dumps(report))
    doc = _status(env, capsys, "--json")
    assert doc["overall"] == "done" and doc["exit_code"] == 0 and doc["report"] == report

    put("J40", "running", playbook="cluster-join")
    doc = _status(env, capsys, "--json")
    assert doc["phase"] == "cluster-join" and doc["steps"] == {"J40": "running"} and doc["report"] == report


def test_status_waiting_operator(env: dict[str, Path], capsys: pytest.CaptureFixture[str]) -> None:
    state = env["var"] / "state"
    state.mkdir(parents=True)
    (state / "J70.json").write_text(
        json.dumps({"step": "J70", "playbook": "cluster-join", "status": "waiting_operator"})
    )
    doc = _status(env, capsys, "--json")
    assert doc["overall"] == "waiting_operator" and doc["exit_code"] == 7


def test_bin_scripts_exist_and_run(env: dict[str, Path]) -> None:
    for name in ("bp-firstboot", "bp-cluster-join", "bp-status"):
        assert os.access(ROOT / "bin" / name, os.X_OK)
    proc = subprocess.run(  # noqa: S603
        [sys.executable, str(ROOT / "bin" / "bp-status"), "--json"], capture_output=True, text=True, check=False
    )
    assert proc.returncode == 0 and json.loads(proc.stdout)["overall"] == "not_started"


def test_systemd_units() -> None:
    fb = (ROOT / "systemd" / "bp-firstboot.service").read_text()
    assert "ExecStart=/opt/bp-deploy/bin/bp-firstboot" in fb and "Type=oneshot" in fb
    assert "ConditionPathExists" not in fb  # a failed run must resume after reboot (F90 disables the unit)
    join = (ROOT / "systemd" / "bp-cluster-join-local.service").read_text()
    assert "Type=oneshot" in join
    assert "After=network-online.target bp-firstboot.service" in join
    assert "ConditionPathExists=!/var/lib/bp-deploy/state/J90.json" in join
    assert "ExecStart=/opt/bp-deploy/bin/bp-cluster-join --local" in join
    assert "SuccessExitStatus=7" in join


def test_paths_default_root_is_install_dir() -> None:
    assert Paths().root == ROOT


def test_cluster_join_local_done_skips_ansible(env: dict[str, Path]) -> None:
    state = env["var"] / "state"
    state.mkdir(parents=True, exist_ok=True)
    (state / "J90.json").write_text(json.dumps({"step": "J90", "playbook": "cluster-join", "status": "done"}))
    assert cli.cluster_join_main(["--local"]) == 0
    assert not Path(os.environ["FAKE_OUT"]).exists()


def test_cluster_join_local_from_and_confirm(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def tags() -> list[str]:
        argv = _call(env)["argv"]
        return argv[argv.index("--tags") + 1].split(",")

    state = env["var"] / "state"
    state.mkdir(parents=True, exist_ok=True)
    waiting = {"step": "J70", "playbook": "cluster-join", "status": "waiting_operator"}
    (state / "J70.json").write_text(json.dumps(waiting))
    # the guard prints a hint and skips ansible
    assert cli.cluster_join_main(["--local"]) == 7
    assert "bp-cluster-join --local --confirm hc" in capsys.readouterr().err
    assert not Path(os.environ["FAKE_OUT"]).exists()
    # explicit --from retries even while J70 waits; J30 is not local, so it starts at J40
    assert cli.cluster_join_main(["--local", "--from", "J30"]) == 7  # ran; J70 still waits
    assert tags() == ["J40", "J50", "J60", "J70"] and "-c" in _call(env)["argv"]
    assert cli.cluster_join_main(["--local", "--from", "j60"]) == 7
    assert tags() == ["J60", "J70"]
    # --local --confirm hc runs J80, J90 once J70 is waiting
    for old in (state / "J70.json", env["var"] / "report.json"):  # files of an earlier run
        os.utime(old, (time.time() - 60, time.time() - 60))
    assert cli.cluster_join_main(["--local", "--confirm", "hc"]) == 0
    assert tags() == ["J80", "J90"] and "-c" in _call(env)["argv"]
    # J90 done -> exit 0 with a notice
    (state / "J90.json").write_text(json.dumps({"step": "J90", "playbook": "cluster-join", "status": "done"}))
    assert cli.cluster_join_main(["--local"]) == 0
    assert "J90" in capsys.readouterr().err
