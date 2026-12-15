"""bp-cluster-join --add-node (V-27, V-31, V-32 before add-node.yml), bp-deploy record-release / release-check."""

from __future__ import annotations

import json
import stat
import sys
import time
from pathlib import Path
from typing import Any

import pytest
import yaml

from bpdeploy import addnode, cli, release
from bpdeploy import validate as v
from bpdeploy.inventory import build_files, secrets_document, write_inventory
from bpdeploy.model import load_catalog
from bpdeploy.runner import Paths
from tests.python.helpers import apply_patch, load_example

CATALOG = load_catalog()
ROOT = Path(__file__).resolve().parents[2]

FAKE = """#!{python}
import json, os, sys
var = os.environ["BP_VAR_DIR"]
with open(os.environ["FAKE_OUT"], "w") as fh:
    json.dump({{"argv": sys.argv[1:], "env": {{k: v for k, v in os.environ.items() if k.startswith("BP_")}}}}, fh)
os.makedirs(var + "/state", exist_ok=True)
doc = {{"schema_version": 1, "step": "J70", "name": "hc-checklist", "playbook": "add-node", "status": "done",
       "attempts": 1, "changed": 0, "error": None}}
json.dump(doc, open(var + "/state/J70.json", "w"))
sys.exit(int(os.environ.get("FAKE_RC", "0")))
"""

IMAGE = {
    "schema_version": 1,
    "image_name": "bp-5.x.y-ol9.6-b03",
    "bp_version": "5.x.y",
    "os_release": "9.6",
    "build": "b03",
}
SECRET_MARK = "do-not-touch-0123456789"


def new_answer() -> dict:
    """ha6-lab plus a third RTP server."""
    answer = load_example("ha6-lab")
    answer["hosts"].append(
        {
            "name": "bp-rtp3",
            "ip": "10.0.6.33",
            "prefix": 24,
            "gateway": "10.0.6.1",
            "roles": ["rtp"],
            "bp_components": "preset:rtp",
        }
    )
    return answer


