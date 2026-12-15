# ruff: noqa: E501
"""bp-deploy-client: ovftool-batch, site-code and cleanup --ledger (T-23 style: only ledger entries are deleted)."""

from __future__ import annotations

import json
import re
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

from bpdeploy import client
from bpdeploy.model import load_catalog
from bpdeploy.ovf import _decode_answer
from tests.python.helpers import ROOT, load_example

CATALOG = load_catalog()
TARGET = "vi://administrator%40vsphere.local@vc.example.com/DC/host/Cluster"
PASSPHRASE = "correct horse battery staple"


def batch(example: str, *extra: str, tmp_path: Path, capsys: pytest.CaptureFixture | None = None) -> tuple[int, str]:
    out = tmp_path / "deploy.sh"
    argv = [
        "--ovftool-batch",
        "--answer",
        str(ROOT / "examples" / f"answer-{example}.yaml"),
        "--ova",
        "bp.ova",
        "--target",
        TARGET,
        "--datastore",
        "ds1",
        "--network",
        "VM Network",
        "--output",
        str(out),
        *extra,
    ]
    rc = client.main(argv)
    return rc, out.read_text() if out.exists() else ""


def commands(script: str) -> list[list[str]]:
    return [shlex.split(line) for line in script.splitlines() if line.startswith("ovftool")]


def props(cmd: list[str]) -> dict[str, str]:
    return {a[7:].split("=", 1)[0]: a.split("=", 1)[1] for a in cmd if a.startswith("--prop:")}


# ---------------------------------------------------------------- slots and site code


def test_site_code_roundtrip() -> None:
    answer = load_example("2clusters")
    assert _decode_answer(client.site_code(answer)) == answer
    assert client.site_code(answer) == client.site_code(answer)  # deterministic (gzip mtime 0)


@pytest.mark.parametrize(
    ("example", "topology"),
    [("single", "single"), ("ha6-lab", "ha6-lab"), ("ha10-min", "ha10-min"), ("ha16-max", "ha16-max")],
)
def test_infer_topology_and_slots(example: str, topology: str) -> None:
    answer = load_example(example)
    got, slots = client.infer_slots(answer, CATALOG)
    assert got == topology and len(slots) == len(answer["hosts"])
    if topology == "ha6-lab":
        assert slots["bp-db1"] == "db1" and slots["bp-rtp2"] == "rtp2"


def test_no_topology_for_a_hand_made_cluster() -> None:
    answer = load_example("ha6-lab")
    answer["cluster"]["config_db"] = {"master": "bp-db2", "slave": "bp-db1"}  # swapped pair: not ha6-lab any more
    assert client.infer_slots(answer, CATALOG) == (None, {})


# ---------------------------------------------------------------- ovftool-batch


def test_ha6_lab_batch(tmp_path: Path) -> None:
    rc, script = batch("ha6-lab", tmp_path=tmp_path)
    assert rc == 0 and script.startswith("#!/bin/sh\nset -eu\n")
    cmds = commands(script)
    assert [next(a for a in c if a.startswith("--name=")) for c in cmds] == [
        f"--name=bp-{n}" for n in ("app1", "app2", "db1", "db2", "rtp1", "rtp2")
    ]
    db1 = next(c for c in cmds if "--name=bp-db1" in c)
    assert db1[0] == "ovftool" and "--deploymentOption=ha6-lab-db1" in db1 and "--net:Management=VM Network" in db1
    assert db1[-2:] == ["bp.ova", TARGET]
    p = props(db1)
    assert p["bp.hostname"] == "bp-db1" and p["bp.node_name"] == "bp-db1" and p["bp.ip"] == "10.0.6.11"
    assert p["bp.site_name"] == "acme-seoul" and p["bp.slot.db2.hostname"] == "bp-db2"  # wizard topology: slots too
    assert _decode_answer(p["bp.answer_b64"]) == load_example("ha6-lab")
    assert "bp.site_passphrase" not in p


