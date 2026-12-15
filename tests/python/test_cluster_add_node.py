"""add-node.yml (design "운영 중 서버 추가 (증설)", T-16, V-27, V-32) against fake nodes.

All three servers are "local" nodes of the test machine, so the files they would write on different servers land in one
temp directory. What the real servers do (sp_servers.sh, H&C Running) is in docs/lab-tests.md.
"""

from __future__ import annotations

import json
import shutil
import stat
import subprocess
from pathlib import Path

import pytest
import yaml

pytest.importorskip("ansible.plugins.callback")
pytestmark = pytest.mark.skipif(shutil.which("ansible-playbook") is None, reason="ansible-playbook is not installed")

from .ansible_helpers import ROOT, Env  # noqa: E402

PLAYBOOK = ROOT / "ansible" / "playbooks" / "add-node.yml"
NAMES = ["n1", "n2", "n3"]  # n1 controller, n2 existing, n3 new
HOSTS = [{"name": n, "ip": f"10.0.0.1{i}", "prefix": 24, "gateway": "10.0.0.1"} for i, n in enumerate(NAMES, start=1)]


def _stub(path: Path, body: str) -> str:
    path.write_text("#!/bin/sh\n" + body + "\n", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return str(path)


@pytest.fixture()
def env(tmp_path: Path) -> Env:
    return Env(tmp_path)


class Bench:
    """Fake cluster of three servers plus the files the playbook reads and writes."""

    def __init__(self, env: Env, tmp: Path, *, new_roles: list[str] | None = None) -> None:
        self.env = env
        self.tmp = tmp
        self.hosts_file = tmp / "hosts"
        self.rules_file = tmp / "iptables"
        self.marker = tmp / "markers" / "add-node-restarted"
        self.sp_log = tmp / "sp_servers.log"
        self.release_file = tmp / "cluster-release.json"
        self.release_file.write_text(
            json.dumps({"bp_version": "5.1.0", "image_name": "bp-5.1.0-ol9.6-b03", "image_build": "b03"}),
            encoding="utf-8",
        )
        node_var = tmp / "node-var" / "state"
        node_etc = tmp / "node-etc" / "group_vars"
        node_var.mkdir(parents=True)
        node_etc.mkdir(parents=True)
        (node_var / "F90.json").write_text(json.dumps({"step": "F90", "status": "done"}), encoding="utf-8")
        (node_etc / "all.yml").write_text("bp_site_fingerprint: 3fa91c0d\n", encoding="utf-8")
        self.sp = _stub(tmp / "sp_servers.sh", f'echo "$*" >> {self.sp_log}')
        chronyc = _stub(tmp / "chronyc", "echo 'A,B,2,1.0,0.000012,0.0,0.0,0.0,0.0,0.0,0.0,0.0,64.0,Normal'")
        getent = _stub(tmp / "getent", "\n".join(f"echo '{h['ip']} {h['name']}'" for h in HOSTS))
        roles = ["base", "rtp"]
        self.node_vars = {
            "bp_roles": ["base", "rtp"],
            "bp_components": ["RTP Processor"],
            "bp_cluster_cidr": "10.0.0.0/24",
            "bp_domain": None,
        }
        self.new_roles = new_roles or roles
        self.vars = {
            "bp_mode": "ha",
            "bp_version": "5.1.0",
            "bp_site_name": "acme-seoul",
            "bp_cluster_name": "default",
            "bp_site_fingerprint": "3fa91c0d",
            "bp_public_hostname": "cc.example.com",
            "bp_catalog_dir": str(ROOT / "catalog"),
            "bp_hosts": HOSTS,
            "bp_config_servers": ["n1"],
            "bp_web_hosts": ["n1"],
            "bp_users_auth_hosts": ["n1"],
            "bp_redis": {"master_name": "mymaster", "master": "n1", "replica": None, "sentinels": ["n1"]},
            "bp_vip": None,
            "bp_options": {
                "mongo_auth": False,
                "monit": False,
                "snmp_source": None,
                "influxdb": False,
                "sip_alt_port": False,
            },
            "bp_join_preflight_state_dir": str(node_var),
            "bp_join_preflight_node_etc_dir": str(tmp / "node-etc"),
            "bp_join_preflight_image_release_file": str(env.release),
            "bp_join_preflight_chronyc": chronyc,
            "bp_join_preflight_getent": getent,
            "bp_join_preflight_wait_retries": 2,
            "bp_join_preflight_wait_delay": 1,
            "bp_join_preflight_chrony_retries": 2,
            "bp_join_preflight_chrony_delay": 1,
            "bp_join_finalize_joined_marker": str(tmp / "markers" / "cluster-joined"),
            "bp_join_add_check_joined_marker": str(tmp / "markers" / "cluster-joined"),
            "bp_join_add_check_release_file": str(self.release_file),
            "bp_join_add_check_image_release_file": str(env.release),
            "bp_join_bp_start_sp_servers": self.sp,
            "bp_join_bp_start_new_node_marker": str(self.marker),
            "bp_join_hc_checklist_var_dir": str(env.var),
            "bp_join_users_auth_server_pem": str(tmp / "server.pem"),
            "bp_join_users_auth_generated_dir": str(tmp / "generated"),
            "bp_join_users_auth_owner": "root",
            "bp_join_users_auth_group": "root",
        }
        # extra vars win over include_vars: the files and the firewall reload of the bench
        self.extra = {
            "bp_force": [],
            "bp_join_secrets_file": str(env.etc / "ansible-secrets.yml"),
            "bp_add_nodes": ["n3"],
            "bp_identity_hosts_file": str(self.hosts_file),
            "bp_firewall_rules_file": str(self.rules_file),
            "bp_firewall_test_command": "true",
            "bp_join_add_sync_reload_firewall": False,
        }

    def inventory(self) -> dict:
        def host(name: str, **kw):
            roles = self.new_roles if name == "n3" else self.node_vars["bp_roles"]
            return {
                "ansible_connection": "local",
                "bp_node_name": name,
                "bp_ip": next(h["ip"] for h in HOSTS if h["name"] == name),
                "bp_roles": roles,
                **kw,
            }

        children = {
            "bp_self": {"hosts": {"n1": host("n1")}},
            "cluster_default": {"hosts": {n: host(n) for n in NAMES}},
            "config_servers": {"hosts": {"n1": {}}},
            "web": {"hosts": {"n1": {}}},
            "rtp": {"hosts": {n: {} for n in NAMES}},
        }
        for n in ("n2", "n3"):
            children.setdefault("bp_other", {"hosts": {}})["hosts"][n] = host(n)
        inv_vars = dict(self.vars)
        inv_vars.update({k: v for k, v in self.node_vars.items() if k != "bp_roles"})
        return {"all": {"children": children, "vars": inv_vars}}

    def run(self, *args: str, **overrides) -> subprocess.CompletedProcess:
        inv = self.tmp / "inventory.yml"
        inv.write_text(yaml.safe_dump(self.inventory()), encoding="utf-8")
        extra = dict(self.extra)
        extra.update(overrides)
        return subprocess.run(  # noqa: S603
            ["ansible-playbook", "-i", str(inv), str(PLAYBOOK), "-e", json.dumps(extra), *args],  # noqa: S607
            env=self.env.environ(),
            cwd=str(self.env.work),
            capture_output=True,
            text=True,
            check=False,
        )

    def nothing_changed(self) -> bool:
        return not self.hosts_file.exists() and not self.rules_file.exists() and not self.sp_log.exists()


@pytest.fixture()
def bench(env: Env, tmp_path: Path) -> Bench:
    return Bench(env, tmp_path)


def test_syntax_check(bench: Bench) -> None:
    proc = bench.run("--syntax-check")
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_add_node_adds_the_server_and_a_second_run_changes_nothing(env: Env, bench: Bench) -> None:
    first = bench.run()
    assert first.returncode == 0, first.stdout + first.stderr
    assert "10.0.0.13   n3" in bench.hosts_file.read_text(encoding="utf-8")
    assert "-A INPUT" in bench.rules_file.read_text(encoding="utf-8")
    assert bench.marker.exists()
    assert (joined := bench.tmp / "markers" / "cluster-joined").exists()  # last step: joined marker
    assert joined.read_text(encoding="utf-8") == ""
    assert bench.sp_log.read_text(encoding="utf-8").split() == ["restart"]
    for step in ("J00", "J40", "J50", "J70"):
        state = env.state(step)
        assert state["status"] == "done", step
        assert state["playbook"] == "add-node"
    report = env.report()
    assert report["phase"] == "add-node"
    assert report["exit_code"] == 0
    assert not env.has_state("J60")  # nothing to start for the unpaired roles
    assert not env.has_state("J90")

    # the marker makes V-27 refuse a full re-run; the J-steps themselves are idempotent (checked with the J-tags)
    refused = bench.run()
    assert refused.returncode != 0
    assert "V-27" in refused.stdout + refused.stderr
    second = bench.run("--tags", "J50,J70")
    assert second.returncode == 0, second.stdout + second.stderr
    recap = [ln for ln in second.stdout.split("PLAY RECAP")[1].splitlines() if "changed=" in ln]
    assert recap
    for line in recap:
        assert "changed=0" in line, line
    assert joined.exists()
    assert bench.sp_log.read_text(encoding="utf-8").split() == ["restart"]  # started once only


def test_checklist_lists_only_the_new_server_and_does_not_wait(env: Env, bench: Bench) -> None:
    assert bench.run().returncode == 0
    text = (env.var / "hc-checklist-add-node.md").read_text(encoding="utf-8")
    assert "### n3 (10.0.0.13)" in text
    assert "### n2" not in text
    assert "### n1" not in text
    assert "--confirm hc" not in text
    assert "Users Auth 활성화" not in text
    assert not (env.var / "hc-checklist.md").exists()  # the cluster checklist of cluster-join is left alone
    assert env.report()["result"] == "success"  # J70 does not wait in add-node


@pytest.mark.parametrize(
    ("roles", "needle"),
    [
        (["base", "rtp", "mongo"], "n3 (mongo)"),
        (["base", "config-server"], "n3 (config-server)"),
        (["base", "redis", "sentinel"], "n3 (redis, sentinel)"),
        (["base", "config-db"], "n3 (config-db)"),
        (["base", "rtp", "web"], "n3 (web)"),
    ],
)
def test_v27_stops_before_anything_changes(env: Env, tmp_path: Path, roles: list[str], needle: str) -> None:
    bench = Bench(env, tmp_path, new_roles=roles)
    proc = bench.run()
    assert proc.returncode != 0
    err = env.state("J00")["error"]
    assert err["exit_code"] == 2
    assert "V-27" in err["message"]
    assert needle in err["message"]
    assert bench.nothing_changed()
    assert env.report()["exit_code"] == 2


def test_v23_new_node_with_another_fingerprint_than_the_controller_is_fine(
    env: Env, bench: Bench, tmp_path: Path
) -> None:
    """D-72: the new servers always differ from the stored fingerprint; only the new servers are compared."""
    (tmp_path / "node-etc" / "group_vars" / "all.yml").write_text("bp_site_fingerprint: 99aa77bb\n", encoding="utf-8")
    proc = bench.run()
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert env.state("J00")["status"] == "done"


def test_v23_new_nodes_with_different_fingerprints_stop(env: Env, tmp_path: Path) -> None:
    bench = Bench(env, tmp_path)
    inv = bench.inventory()
    # two new servers: n2 is taken as new too, and each reads its own group_vars via a per-node etc dir
    bench.extra["bp_add_nodes"] = ["n2", "n3"]
    for n, fp in (("n2", "11111111"), ("n3", "22222222")):
        d = tmp_path / f"etc-{n}" / "group_vars"
        d.mkdir(parents=True)
        (d / "all.yml").write_text(f"bp_site_fingerprint: {fp}\n", encoding="utf-8")
        inv["all"]["children"]["bp_other"]["hosts"][n]["bp_join_preflight_node_etc_dir"] = str(tmp_path / f"etc-{n}")
    inv_file = tmp_path / "inventory.yml"
    inv_file.write_text(yaml.safe_dump(inv), encoding="utf-8")
    proc = subprocess.run(  # noqa: S603
        ["ansible-playbook", "-i", str(inv_file), str(PLAYBOOK), "-e", json.dumps(bench.extra)],  # noqa: S607
        env=env.environ(),
        cwd=str(env.work),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode != 0
    err = env.state("J00")["error"]
    assert err["exit_code"] == 6
    assert "V-23" in err["message"]
    assert "11111111" in err["message"]
    assert "22222222" in err["message"]
    assert bench.nothing_changed()


def test_existing_server_as_target_is_refused_without_restart(env: Env, bench: Bench, tmp_path: Path) -> None:
    """A server that carries the J90 cluster-joined marker is never an add-node target."""
    marker = tmp_path / "markers" / "cluster-joined"
    marker.parent.mkdir(parents=True)
    marker.write_text("", encoding="utf-8")
    proc = bench.run(bp_add_nodes=["n3"])
    assert proc.returncode != 0
    err = env.state("J00")["error"]
    assert err["exit_code"] == 2
    assert "V-27" in err["message"]
    assert "n3" in err["message"]
    assert bench.nothing_changed()
    assert not bench.marker.exists()


def test_server_in_a_cluster_field_is_refused(env: Env, bench: Bench) -> None:
    bench.vars["bp_config_servers"] = ["n1", "n3"]
    proc = bench.run()
    assert proc.returncode != 0
    err = env.state("J00")["error"]
    assert err["exit_code"] == 2
    assert "V-27" in err["message"]
    assert "n3" in err["message"]
    assert bench.nothing_changed()


def test_v32_other_bp_version_stops_before_anything_changes(env: Env, bench: Bench) -> None:
    env.release.write_text(
        json.dumps({"bp_version": "5.2.0", "image_name": "bp-5.2.0-ol9.6-b01", "build": "b01"}), encoding="utf-8"
    )
    proc = bench.run()
    assert proc.returncode != 0
    err = env.state("J00")["error"]
    assert err["exit_code"] == 2
    assert "V-32" in err["message"]
    assert "5.2.0" in err["message"]
    assert "5.1.0" in err["message"]
    assert bench.nothing_changed()


def test_v32_other_build_only_warns(env: Env, bench: Bench) -> None:
    env.release.write_text(
        json.dumps({"bp_version": "5.1.0", "image_name": "bp-5.1.0-ol9.6-b04", "build": "b04"}), encoding="utf-8"
    )
    proc = bench.run()
    assert proc.returncode == 0, proc.stdout + proc.stderr
    warnings = env.report()["warnings"]
    assert any(w["code"] == "V-32" and "b04" in w["message"] for w in warnings)


def test_v32_without_cluster_release_stops(env: Env, bench: Bench) -> None:
    bench.release_file.unlink()
    proc = bench.run()
    assert proc.returncode != 0
    err = env.state("J00")["error"]
    assert err["exit_code"] == 2
    assert "record-release" in err["hint"]
    assert bench.nothing_changed()


@pytest.mark.parametrize("nodes", [[], ["nope"], ["n1"]])
def test_bad_request_stops(env: Env, bench: Bench, nodes: list[str]) -> None:
    proc = bench.run(bp_add_nodes=nodes)
    assert proc.returncode != 0
    assert env.state("J00")["error"]["exit_code"] == 2
    assert bench.nothing_changed()


def test_node_that_did_not_finish_first_boot_stops_with_exit_code_6(env: Env, bench: Bench, tmp_path: Path) -> None:
    (tmp_path / "node-var" / "state" / "F90.json").write_text(json.dumps({"status": "running"}), encoding="utf-8")
    proc = bench.run()
    assert proc.returncode != 0
    assert env.state("J00")["error"]["exit_code"] == 6
    assert bench.nothing_changed()


def test_existing_servers_are_never_restarted_by_the_playbook() -> None:
    """Static: only the new servers reach the J50 restart, the existing ones only get the sync role."""
    plays = yaml.safe_load(PLAYBOOK.read_text(encoding="utf-8"))
    restart = [p for p in plays if "bp_join_bp_start" in yaml.safe_dump(p)]
    assert [p["hosts"] for p in restart] == ["bp_add_targets"]
    sync = [p for p in plays if "bp_join_add_sync" in yaml.safe_dump(p)]
    assert [p["hosts"] for p in sync] == ["all:!bp_add_targets"]
    text = PLAYBOOK.read_text(encoding="utf-8")
    assert "restarted" not in text.replace("restarted-", "")
    for step in ("J00", "J40", "J50", "J70"):
        assert f"tags: [{step}]" in text
