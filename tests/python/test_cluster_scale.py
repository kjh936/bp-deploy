"""cluster-join at scale: shared J00 deadline, several clusters with --limit, RTP restart batches (design "확장")."""

from __future__ import annotations

import shutil
import time
from pathlib import Path

import pytest
import yaml

pytest.importorskip("ansible.plugins.callback")
pytestmark = pytest.mark.skipif(shutil.which("ansible-playbook") is None, reason="ansible-playbook is not installed")

from .ansible_helpers import ROOT, Env  # noqa: E402
from .test_cluster_join_playbook import j00_inventory  # noqa: E402

PLAYBOOK = ROOT / "ansible" / "playbooks" / "cluster-join.yml"


@pytest.fixture()
def env(tmp_path: Path) -> Env:
    return Env(tmp_path)


def _plays() -> list[dict]:
    return yaml.safe_load(PLAYBOOK.read_text(encoding="utf-8"))


def test_only_the_rtp_play_is_serial_and_it_restarts_two_at_a_time() -> None:
    plays = _plays()
    serial = [p for p in plays if "serial" in p]
    assert len(serial) == 1
    assert serial[0]["hosts"].startswith("rtp:")
    assert "default(2)" in str(serial[0]["serial"])  # two RTP hosts at a time unless bp_rtp_restart_batch says more
    # every other J50 play runs all its hosts at once (no serial waits)
    assert [p["hosts"] for p in plays if "J50" in p["name"] and "serial" not in p] == [
        "bp_self",
        "all:!rtp:!config_servers:!web",
    ]


def test_j00_runs_on_all_hosts_in_parallel_with_the_default_forks() -> None:
    assert _plays()[0]["hosts"] == "all"
    cfg = (ROOT / "ansible" / "ansible.cfg").read_text(encoding="utf-8")
    assert "forks = 10" in cfg


def two_cluster_inventory(env: Env, tmp: Path) -> dict:
    """c1 = n1 (the controller, ready), c2 = n2 (first-boot not finished). One VM only holds its own cluster in real
    life; here both are present so that --limit has something to cut."""
    inv = j00_inventory(env, tmp)
    children = inv["all"]["children"]
    children["bp_self"]["hosts"]["n2"] = {"ansible_connection": "local"}
    children["cluster_c1"] = {"hosts": {"n1": {}}}
    children["cluster_c2"] = {"hosts": {"n2": {}}}
    return inv


def test_limit_selects_one_cluster(env: Env, tmp_path: Path) -> None:
    inv = two_cluster_inventory(env, tmp_path)
    # n2 is the same fake node as n1 (same state dir) here, so both are ready: only the limit decides who is checked
    ok = env.run_cluster_join(inv, "--tags", "J00", "--limit", "cluster_c1")
    assert ok.returncode == 0, ok.stdout + ok.stderr
    assert "n2" not in ok.stdout.replace("cluster_c2", "")


def test_limit_without_the_controller_stops_before_any_change(env: Env, tmp_path: Path) -> None:
    inv = two_cluster_inventory(env, tmp_path)
    inv["all"]["children"]["bp_self"]["hosts"] = {"n1": {"ansible_connection": "local"}}
    proc = env.run_cluster_join(inv, "--tags", "J00", "--limit", "cluster_c2")
    assert proc.returncode != 0
    err = env.state("J00")["error"]
    assert err["exit_code"] == 2
    assert "컨트롤러" in err["message"]
    assert "--cluster" in err["hint"]


def test_j00_wait_budget_is_shared_not_per_batch(env: Env, tmp_path: Path) -> None:
    """Three unready nodes with one fork: the waits must not add up to three budgets."""
    inv = j00_inventory(env, tmp_path, f90="running")
    inv["all"]["vars"].update(bp_join_preflight_wait_retries=5, bp_join_preflight_wait_delay=1)
    for name in ("n2", "n3"):
        inv["all"]["children"]["bp_self"]["hosts"][name] = {"ansible_connection": "local"}
    started = time.monotonic()
    proc = env.run_cluster_join(inv, "--tags", "J00", extra_env={"ANSIBLE_FORKS": "1"})
    elapsed = time.monotonic() - started
    assert proc.returncode != 0
    assert env.state("J00")["error"]["exit_code"] == 6
    # one budget is 4 s; three separate budgets would be 12 s of waiting alone
    assert elapsed < 11, elapsed
    for name in ("n1", "n2", "n3"):
        assert name in env.state("J00")["error"]["message"]