def test_no_secret_in_the_script(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BP_SITE_PASSPHRASE", PASSPHRASE)
    for shell in client.SHELLS:
        rc, script = batch("ha6-lab", "--shell", shell, tmp_path=tmp_path)
        assert rc == 0 and PASSPHRASE not in script
        assert "site_passphrase" not in script.replace("No site passphrase", "")
        assert not re.search(r"://[^/@\s]*:[^/@\s]*@", script)  # no user:password@ URL


def test_passphrase_env_option_is_gone(tmp_path: Path) -> None:
    with pytest.raises(SystemExit):
        batch("single", "--passphrase-env", "MY_PASS", tmp_path=tmp_path)


def test_single_and_ha16_max(tmp_path: Path) -> None:
    _, script = batch("single", tmp_path=tmp_path)
    (cmd,) = commands(script)
    assert "--deploymentOption=single-aio" in cmd
    _, script = batch("ha16-max", "--power-on", "--ssl-fingerprint", "AA:BB", tmp_path=tmp_path)
    cmds = commands(script)
    assert len(cmds) == 16 and all("--powerOn" in c and "--targetSSLThumbprint=AA:BB" in c for c in cmds)
    assert "--deploymentOption=ha16-max-h16" in cmds[-1]
    assert "bp.slot.h1.hostname" not in props(cmds[0])  # no wizard slot fields for ha16-max (site code only)
    assert len(client.site_code(load_example("ha16-max"))) < client.OVF_PROP_WARN_LEN


def test_two_clusters_get_their_own_values(tmp_path: Path) -> None:
    _, script = batch("2clusters", "--cluster-network", "c2=Net-2", tmp_path=tmp_path)
    cmds = commands(script)
    assert len(cmds) == 12
    c1 = next(c for c in cmds if "--name=c1-db1" in c)
    c2 = next(c for c in cmds if "--name=c2-db1" in c)
    assert "--net:Management=VM Network" in c1 and "--net:Management=Net-2" in c2
    assert props(c1)["bp.public_hostname"] == "cc1.example.com" and props(c2)["bp.public_hostname"] == "cc2.example.com"
    assert props(c2)["bp.vip"] == "10.0.7.100" and props(c2)["bp.cluster_cidr"] == "10.0.7.0/24"
    assert props(c1)["bp.answer_b64"] == props(c2)["bp.answer_b64"]  # one site code for the whole site
    assert "--deploymentOption=ha6-lab-db1" in c2


def test_target_with_password_or_wrong_scheme_is_refused(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    base = [
        "ovftool-batch",
        "--answer",
        str(ROOT / "examples/answer-single.yaml"),
        "--ova",
        "a",
        "--datastore",
        "d",
        "--network",
        "n",
    ]
    assert client.main([*base, "--target", "vi://admin:secret@vc/DC/host/C"]) == 3
    err = capsys.readouterr().err
    assert "비밀번호" in err and "secret" not in err
    assert client.main([*base, "--target", "https://vc"]) == 3


def test_invalid_answer_makes_no_commands(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    bad = load_example("ha6-lab")
    bad["cluster"]["redis"]["replica"] = "bp-db1"
    path = tmp_path / "bad.yaml"
    path.write_text(yaml.safe_dump(bad))
    out = tmp_path / "x.sh"
    rc = client.main(
        [
            "ovftool-batch",
            "--answer",
            str(path),
            "--ova",
            "a",
            "--target",
            TARGET,
            "--datastore",
            "d",
            "--network",
            "n",
            "--output",
            str(out),
        ]
    )
    assert rc == 2 and not out.exists() and "V-11" in capsys.readouterr().err


def test_script_is_executable_and_runs_commands_in_order(tmp_path: Path) -> None:
    fake = tmp_path / "ovftool"
    fake.write_text('#!/bin/sh\necho "$@" >> "$LOG"\n')
    fake.chmod(0o755)
    out = tmp_path / "run.sh"
    rc = client.main(
        [
            "ovftool-batch",
            "--answer",
            str(ROOT / "examples/answer-ha6-lab.yaml"),
            "--ova",
            "bp.ova",
            "--target",
            TARGET,
            "--datastore",
            "d",
            "--network",
            "n",
            "--ovftool",
            str(fake),
            "--output",
            str(out),
        ]
    )
    assert rc == 0 and out.stat().st_mode & 0o777 == 0o700
    log = tmp_path / "log.txt"
    subprocess.run(["sh", str(out)], check=True, env={"LOG": str(log), "PATH": "/usr/bin:/bin"})
    names = [re.search(r"--name=(\S+)", line).group(1) for line in log.read_text().splitlines()]  # type: ignore[union-attr]
    assert names == ["bp-app1", "bp-app2", "bp-db1", "bp-db2", "bp-rtp1", "bp-rtp2"]


def test_entry_script_site_code() -> None:
    proc = subprocess.run(
        [
            sys.executable,
            str(ROOT / "client" / "bp-deploy-client"),
            "site-code",
            "--answer",
            str(ROOT / "examples" / "answer-single.yaml"),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    assert _decode_answer(proc.stdout.strip()) == load_example("single")


# ---------------------------------------------------------------- cleanup


def make_ledger(tmp_path: Path, **over: Any) -> Path:
    def res(
        i: int, kind: str, name: str, ref: str | None, slot: str, state: str = "created", hv: str = "kvm-01"
    ) -> dict:
        return {
            "id": f"r-{i:04d}",
            "kind": kind,
            "hypervisor_id": hv,
            "name": name,
            "ref": ref,
            "location": "pool:default",
            "slot": slot,
            "created_at": "2026-12-14T13:05:00+09:00",
            "state": state,
        }

    doc = {
        "schema_version": 1,
        "project": "acme-seoul",
        "deploy_id": "20261214-130401-a1b2",
        "created": "2026-12-14T13:04:01+09:00",
        "cluster_join_started": False,
        "resources": [
            res(1, "image", "bp-5.x.y.qcow2", "/var/lib/libvirt/images/bp-5.x.y.qcow2", "-"),
            res(2, "disk", "bp-db1.qcow2", "/var/lib/libvirt/images/bp-db1.qcow2", "db1"),
            res(3, "seed_iso", "bp-db1-seed.iso", "/var/lib/libvirt/images/bp-db1-seed.iso", "db1"),
            res(4, "vm", "bp-db1", "11111111-2222-3333-4444-555555555555", "db1"),
            res(5, "vm", "bp-db2", None, "db2", state="creating"),
            res(6, "vm", "bp-old", "99999999-2222-3333-4444-555555555555", "old", state="deleted"),
        ],
    }
    doc.update(over)
    path = tmp_path / "deploy-ledger.json"
    path.write_text(json.dumps(doc))
    return path


class FakeDeleter:
    def __init__(self, fail_on: str | None = None) -> None:
        self.calls: list[tuple[str, str]] = []
        self.fail_on = fail_on

    def delete(self, kind: str, ref: str, instance_uuid: str | None = None, name: str | None = None) -> None:
        self.calls.append((kind, ref))
        if kind == self.fail_on:
            raise client.DeleteError("실패 시험")


def run_cleanup(ledger: Path, *extra: str, deleters: dict | None = None) -> int:
    args = client.build_parser().parse_args(["cleanup", "--ledger", str(ledger), *extra])
    try:
        return client.cleanup_main(args, deleters=deleters)
    except client.BpError as exc:
        return exc.code


def test_cleanup_is_a_preview_by_default(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    ledger = make_ledger(tmp_path)
    before = ledger.read_text()
    fake = FakeDeleter()
    assert run_cleanup(ledger, deleters={"kvm-01": fake}) == 0
    out = capsys.readouterr().out
    assert fake.calls == [] and ledger.read_text() == before
    assert "지울 자원 5개" in out and "--confirm-delete 20261214-130401-a1b2" in out
    assert "bp-old" not in out  # already deleted entries are not listed
    assert out.index("bp-db1  ") < out.index("bp-db1.qcow2") < out.index("bp-5.x.y.qcow2")  # vm, then disk, image last


def test_wrong_confirmation_deletes_nothing(tmp_path: Path) -> None:
    ledger = make_ledger(tmp_path)
    fake = FakeDeleter()
    assert run_cleanup(ledger, "--confirm-delete", "yes", deleters={"kvm-01": fake}) == 3
    assert fake.calls == []


def test_confirmed_cleanup_deletes_by_ref_only(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    ledger = make_ledger(tmp_path)
    fake = FakeDeleter()
    assert run_cleanup(ledger, "--confirm-delete", "20261214-130401-a1b2", deleters={"kvm-01": fake}) == 0
    assert fake.calls == [
        ("vm", "11111111-2222-3333-4444-555555555555"),
        ("seed_iso", "/var/lib/libvirt/images/bp-db1-seed.iso"),
        ("disk", "/var/lib/libvirt/images/bp-db1.qcow2"),
        ("image", "/var/lib/libvirt/images/bp-5.x.y.qcow2"),
    ]  # the creating entry without ref is closed in the ledger only; bp-old (state deleted) is not touched
    states = {r["id"]: r["state"] for r in json.loads(ledger.read_text())["resources"]}
    assert set(states.values()) == {"deleted"}
    assert "ref가 기록되지 않아" in capsys.readouterr().out


def test_slot_option_deletes_one_vm_only(tmp_path: Path) -> None:
    ledger = make_ledger(tmp_path)
    fake = FakeDeleter()
    assert (
        run_cleanup(ledger, "--slot", "db1", "--confirm-delete", "20261214-130401-a1b2", deleters={"kvm-01": fake}) == 0
    )
    assert [k for k, _ in fake.calls] == ["vm", "seed_iso", "disk"]
    states = {r["name"]: r["state"] for r in json.loads(ledger.read_text())["resources"]}
    assert states["bp-5.x.y.qcow2"] == "created" and states["bp-db2"] == "creating"


def test_failure_keeps_the_entry_and_exits_4(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    ledger = make_ledger(tmp_path)
    fake = FakeDeleter(fail_on="disk")
    assert run_cleanup(ledger, "--confirm-delete", "20261214-130401-a1b2", deleters={"kvm-01": fake}) == 4
    states = {r["name"]: r["state"] for r in json.loads(ledger.read_text())["resources"]}
    assert states["bp-db1.qcow2"] == "delete_failed" and states["bp-db1"] == "deleted"
    assert "실패 시험" in capsys.readouterr().out
    # a rerun retries only what is left
    again = FakeDeleter()
    assert run_cleanup(ledger, "--confirm-delete", "20261214-130401-a1b2", deleters={"kvm-01": again}) == 0
    assert again.calls == [("disk", "/var/lib/libvirt/images/bp-db1.qcow2")]


def test_cluster_join_started_blocks_full_cleanup(tmp_path: Path) -> None:
    ledger = make_ledger(tmp_path, cluster_join_started=True)
    fake = FakeDeleter()
    assert run_cleanup(ledger, "--confirm-delete", "20261214-130401-a1b2", deleters={"kvm-01": fake}) == 4
    assert fake.calls == []


def test_unknown_hypervisor_is_a_failure_not_a_guess(tmp_path: Path) -> None:
    ledger = make_ledger(tmp_path)
    assert run_cleanup(ledger, "--confirm-delete", "20261214-130401-a1b2", deleters={}) == 4
    states = {r["state"] for r in json.loads(ledger.read_text())["resources"] if r["ref"] and r["name"] != "bp-old"}
    assert states == {"delete_failed"}


def test_ledger_errors(tmp_path: Path) -> None:
    assert run_cleanup(tmp_path / "missing.json") == 3
    bad = tmp_path / "bad.json"
    bad.write_text("{not json")
    assert run_cleanup(bad) == 3
    bad.write_text(json.dumps({"schema_version": 2, "resources": []}))
    assert run_cleanup(bad) == 3


def test_hypervisors_file_rejects_passwords(tmp_path: Path) -> None:
    f = tmp_path / "hv.yaml"
    f.write_text(yaml.safe_dump({"kvm-01": {"type": "kvm", "ssh": "root@kvm1", "password": "x"}}))
    with pytest.raises(client.BpError) as exc:
        client.load_hypervisors(f)
    assert exc.value.code == 3 and "x" not in exc.value.message
    f.write_text(
        yaml.safe_dump(
            {
                "kvm-01": {"type": "kvm", "ssh": "root@kvm1", "port": 2222},
                "vc-01": {"type": "exec", "command": ["helper", "--project", "a.bpproj"]},
            }
        )
    )
    got = client.load_hypervisors(f)
    assert isinstance(got["kvm-01"], client.KvmSshDeleter) and isinstance(got["vc-01"], client.ExecDeleter)


def test_kvm_deleter_commands_and_guards() -> None:
    calls: list[list[str]] = []

    def run(cmd: Any) -> tuple[int, str, str]:
        calls.append(list(cmd))
        remote = cmd[cmd.index("--") + 1 :]
        joined = " ".join(shlex.split(" ".join(remote)))
        if "pool-list" in joined:
            return 0, "default\n", ""
        if "pool-dumpxml" in joined:
            return 0, "<pool><target><path>/var/lib/libvirt/images</path></target></pool>", ""
        return 0, "", ""

    d = client.KvmSshDeleter("root@kvm1", port=2222, run=run)
    d.delete("vm", "11111111-2222-3333-4444-555555555555")
    assert calls[0][:3] == ["ssh", "-o", "BatchMode=yes"] and "2222" in calls[0]
    assert any("undefine" in " ".join(c) for c in calls)
    calls.clear()
    d.delete("image", "/var/lib/libvirt/images/bp.qcow2")
    assert " ".join(calls[-1]).endswith(
        "rm -f -- /var/lib/libvirt/images/bp.qcow2 /var/lib/libvirt/images/bp.qcow2.sha256"
    )
    for kind, ref in (
        ("vm", "bp-db1"),
        ("disk", "/etc/passwd"),
        ("disk", "/var/lib/libvirt/images/../x.qcow2"),
        ("disk", "/tmp/x.qcow2"),
        ("disk", "relative.qcow2"),
        ("image", "/var/lib/libvirt/images/a/b.qcow2"),
    ):
        with pytest.raises(client.DeleteError):
            d.delete(kind, ref)
    with pytest.raises(client.BpError):
        client.KvmSshDeleter("root@host; rm -rf /")


def test_exec_deleter_contract() -> None:
    seen: list[list[str]] = []

    def run(cmd: Any) -> tuple[int, str, str]:
        seen.append(list(cmd))
        return (0, "", "") if "vm-1" in cmd else (3, "", "boom\nlast line")

    d = client.ExecDeleter(["helper", "--x"], "vc-01", run)
    d.delete("vm", "vm-1")
    assert seen == [["helper", "--x", "delete", "vc-01", "vm", "vm-1"]]
    seen.clear()
    d.delete("vm", "vm-1", instance_uuid="uuid-1", name="bp-rtp3")
    assert seen == [
        ["helper", "--x", "delete", "vc-01", "vm", "vm-1", "--instance-uuid", "uuid-1", "--name", "bp-rtp3"]
    ]
    with pytest.raises(client.DeleteError, match="last line"):
        d.delete("vm", "vm-2")


def test_slot_cleanup_after_join_only_for_open_add_node(tmp_path: Path) -> None:
    """D-73: after cluster_join_started only unfinished add-node resources may be cleaned by slot."""
    ledger = make_ledger(tmp_path, cluster_join_started=True)
    doc = json.loads(ledger.read_text())
    with pytest.raises(client.BpError):
        client.plan_cleanup(doc, "db1")  # deploy-created slot: refused
    for r in doc["resources"]:
        if r["slot"] == "db1":
            r["added_by"] = "add_node"
    assert [r["kind"] for r in client.plan_cleanup(doc, "db1")] == ["vm", "seed_iso", "disk"]
    for r in doc["resources"]:
        if r["slot"] == "db1":
            r["add_node_done"] = True
    with pytest.raises(client.BpError):
        client.plan_cleanup(doc, "db1")  # finished add-node: refused
    with pytest.raises(client.BpError):
        client.plan_cleanup(doc, None)  # full cleanup stays refused


def test_slot_cleanup_before_join_unchanged(tmp_path: Path) -> None:
    doc = json.loads(make_ledger(tmp_path).read_text())
    assert client.plan_cleanup(doc, "db1")