@pytest.fixture()
def ctl(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    """A controller (bp-db1 of ha6-lab) after cluster-join: inventory, answer, node.env, cluster-release.json."""
    fake = tmp_path / "fakebin" / "ansible-playbook"
    fake.parent.mkdir()
    fake.write_text(FAKE.format(python=sys.executable))
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
    d = {k: tmp_path / k for k in ("etc", "var", "log")}
    d["out"] = tmp_path / "out.json"
    d["lock"] = tmp_path / "run" / "bp-deploy.lock"
    old = load_example("ha6-lab")
    files = build_files(old, "bp-db1", CATALOG, fingerprint="3fa91c0d")
    write_inventory(d["etc"], files, secrets_document({"mariadb": {"root_password": SECRET_MARK}}))
    (d["etc"] / "answer.yaml").write_text(yaml.safe_dump(old))
    (d["etc"] / "node.env").write_text("NODE_NAME=bp-db1\nINPUT_SOURCE=seed\n")
    release.record_release(
        d["etc"] / "cluster-release.json",
        cluster_name="default",
        site_name="acme-seoul",
        bp_version="5.x.y",
        image=IMAGE,
    )
    d["answer"] = tmp_path / "new-answer.yaml"
    d["answer"].write_text(yaml.safe_dump(new_answer()))
    d["image"] = tmp_path / "image-release.json"
    d["image"].write_text(json.dumps(IMAGE))
    for key, val in (
        ("BP_ANSIBLE_PLAYBOOK", fake),
        ("BP_ETC_DIR", d["etc"]),
        ("BP_VAR_DIR", d["var"]),
        ("BP_LOG_DIR", d["log"]),
        ("BP_LOCK_FILE", d["lock"]),
        ("FAKE_OUT", d["out"]),
    ):
        monkeypatch.setenv(key, str(val))
    return d


def run_add(ctl: dict[str, Path], *extra: str) -> int:
    base = ["--add-node", "bp-rtp3", "--answer", str(ctl["answer"]), "--image-release", str(ctl["image"])]
    return cli.cluster_join_main(base + list(extra))


def test_add_node_ok_regenerates_inventory_and_runs_playbook(ctl: dict[str, Path]) -> None:
    secrets_before = (ctl["etc"] / "ansible-secrets.yml").read_bytes()
    assert run_add(ctl) == 0
    call = json.loads(ctl["out"].read_text())
    argv = call["argv"]
    assert argv[argv.index("-i") + 1] == str(ctl["etc"] / "inventory.yml") and "-c" not in argv
    assert any(a.endswith("ansible/playbooks/add-node.yml") for a in argv)
    assert json.loads(argv[argv.index("-e") + 1])["bp_add_nodes"] == ["bp-rtp3"]
    assert call["env"]["BP_PHASE"] == "add-node" and call["env"]["BP_LOG_FILE"].endswith("join.log")
    inv = yaml.safe_load((ctl["etc"] / "inventory.yml").read_text())["all"]
    assert "bp-rtp3" in inv["hosts"] and "bp-rtp3" in inv["children"]["rtp"]["hosts"]
    assert list(inv["children"]["bp_self"]["hosts"]) == ["bp-db1"]
    assert (ctl["etc"] / "host_vars" / "bp-rtp3.yml").is_file()
    gv = yaml.safe_load((ctl["etc"] / "group_vars" / "all.yml").read_text())
    assert gv["bp_site_fingerprint"] == "3fa91c0d" and "bp-rtp3" in [h["name"] for h in gv["bp_hosts"]]
    assert (ctl["etc"] / "ansible-secrets.yml").read_bytes() == secrets_before  # untouched
    assert yaml.safe_load((ctl["etc"] / "answer.yaml").read_text()) == new_answer()
    assert (ctl["etc"] / "answer.yaml").stat().st_mode & 0o777 == 0o600
    report = json.loads((ctl["var"] / "report.json").read_text())
    assert report["phase"] == "add-node" and report["exit_code"] == 0


def test_v27_paired_role_stops_before_anything_changes(ctl: dict[str, Path], capsys: pytest.CaptureFixture) -> None:
    inv_before = (ctl["etc"] / "inventory.yml").read_text()
    assert (
        cli.cluster_join_main(
            ["--add-node", "bp-db2", "--answer", str(ctl["answer"]), "--image-release", str(ctl["image"])]
        )
        == 2
    )
    err = capsys.readouterr().err
    assert "V-27" in err and "bp-db2" in err
    assert not ctl["out"].exists()  # ansible-playbook never ran
    assert (ctl["etc"] / "inventory.yml").read_text() == inv_before
    report = json.loads((ctl["var"] / "report.json").read_text())
    assert report["exit_code"] == 2 and report["phase"] == "add-node" and report["failed_step"] == "J00"


def test_v32_other_bp_version_stops(ctl: dict[str, Path], capsys: pytest.CaptureFixture) -> None:
    ctl["image"].write_text(json.dumps(dict(IMAGE, bp_version="5.x.z")))
    assert run_add(ctl) == 2
    assert "V-32" in capsys.readouterr().err and not ctl["out"].exists()


def test_v32_build_only_is_a_warning(ctl: dict[str, Path], capsys: pytest.CaptureFixture) -> None:
    ctl["image"].write_text(json.dumps(dict(IMAGE, build="b04")))
    assert run_add(ctl) == 0
    assert "WARN V-32" in capsys.readouterr().err and ctl["out"].exists()


def test_v32_without_cluster_release_stops(ctl: dict[str, Path], capsys: pytest.CaptureFixture) -> None:
    (ctl["etc"] / "cluster-release.json").unlink()
    assert run_add(ctl) == 2
    assert "cluster-release.json" in capsys.readouterr().err


def test_v31_placement_warns_but_continues(ctl: dict[str, Path], tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    place = tmp_path / "placement.yaml"
    place.write_text(yaml.safe_dump({"bp-db1": "esx1", "bp-db2": "esx1"}))
    assert run_add(ctl, "--placement", str(place)) == 0
    assert "WARN V-31" in capsys.readouterr().err


def test_answer_errors_stop_with_the_rule_id(ctl: dict[str, Path], capsys: pytest.CaptureFixture) -> None:
    bad = apply_patch(new_answer(), {"hosts[6].ip": "10.0.6.11"})  # duplicate IP
    ctl["answer"].write_text(yaml.safe_dump(bad))
    assert run_add(ctl) == 2
    assert "V-04" in capsys.readouterr().err and not ctl["out"].exists()


def test_target_missing_from_answer_is_v05(ctl: dict[str, Path], capsys: pytest.CaptureFixture) -> None:
    assert (
        cli.cluster_join_main(
            ["--add-node", "bp-rtp9", "--answer", str(ctl["answer"]), "--image-release", str(ctl["image"])]
        )
        == 2
    )
    assert "V-05" in capsys.readouterr().err


def test_usage_errors_exit_3(ctl: dict[str, Path]) -> None:
    for extra in (["--from", "J20"], ["--local"], ["--confirm", "hc"], ["--cluster", "default"]):
        assert cli.cluster_join_main(["--add-node", "bp-rtp3", *extra]) == 3
    assert cli.cluster_join_main(["--add-node", "BAD_NAME"]) == 3
    assert cli.cluster_join_main(["--answer", "x.yaml"]) == 3  # only with --add-node
    assert not ctl["out"].exists()


def test_playbook_failure_is_translated(ctl: dict[str, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_RC", "2")
    assert run_add(ctl) == 4


def test_reads_image_release_over_ssh_without_password(ctl: dict[str, Path]) -> None:
    calls: list[list[str]] = []

    def fake_ssh(cmd: Any) -> tuple[int, str]:
        calls.append(list(cmd))
        return 0, json.dumps(dict(IMAGE, build="b09"))

    findings = addnode.check_add_node(Paths(), ["bp-rtp3"], new_answer(), catalog=CATALOG, run=fake_ssh)
    assert [(f.rule_id, f.level) for f in findings] == [("V-32", "WARN")]
    cmd = calls[0]
    assert (
        cmd[0] == "ssh"
        and "BatchMode=yes" in cmd
        and "root@10.0.6.33" in cmd
        and cmd[-2:] == ["cat", "/etc/bp-image-release"]
    )
    assert not any("pass" in c.lower() for c in cmd)


def test_unreachable_new_server_only_warns_in_python(ctl: dict[str, Path]) -> None:
    findings = addnode.check_add_node(Paths(), ["bp-rtp3"], new_answer(), catalog=CATALOG, run=lambda cmd: (255, ""))
    assert [(f.rule_id, f.level) for f in findings] == [("V-32", "WARN")]


def test_validate_main_placement_option(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    place = tmp_path / "p.yaml"
    place.write_text(yaml.safe_dump({"placement": {"bp-db1": "kvm1", "bp-db2": "kvm1"}}))
    assert cli.validate_main([str(ROOT / "examples" / "answer-ha6-lab.yaml"), "--placement", str(place)]) == 0
    out = capsys.readouterr().out
    assert "WARN V-31" in out and "오류 0건" in out


# ---------------------------------------------------------------- release.py and bp-deploy


def test_record_release_writes_and_is_idempotent(tmp_path: Path) -> None:
    path = tmp_path / "cluster-release.json"
    doc, changed = release.record_release(
        path,
        cluster_name="c1",
        site_name="acme",
        bp_version="5.x.y",
        image=IMAGE,
        recorded_by="cluster-join",
        now="2026-12-14T14:02:11+09:00",
    )
    assert changed and doc["image_build"] == "b03" and doc["recorded_by"] == "cluster-join"
    assert [h["bp_version"] for h in doc["history"]] == ["5.x.y"]
    _, again = release.record_release(path, cluster_name="c1", site_name="acme", bp_version="5.x.y", image=IMAGE)
    assert not again
    up, changed = release.record_release(
        path, cluster_name="c1", site_name="acme", bp_version="5.x.z", image=None, now="2026-12-20T10:00:00+09:00"
    )
    assert changed and up["bp_version"] == "5.x.z" and up["recorded_by"] == "record-release"
    assert [h["bp_version"] for h in up["history"]] == ["5.x.y", "5.x.z"]
    assert json.loads(path.read_text()) == up
    for key in (
        "schema_version",
        "cluster_name",
        "site_name",
        "bp_version",
        "image_name",
        "image_build",
        "os_release",
        "recorded_at",
        "recorded_by",
        "history",
    ):
        assert key in up  # same keys as docs/contracts/state.md section 4


def test_release_check_levels() -> None:
    cluster = {"bp_version": "5.x.y", "image_build": "b03"}
    assert release.check_image_release(cluster, {"bp_version": "5.x.y", "build": "b03"}) == []
    assert release.check_image_release(cluster, {"bp_version": "5.x.y"}) == []  # build unknown: nothing to compare
    warn = release.check_image_release(cluster, {"bp_version": "5.x.y", "build": "b04"})
    assert [(f.rule_id, f.level) for f in warn] == [("V-32", "WARN")]
    err = release.check_image_release(cluster, {"bp_version": "5.x.z", "build": "b03"})
    assert [(f.rule_id, f.level) for f in err] == [("V-32", "ERROR")] and v.has_errors(err)
    assert v.has_errors(release.check_image_release(cluster, {}))  # no bp_version in the image file


def test_bp_deploy_record_release_command(ctl: dict[str, Path], tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    def rpm(cmd: Any) -> tuple[int, str]:
        assert list(cmd)[:2] == ["rpm", "-q"]
        return 0, "5.x.z"

    img = tmp_path / "bp-image-release"
    img.write_text(json.dumps(IMAGE))
    path = ctl["etc"] / "cluster-release.json"
    gv = ctl["etc"] / "group_vars" / "all.yml"
    gv.write_text(yaml.safe_dump({"bp_site_name": "acme-seoul", "bp_cluster_name": "default"}))
    assert cli.deploy_main(["record-release", "--image-release-file", str(img)], runner=rpm) == 0
    doc = json.loads(path.read_text())
    assert doc["bp_version"] == "5.x.z" and doc["image_name"] == "" and doc["recorded_by"] == "record-release"
    assert [h["bp_version"] for h in doc["history"]] == ["5.x.y", "5.x.z"]
    assert cli.deploy_main(["record-release", "--image-release-file", str(img)], runner=rpm) == 0
    assert "이미 같은 값" in capsys.readouterr().out
    assert (
        cli.deploy_main(["record-release", "--bp-version", "5.x.y", "--image-release-file", str(img)], runner=rpm) == 0
    )
    assert json.loads(path.read_text())["image_name"] == IMAGE["image_name"]  # image matches again


def test_bp_deploy_release_check_command(ctl: dict[str, Path], capsys: pytest.CaptureFixture) -> None:
    assert cli.deploy_main(["release-check", "--image-release-file", str(ctl["image"])]) == 0
    ctl["image"].write_text(json.dumps(dict(IMAGE, bp_version="9.9.9")))
    assert cli.deploy_main(["release-check", "--image-release-file", str(ctl["image"])]) == 2
    assert "V-32" in capsys.readouterr().out


def test_bp_deploy_other_commands(capsys: pytest.CaptureFixture) -> None:
    assert cli.deploy_main(["purge-secrets"]) == 3
    assert cli.deploy_main([]) == 3
    with pytest.raises(SystemExit) as exc:
        cli.deploy_main(["bogus"])
    assert exc.value.code == 3
    capsys.readouterr()


# ---------------------------------------------------------------- QA round 1: diff, new target, --check


def test_target_already_in_current_answer_is_rejected(ctl: dict[str, Path], capsys: pytest.CaptureFixture) -> None:
    # bp-rtp2 is in the controller's answer.yaml already: not a new host
    rc = cli.cluster_join_main(
        ["--add-node", "bp-rtp2", "--answer", str(ctl["answer"]), "--image-release", str(ctl["image"])]
    )
    assert rc == 2 and "V-27" in capsys.readouterr().err
    assert not ctl["out"].exists()


def test_other_changes_in_answer_are_rejected_before_refresh(
    ctl: dict[str, Path], capsys: pytest.CaptureFixture
) -> None:
    changed = new_answer()
    changed["site"]["name"] = "other-site"
    ctl["answer"].write_text(yaml.safe_dump(changed))
    inv_before = (ctl["etc"] / "inventory.yml").read_text()
    answer_before = (ctl["etc"] / "answer.yaml").read_text()
    assert run_add(ctl) == 2
    assert "V-27" in capsys.readouterr().err
    assert (ctl["etc"] / "inventory.yml").read_text() == inv_before
    assert (ctl["etc"] / "answer.yaml").read_text() == answer_before and not ctl["out"].exists()


def test_web_role_target_is_rejected(ctl: dict[str, Path], capsys: pytest.CaptureFixture) -> None:
    changed = new_answer()
    changed["cluster"]["web"] = [*changed["cluster"]["web"], "bp-rtp3"]
    ctl["answer"].write_text(yaml.safe_dump(changed))
    assert run_add(ctl) == 2
    assert "V-27" in capsys.readouterr().err


def test_retry_after_failed_playbook_is_allowed(ctl: dict[str, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_RC", "2")
    assert run_add(ctl) != 0
    assert (ctl["etc"] / "add-node-pending.json").is_file()
    monkeypatch.setenv("FAKE_RC", "0")
    time.sleep(0.2)  # report.json of the failed run must not look fresh
    assert run_add(ctl) == 0  # same command again: answer.yaml now has the target, the marker allows the retry
    doc = json.loads((ctl["etc"] / "add-node-pending.json").read_text())
    assert doc["pending"] == [] and doc["done"] == ["bp-rtp3"] and doc["updated_at"]
    ctl["out"].unlink()
    assert run_add(ctl) == 0  # finished: nothing runs again
    assert not ctl["out"].exists()


def test_check_mode_uses_a_temp_inventory_and_keeps_controller_files(ctl: dict[str, Path]) -> None:
    inv_before = (ctl["etc"] / "inventory.yml").read_text()
    answer_before = (ctl["etc"] / "answer.yaml").read_text()
    assert run_add(ctl, "--check") == 0
    argv = json.loads(ctl["out"].read_text())["argv"]
    inv_path = Path(argv[argv.index("-i") + 1])
    assert inv_path != ctl["etc"] / "inventory.yml" and "bp-add-node-check-" in str(inv_path)
    assert "--check" in argv
    assert (ctl["etc"] / "inventory.yml").read_text() == inv_before
    assert (ctl["etc"] / "answer.yaml").read_text() == answer_before
    assert not (ctl["etc"] / "add-node-pending.json").exists()
    assert not inv_path.parent.exists()  # temp dir removed afterwards


def test_v2_target_must_belong_to_controllers_cluster() -> None:
    current = load_example("2clusters")
    answer = yaml.safe_load(yaml.safe_dump(current))
    for cl, name, ip in (("c2", "c2-rtp9", "10.0.7.99"), ("c1", "c1-rtp9", "10.0.6.99")):
        host = {"name": name, "ip": ip, "prefix": 24, "gateway": "10.0.6.1", "roles": ["rtp"]}
        next(c for c in answer["clusters"] if c["name"] == cl)["hosts"].append(host)
    other = v.validate_add_node(answer, ["c2-rtp9", "c1-rtp9"], CATALOG, current=current, controller="c1-db1")
    msgs = [f.message for f in other if f.rule_id == "V-27"]
    assert any("c2-rtp9" in m and "클러스터" in m for m in msgs)
    assert not any("c1-rtp9" in m for m in msgs)


# ---------------------------------------------------------------- QA round 2: pending/done, abandon (D-79, D-80)


def pending_doc(ctl: dict[str, Path]) -> dict:
    return json.loads((ctl["etc"] / "add-node-pending.json").read_text())


def test_pending_written_before_inventory_and_merged(ctl: dict[str, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    (ctl["etc"] / "add-node-pending.json").write_text(json.dumps({"pending": ["other"], "done": ["bp-rtp2"]}))
    order: list[str] = []
    real_refresh = addnode.refresh_inventory

    def spy(*a: Any, **k: Any) -> None:
        order.append("refresh:" + ",".join(pending_doc(ctl)["pending"]))
        real_refresh(*a, **k)

    monkeypatch.setattr(addnode, "refresh_inventory", spy)
    monkeypatch.setenv("FAKE_RC", "2")
    assert run_add(ctl) != 0
    assert order == ["refresh:other,bp-rtp3"]  # pending already held the target when the inventory was rewritten
    doc = pending_doc(ctl)
    assert doc["pending"] == ["other", "bp-rtp3"] and doc["done"] == ["bp-rtp2"]
    assert (ctl["etc"] / "add-node-pending.json").stat().st_mode & 0o777 == 0o600


def test_old_pending_format_is_read_as_pending(ctl: dict[str, Path]) -> None:
    (ctl["etc"] / "add-node-pending.json").write_text(json.dumps({"targets": ["bp-rtp3"]}))
    assert addnode.read_pending(Paths(etc=ctl["etc"])) == ["bp-rtp3"]


def test_rc7_counts_as_done(ctl: dict[str, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_RC", "7")
    state = ctl["var"] / "state"
    monkeypatch.setattr(cli.runner_mod, "translate_exit", lambda *a, **k: cli.runner_mod.Outcome(7))
    assert run_add(ctl) == 7
    assert pending_doc(ctl)["done"] == ["bp-rtp3"] and pending_doc(ctl)["pending"] == []
    assert state.exists()


def test_all_targets_done_prints_and_skips(ctl: dict[str, Path], capsys: pytest.CaptureFixture) -> None:
    (ctl["etc"] / "answer.yaml").write_text(yaml.safe_dump(new_answer()))  # host is still in the current answer
    (ctl["etc"] / "add-node-pending.json").write_text(json.dumps({"pending": [], "done": ["bp-rtp3"]}))
    assert run_add(ctl) == 0
    assert "이미 끝남" in capsys.readouterr().out
    assert not ctl["out"].exists()


def test_done_name_missing_from_answer_is_new_target(ctl: dict[str, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    (ctl["etc"] / "add-node-pending.json").write_text(json.dumps({"pending": [], "done": ["bp-rtp3", "old"]}))
    monkeypatch.setenv("FAKE_RC", "0")
    assert run_add(ctl) == 0
    assert ctl["out"].exists()  # not short-circuited: bp-rtp3 is not in the current answer.yaml
    doc = pending_doc(ctl)
    assert doc["done"] == ["bp-rtp3"] and doc["pending"] == []  # "old" dropped, bp-rtp3 re-done after the run


def test_pending_target_with_marker_moves_to_done(
    ctl: dict[str, Path], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    (ctl["etc"] / "answer.yaml").write_text(yaml.safe_dump(new_answer()))
    (ctl["etc"] / "add-node-pending.json").write_text(json.dumps({"pending": ["bp-rtp3"], "done": []}))
    monkeypatch.setattr(addnode, "default_run", lambda cmd: (0, ""))
    assert run_add(ctl) == 0
    assert "이미 끝남" in capsys.readouterr().out
    assert not ctl["out"].exists()
    assert pending_doc(ctl)["done"] == ["bp-rtp3"] and pending_doc(ctl)["pending"] == []


def test_pending_target_without_marker_still_runs(ctl: dict[str, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    (ctl["etc"] / "answer.yaml").write_text(yaml.safe_dump(new_answer()))
    (ctl["etc"] / "add-node-pending.json").write_text(json.dumps({"pending": ["bp-rtp3"], "done": []}))
    monkeypatch.setattr(addnode, "default_run", lambda cmd: (255, ""))
    monkeypatch.setenv("FAKE_RC", "0")
    assert run_add(ctl) == 0
    assert ctl["out"].exists()


def failed_add(ctl: dict[str, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_RC", "2")
    assert run_add(ctl) != 0


def test_abandon_removes_pending_target(ctl: dict[str, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    failed_add(ctl, monkeypatch)
    calls: list[list[str]] = []
    monkeypatch.setattr(addnode, "default_run", lambda cmd: calls.append(list(cmd)) or (255, ""))
    assert cli.cluster_join_main(["--abandon-add-node", "bp-rtp3"]) == 0
    assert "bp-rtp3" not in [h["name"] for h in yaml.safe_load((ctl["etc"] / "answer.yaml").read_text())["hosts"]]
    assert yaml.safe_load((ctl["etc"] / "answer.yaml").read_text()) == load_example("ha6-lab")
    inv = yaml.safe_load((ctl["etc"] / "inventory.yml").read_text())["all"]
    assert "bp-rtp3" not in inv["hosts"] and not (ctl["etc"] / "host_vars" / "bp-rtp3.yml").exists()
    gv = yaml.safe_load((ctl["etc"] / "group_vars" / "all.yml").read_text())
    assert "bp-rtp3" not in [h["name"] for h in gv["bp_hosts"]]
    assert pending_doc(ctl)["pending"] == [] and pending_doc(ctl)["done"] == []
    assert calls and "test" in calls[0] and calls[0][-1].endswith("cluster-joined")


def test_abandon_refused_with_marker(
    ctl: dict[str, Path], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    failed_add(ctl, monkeypatch)
    before = (ctl["etc"] / "answer.yaml").read_text()
    monkeypatch.setattr(addnode, "default_run", lambda cmd: (0, ""))
    assert cli.cluster_join_main(["--abandon-add-node", "bp-rtp3"]) == 2
    assert "V-27" in capsys.readouterr().err
    assert (ctl["etc"] / "answer.yaml").read_text() == before and pending_doc(ctl)["pending"] == ["bp-rtp3"]


def test_abandon_refused_when_not_pending(ctl: dict[str, Path], capsys: pytest.CaptureFixture) -> None:
    assert cli.cluster_join_main(["--abandon-add-node", "bp-rtp2"]) == 2
    assert "V-27" in capsys.readouterr().err
    (ctl["etc"] / "add-node-pending.json").write_text(json.dumps({"pending": [], "done": ["bp-rtp3"]}))
    assert cli.cluster_join_main(["--abandon-add-node", "bp-rtp3"]) == 2
