"""cluster-join.yml (J00-J90) tested without a real cluster.

Real MariaDB, MongoDB, Redis and nginx are not available here, so only what a laptop can run is run for real: the
playbook syntax, J00 against fake nodes (stubbed chronyc/getent, an unreachable node), J40 key generation and
installation, J70 checklist and the stop for the operator, J90 cluster-release.json, and "skipped" states in single
mode. The rest is in docs/lab-tests.md (lab only).
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest
import yaml

pytest.importorskip("ansible.plugins.callback")  # not the repo directory ansible/
pytestmark = pytest.mark.skipif(shutil.which("ansible-playbook") is None, reason="ansible-playbook is not installed")

from .ansible_helpers import ALL_SECRETS, ROOT, Env  # noqa: E402

CATALOG = ROOT / "catalog"


def _stub(path: Path, body: str) -> str:
    path.write_text("#!/bin/sh\n" + body + "\n", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return str(path)


@pytest.fixture()
def env(tmp_path: Path) -> Env:
    return Env(tmp_path)


def base_vars(env: Env, **extra) -> dict:
    """Variables the inventory contract gives every host (docs/contracts/inventory.md), reduced to what J* uses."""
    doc = {
        "bp_mode": "single",
        "bp_version": "5.1.0",
        "bp_site_name": "acme-seoul",
        "bp_cluster_name": "default",
        "bp_site_fingerprint": "3fa91c0d",
        "bp_public_hostname": "cc.example.com",
        "bp_catalog_dir": str(CATALOG),
        "bp_hosts": [{"name": "n1", "ip": "10.0.0.11", "prefix": 24, "gateway": "10.0.0.1"}],
        "bp_config_servers": ["n1"],
        "bp_web_hosts": ["n1"],
        "bp_users_auth_hosts": ["n1"],
        "bp_config_db": {"master": "n1", "slave": None},
        "bp_reporting_db": None,
        "bp_mongo": {"replset": "rs0", "members": ["n1"], "arbiter": None},
        "bp_redis": {"master_name": "mymaster", "master": "n1", "replica": None, "sentinels": ["n1"]},
        "bp_vip": None,
        "bp_options": {"mongo_auth": False},
        "bp_roles": ["base"],
        "bp_components": ["RTP Processor", "Router"],
        "bp_ip": "10.0.0.11",
    }
    doc.update(extra)
    return doc


def single_inventory(env: Env, **extra) -> dict:
    groups = {name: {"hosts": {"n1": {}}} for name in ("config_servers", "web", "rtp", "users_auth", "mongo_members")}
    groups["bp_self"] = {"hosts": {"n1": {"ansible_connection": "local"}}}
    return {
        "all": {
            "children": groups | {"vrrp": {"hosts": {}}, "elastic": {"hosts": {}}},
            "vars": base_vars(env, **extra),
        }
    }


# ---------------------------------------------------------------------------------------- syntax


def test_syntax_check(env: Env) -> None:
    proc = env.run_cluster_join(single_inventory(env), "--syntax-check")
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_single_mode_skips_replication_steps(env: Env) -> None:
    """J00, J10, J15 and J30 do nothing in single mode: their states are `skipped` (state.md)."""
    proc = env.run_cluster_join(
        single_inventory(env), "--tags", "J00,J10,J15,J30", extra_env={"BP_VAR_DIR": str(env.var)}
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    for step in ("J00", "J10", "J15", "J30"):
        assert env.state(step)["status"] == "skipped", step
    assert env.report()["exit_code"] == 0


# ---------------------------------------------------------------------------------------- J00


def j00_inventory(
    env: Env, tmp: Path, *, f90: str | None = "done", fingerprint: str = "3fa91c0d", version: str = "5.1.0"
):
    """One local node n1 (ready or not, as asked) and a controller anchor."""
    node_etc = tmp / "node-etc"
    node_var = tmp / "node-var" / "state"
    (node_etc / "group_vars").mkdir(parents=True)
    node_var.mkdir(parents=True)
    if f90 is not None:
        (node_var / "F90.json").write_text(json.dumps({"step": "F90", "status": f90}), encoding="utf-8")
    (node_etc / "group_vars" / "all.yml").write_text(f"bp_site_fingerprint: {fingerprint}\n", encoding="utf-8")
    release = tmp / "image-release"
    release.write_text(json.dumps({"bp_version": version}), encoding="utf-8")
    chronyc = _stub(tmp / "chronyc", "echo 'A,B,2,1.0,0.000012,0.0,0.0,0.0,0.0,0.0,0.0,0.0,64.0,Normal'")
    getent = _stub(tmp / "getent", "echo '10.0.0.11 n1'")
    inv = single_inventory(
        env,
        bp_mode="ha",
        bp_join_preflight_state_dir=str(node_var),
        bp_join_preflight_node_etc_dir=str(node_etc),
        bp_join_preflight_image_release_file=str(release),
        bp_join_preflight_chronyc=chronyc,
        bp_join_preflight_getent=getent,
        bp_join_preflight_wait_retries=2,
        bp_join_preflight_wait_delay=1,
        bp_join_preflight_chrony_retries=2,
        bp_join_preflight_chrony_delay=1,
    )
    return inv


def test_j00_passes_for_a_ready_node(env: Env, tmp_path: Path) -> None:
    proc = env.run_cluster_join(j00_inventory(env, tmp_path), "--tags", "J00")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert env.state("J00")["status"] == "done"
    assert env.report()["exit_code"] == 0


@pytest.mark.parametrize(
    ("kwargs", "needle"),
    [
        ({"f90": None}, "first-boot(F90)가 끝나지 않았습니다"),
        ({"f90": "running"}, "first-boot(F90)가 끝나지 않았습니다"),
        ({"fingerprint": "deadbeef"}, "사이트 지문(V-23)이 다릅니다"),
        ({"version": "4.9.9"}, "BP 버전이 다릅니다"),
    ],
)
def test_j00_stops_with_exit_code_6(env: Env, tmp_path: Path, kwargs: dict, needle: str) -> None:
    proc = env.run_cluster_join(j00_inventory(env, tmp_path, **kwargs), "--tags", "J00")
    assert proc.returncode != 0
    err = env.state("J00")["error"]
    assert err["exit_code"] == 6
    assert "n1" in err["message"]
    assert needle in err["message"]
    report = env.report()
    assert report["exit_code"] == 6
    assert report["failed_step"] == "J00"


def test_j00_reports_an_unreachable_node(env: Env, tmp_path: Path) -> None:
    inv = j00_inventory(env, tmp_path)
    # a second node that nobody listens on: SSH to a closed port is "unreachable"
    inv["all"]["children"]["bp_self"]["hosts"]["down1"] = {
        "ansible_connection": "ssh",
        "ansible_host": "127.0.0.1",
        "ansible_port": 1,
    }
    # no ssh client in the test container: a stub that fails like "connection refused" (exit code 255)
    stub_dir = tmp_path / "bin"
    stub_dir.mkdir()
    _stub(stub_dir / "ssh", "echo 'ssh: connect to host 127.0.0.1 port 1: Connection refused' >&2\nexit 255")
    proc = env.run_cluster_join(inv, "--tags", "J00", extra_env={"PATH": f"{stub_dir}:{os.environ['PATH']}"})
    assert proc.returncode != 0, proc.stdout
    err = env.state("J00")["error"]
    assert err["exit_code"] == 6
    assert "down1" in err["message"]
    assert "SSH 접속이 되지 않습니다" in err["message"]


# ---------------------------------------------------------------------------------------- J40


def j40_extra(tmp: Path) -> dict:
    return {
        "bp_roles": ["base"],
        "bp_join_users_auth_generated_dir": str(tmp / "generated"),
        "bp_join_users_auth_server_pem": str(tmp / "server.pem"),
        "bp_join_users_auth_key_dir": str(tmp),
        "bp_join_users_auth_owner": "root",
        "bp_join_users_auth_group": "root",
        "bp_join_users_auth_rsa_bits": 2048,
    }


@pytest.mark.skipif(shutil.which("openssl") is None, reason="openssl is not installed")
def test_j40_makes_one_certificate_for_every_node_and_is_idempotent(env: Env, tmp_path: Path) -> None:
    # the passphrase path: ansible-secrets.yml has no server.pem and no Users Auth keys
    inv = single_inventory(env, **j40_extra(tmp_path))
    (env.etc / "ansible-secrets.yml").write_text(
        "bp_secrets:\n  tls: {server_pem: ''}\n  users_auth: {private_key_pem: '', public_key_pem: ''}\n",
        encoding="utf-8",
    )
    first = env.run_cluster_join(inv, "--tags", "J40")
    assert first.returncode == 0, first.stdout + first.stderr
    assert env.state("J40")["changed"] >= 2
    pem = (tmp_path / "server.pem").read_text(encoding="utf-8")
    assert "BEGIN PRIVATE KEY" in pem
    assert "BEGIN CERTIFICATE" in pem
    assert pem.index("PRIVATE KEY") < pem.index("CERTIFICATE")  # key first (inventory.md section 5)
    assert oct((tmp_path / "server.pem").stat().st_mode & 0o777) == "0o600"
    # generated private key is kept private
    assert oct((tmp_path / "generated" / "server-1-key.pem").stat().st_mode & 0o777) == "0o600"
    # the key text never reaches the callback outputs
    key_line = [ln for ln in pem.splitlines() if ln and not ln.startswith("-----")][0]
    blob = env.all_output_files() + first.stdout + first.stderr
    assert key_line not in blob

    second = env.run_cluster_join(inv, "--tags", "J40")
    assert second.returncode == 0, second.stdout + second.stderr
    assert env.state("J40")["changed"] == 0
    assert (tmp_path / "server.pem").read_text(encoding="utf-8") == pem


def test_j40_keeps_certificates_that_come_from_the_secrets(env: Env, tmp_path: Path) -> None:
    inv = single_inventory(env, **j40_extra(tmp_path))
    proc = env.run_cluster_join(
        inv, "--tags", "J40"
    )  # the default test secrets carry a server.pem and no Users Auth keys
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert not (tmp_path / "server.pem").exists()  # F40 wrote it already; J40 must not replace it


# ---------------------------------------------------------------------------------------- J70, J90


def j70_extra(env: Env) -> dict:
    return {
        "bp_join_hc_checklist_var_dir": str(env.var),
        "bp_join_finalize_release_file": str(env.base / "cluster-release.json"),
        "bp_join_finalize_image_release_file": str(env.release),
        "bp_join_finalize_joined_marker": str(env.base / "markers" / "cluster-joined"),
    }


def test_j70_writes_the_checklist_and_waits_for_the_operator(env: Env) -> None:
    inv = single_inventory(env, **j70_extra(env))
    proc = env.run_cluster_join(inv, "--tags", "J70,J80,J90")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert env.state("J70")["status"] == "waiting_operator"
    assert not env.has_state("J80")
    assert not env.has_state("J90")  # J90.json must not exist before J90 really starts (state.md)
    report = env.report()
    assert report["exit_code"] == 7
    assert report["result"] == "waiting_operator"
    assert "bp-cluster-join --confirm hc" in report["next_action"]
    text = (env.var / "hc-checklist.md").read_text(encoding="utf-8")
    assert "### n1 (10.0.0.11)" in text
    assert "Add host (Internal host name = `n1`)" in text
    assert "RTP Processor" in text
    assert '{"use_new_authentication": true}' in text
    assert "Redis" in text


def test_j90_records_the_release_once(env: Env) -> None:
    inv = single_inventory(env, **j70_extra(env))
    first = env.run_cluster_join(inv, "--tags", "J90")
    assert first.returncode == 0, first.stdout + first.stderr
    release = json.loads((env.base / "cluster-release.json").read_text(encoding="utf-8"))
    assert release["bp_version"] == "5.1.0"
    assert release["image_name"] == "bp-5.1.0-ol9.6-b03"
    assert release["image_build"] == "b03"
    assert release["cluster_name"] == "default"
    assert release["recorded_by"] == "cluster-join"
    assert len(release["history"]) == 1
    assert env.state("J90")["status"] == "done"
    assert (env.base / "markers" / "cluster-joined").exists()  # add-node refuses nodes with this marker
    second = env.run_cluster_join(inv, "--tags", "J90")
    assert second.returncode == 0
    assert env.state("J90")["changed"] == 0  # same release: file untouched
    # a new image of the same cluster appends to the history
    env.release.write_text(
        json.dumps({"bp_version": "5.1.0", "image_name": "bp-5.1.0-ol9.6-b04", "build": "b04"}), encoding="utf-8"
    )
    third = env.run_cluster_join(inv, "--tags", "J90")
    assert third.returncode == 0
    release = json.loads((env.base / "cluster-release.json").read_text(encoding="utf-8"))
    assert release["image_name"] == "bp-5.1.0-ol9.6-b04"
    assert len(release["history"]) == 2


def test_j70_does_not_stop_again_after_the_cluster_join_finished(env: Env) -> None:
    inv = single_inventory(env, **j70_extra(env))
    assert env.run_cluster_join(inv, "--tags", "J90").returncode == 0
    (env.var / "state" / "J90.json").write_text(json.dumps({"step": "J90", "status": "done"}), encoding="utf-8")
    proc = env.run_cluster_join(inv, "--tags", "J70")  # J80 would need a real MongoDB
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert env.state("J70")["status"] == "done"
    assert env.report()["exit_code"] == 0


def test_no_secret_reaches_any_output_of_the_playbook(env: Env) -> None:
    inv = single_inventory(env, **j70_extra(env))
    proc = env.run_cluster_join(inv, "--tags", "J70,J90", "-vv")
    blob = env.all_output_files() + proc.stdout + proc.stderr
    for secret in ALL_SECRETS:
        assert secret not in blob


def test_environment_is_not_polluted(env: Env) -> None:
    assert "BP_PHASE" not in env.environ()
    assert os.environ.get("BP_VAR_DIR") != str(env.var)


# ---------------------------------------------------------------------------------------- J30


def j30_setup(env: Env, tmp: Path, *, flags: str = "master", info: str = "role:master\nconnected_slaves:1") -> dict:
    log = tmp / "redis-cli.log"
    stub = _stub(
        tmp / "redis-cli",
        f"""echo "args: $*" >> {log}
echo "auth: $REDISCLI_AUTH" >> {log}
case "$*" in
  *INFO*) printf '%s\\n' '# Replication' {" ".join(repr(x) for x in info.splitlines())} ;;
  *SENTINEL*) printf '%s\\n' name mymaster flags {flags} num-other-sentinels 0 quorum 1 ;;
esac""",
    )
    (env.etc / "ansible-secrets.yml").write_text(
        "bp_secrets:\n  redis: {admin_username: bpadmin, admin_password: Zq7-fake-redis-password-0002}\n",
        encoding="utf-8",
    )
    return single_inventory(
        env,
        bp_mode="ha",
        bp_join_redis_ha_cli=stub,
        bp_redis={"master_name": "mymaster", "master": "n1", "replica": "n2", "sentinels": ["n1"]},
    )


def test_j30_accepts_a_healthy_redis_and_keeps_the_password_off_the_command_line(env: Env, tmp_path: Path) -> None:
    proc = env.run_cluster_join(j30_setup(env, tmp_path), "--tags", "J30", "-vv")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert env.state("J30")["status"] == "done"
    calls = (tmp_path / "redis-cli.log").read_text(encoding="utf-8")
    assert "args: --user bpadmin" in calls
    assert "Zq7-fake-redis-password-0002" not in calls.replace("auth: Zq7-fake-redis-password-0002", "")  # only via env
    assert "auth: Zq7-fake-redis-password-0002" in calls
    assert "Zq7-fake-redis-password-0002" not in env.all_output_files() + proc.stdout + proc.stderr


@pytest.mark.parametrize(
    ("kwargs", "needle"),
    [
        ({"flags": "master,s_down"}, "Sentinel n1"),
        ({"info": "role:slave\nconnected_slaves:0"}, "Redis master n1"),
        ({"info": "role:master\nconnected_slaves:0"}, "Redis master n1"),
    ],
)
def test_j30_stops_when_redis_is_not_healthy(env: Env, tmp_path: Path, kwargs: dict, needle: str) -> None:
    proc = env.run_cluster_join(j30_setup(env, tmp_path, **kwargs), "--tags", "J30")
    assert proc.returncode != 0
    err = env.state("J30")["error"]
    assert err["exit_code"] == 4
    assert needle in err["message"]
    assert "J30" in err["hint"]


# ---------------------------------------------------------------------------------------- J20 single (D-42)


def test_j20_single_lists_the_initiate_task_and_has_one_member_without_arbiter(env: Env) -> None:
    """single --local runs J20: one member, no arbiter, empty add-loop, port from the catalog."""
    proc = env.run_cluster_join(single_inventory(env), "--tags", "J20", "--list-tasks")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "Initiate the replica set with the first member" in proc.stdout

    defaults = ROOT / "ansible" / "roles" / "bp_join_mongo_rs" / "defaults" / "main.yml"
    play = (
        "---\n- hosts: bp_self\n  gather_facts: false\n  vars_files: [" + str(defaults) + "]\n  tasks:\n"
        "    - ansible.builtin.assert:\n        that:\n"
        "          - bp_join_mongo_rs_port | int == 27017\n"
        "          - bp_join_mongo_rs_members == ['n1:27017']\n"
        "          - bp_join_mongo_rs_arbiter == ''\n"
        "          - bp_join_mongo_rs_expected | int == 1\n"
        "          - (range(1, bp_join_mongo_rs_members | length) | list) == []\n"
    )
    inv = env.work / "inv-j20.yml"
    inv.write_text(yaml.safe_dump(single_inventory(env)), encoding="utf-8")
    pb = env.work / "j20-check.yml"
    pb.write_text(play, encoding="utf-8")
    run = subprocess.run(  # noqa: S603
        ["ansible-playbook", "-i", str(inv), str(pb)],  # noqa: S607
        env=env.environ(),
        cwd=str(env.work),
        capture_output=True,
        text=True,
        check=False,
    )
    assert run.returncode == 0, run.stdout + run.stderr


def test_catalog_derived_defaults() -> None:
    """L1/L2: socket, key directory and ports come from the catalog, not from literals in the roles."""
    roles = ROOT / "ansible" / "roles"
    for name in ("bp_join_config_db_repl", "bp_join_reporting_db_repl"):
        text = (roles / name / "defaults" / "main.yml").read_text(encoding="utf-8")
        assert "data_paths.mysql" in text, name
    assert "dirname" in (roles / "bp_join_users_auth" / "defaults" / "main.yml").read_text(encoding="utf-8")
    assert "27017" not in (roles / "bp_join_post_verify" / "tasks" / "main.yml").read_text(encoding="utf-8")


def test_j90_keeps_the_history_written_by_record_release(env: Env) -> None:
    """record-release (bpdeploy) and J90 share one plain JSON file (state.md section 4): J90 appends, never rewrites."""
    inv = single_inventory(env, **j70_extra(env))
    path = env.base / "cluster-release.json"
    old = {
        "schema_version": 1,
        "cluster_name": "default",
        "site_name": "acme-seoul",
        "bp_version": "5.0.0",
        "image_name": "bp-5.0.0-ol9.6-b01",
        "image_build": "b01",
        "os_release": "9.6",
        "recorded_at": "2026-01-01T00:00:00+09:00",
        "recorded_by": "record-release",
        "history": [{"bp_version": "5.0.0", "image_name": "x", "recorded_at": "t", "recorded_by": "record-release"}],
    }
    path.write_text(json.dumps(old), encoding="utf-8")
    proc = env.run_cluster_join(inv, "--tags", "J90")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    new = json.loads(path.read_text(encoding="utf-8"))
    assert new["bp_version"] == "5.1.0"
    assert new["recorded_by"] == "cluster-join"
    assert [h["recorded_by"] for h in new["history"]] == ["record-release", "cluster-join"]
