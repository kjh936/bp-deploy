"""F00/F05 input collection and the CLI entry points (seed ISO directory, OVF, guestinfo, bp-validate)."""

from __future__ import annotations

import json
import stat
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from bpdeploy import derive, inputs
from bpdeploy.cli import fingerprints_main, main, prepare_main, validate_main
from bpdeploy.errors import EXIT_NO_INPUT, EXIT_PEER, EXIT_VALIDATION, BpError
from bpdeploy.model import load_catalog
from tests.python.helpers import (
    EXAMPLES,
    FIXTURES,
    ROOT,
    apply_patch,
    base_secrets,
    load_example,
    resolve_placeholders,
)

CATALOG = load_catalog()
PASSPHRASE = "correct horse battery staple"
OVF_XML = FIXTURES / "ovf" / "ha6-lab-db1.ovfenv.xml"


def no_system(cmd):  # runner for a machine without blkid, vmtoolsd or rpm
    return 127, ""


def write_seed(path: Path, *, answer=None, secrets=None, node=None, meta_hostname=None) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    if meta_hostname:
        (path / "meta-data").write_text(f"instance-id: {meta_hostname}-0001\nlocal-hostname: {meta_hostname}\n")
    (path / "user-data").write_text("#cloud-config\n")
    if node is not None:
        (path / "node.yaml").write_text(yaml.safe_dump(node))
    if answer is not None:
        (path / "answer.yaml").write_text(yaml.safe_dump(answer))
    if secrets is not None:
        (path / "secrets.input.yaml").write_text(yaml.safe_dump(secrets))
    return path


def run_prepare(argv: list[str]) -> int:
    return prepare_main(argv + ["--retries", "1"], runner=no_system, sleep=lambda s: None)


# ----- inputs -----


def test_seed_dir_node_from_meta_data(tmp_path: Path) -> None:
    seed = write_seed(tmp_path / "seed", answer=load_example("ha6-lab"), secrets=base_secrets(), meta_hostname="bp-db1")
    got = inputs.collect_inputs(seed_dir=seed, runner=no_system, catalog=CATALOG, retries=1)
    assert got.node_name == "bp-db1" and got.sources == {"node": "seed", "answer": "seed", "secrets": "seed"}
    assert got.passphrase is None and got.wizard is False


def test_node_yaml_wins_over_meta_data(tmp_path: Path) -> None:
    node = {"node_name": "bp-db2", "ip": "10.0.6.12"}
    seed = write_seed(tmp_path / "seed", answer=load_example("ha6-lab"), secrets={}, node=node, meta_hostname="bp-db1")
    got = inputs.collect_inputs(seed_dir=seed, runner=no_system, catalog=CATALOG, retries=1)
    assert got.node_name == "bp-db2" and got.node["ip"] == "10.0.6.12"


def test_priority_seed_answer_beats_ovf_answer(tmp_path: Path) -> None:
    seed_answer = load_example("ha6-lab")
    seed = write_seed(tmp_path / "seed", answer=seed_answer, meta_hostname="bp-db1")
    got = inputs.collect_inputs(
        seed_dir=seed, ovf_xml=OVF_XML.read_text(), runner=no_system, catalog=CATALOG, retries=1
    )
    assert got.answer == seed_answer and got.sources["answer"] == "seed"
    assert got.passphrase == PASSPHRASE and got.sources["secrets"] == "passphrase"
    assert got.wizard is False


def test_ovf_wizard_collects_everything() -> None:
    got = inputs.collect_inputs(ovf_xml=OVF_XML.read_text(), runner=no_system, catalog=CATALOG, retries=1)
    assert got.wizard is True and got.node_name == "bp-db1" and got.sources["answer"] == "ovf"
    assert "battery" not in repr(got)


def test_guestinfo_fallback_when_ovfenv_is_empty() -> None:
    from bpdeploy.ovf import parse_ovf_env

    props = parse_ovf_env(OVF_XML.read_text())

    def runner(cmd):
        key = cmd[-1].replace("info-get guestinfo.", "")
        if key == "ovfEnv":
            return 1, ""
        return (0, props[key] + "\n") if key in props else (1, "")

    got = inputs.collect_inputs(runner=runner, catalog=CATALOG, retries=1)
    assert got.sources["answer"] == "guestinfo" and got.node_name == "bp-db1" and got.passphrase == PASSPHRASE


def test_no_input_retries_then_exit_code_3() -> None:
    sleeps: list[float] = []
    with pytest.raises(BpError) as exc:
        inputs.collect_inputs(runner=no_system, catalog=CATALOG, retries=10, interval=30, sleep=sleeps.append)
    assert exc.value.code == EXIT_NO_INPUT and exc.value.step == "F00"
    assert sleeps == [30] * 9


def test_missing_secrets_is_no_input(tmp_path: Path) -> None:
    seed = write_seed(tmp_path / "seed", answer=load_example("ha6-lab"), meta_hostname="bp-db1")
    with pytest.raises(BpError) as exc:
        inputs.collect_inputs(seed_dir=seed, runner=no_system, catalog=CATALOG, retries=1)
    assert exc.value.code == EXIT_NO_INPUT and "비밀 값" in exc.value.message


def test_seed_iso_mount_and_unmount(tmp_path: Path) -> None:
    calls: list[list[str]] = []
    seed = write_seed(tmp_path / "mnt", answer=load_example("single"), secrets={}, meta_hostname="bp-aio")

    def runner(cmd):
        calls.append(list(cmd))
        if cmd[0] == "blkid":
            return (0, "/dev/sr0\n") if cmd[-1] == "cidata" else (2, "")
        return (0, "")

    with inputs.seed_mounted(runner, mountpoint=str(seed)) as mounted:
        assert mounted == seed
    assert calls[1][:3] == ["mount", "-o", "ro,nosuid,nodev"] and calls[-1] == ["umount", str(seed)]


def test_write_normalized_permissions(tmp_path: Path) -> None:
    seed = write_seed(tmp_path / "seed", answer=load_example("ha6-lab"), secrets=base_secrets(), meta_hostname="bp-db1")
    got = inputs.collect_inputs(seed_dir=seed, runner=no_system, catalog=CATALOG, retries=1)
    etc = tmp_path / "etc"
    inputs.write_normalized(etc, got)
    for name in ("answer.yaml", "secrets.input.yaml"):
        assert stat.S_IMODE((etc / name).stat().st_mode) == 0o600
    assert (etc / "node.env").read_text() == "NODE_NAME=bp-db1\nINPUT_SOURCE=seed\n"
    got.node_name = "bad name\nX=1"
    with pytest.raises(BpError):
        inputs.write_normalized(etc, got)


def test_installed_bp_version() -> None:
    assert inputs.installed_bp_version(lambda cmd: (0, "5.x.y-1.el9\n")) == "5.x.y-1.el9"
    assert inputs.installed_bp_version(no_system) is None


# ----- prepare (F00 + F05) -----


def test_prepare_with_seed_and_secrets_file(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    secrets = resolve_placeholders(base_secrets())
    seed = write_seed(tmp_path / "seed", answer=load_example("ha6-lab"), secrets=secrets, meta_hostname="bp-db1")
    etc = tmp_path / "etc"
    assert run_prepare(["--seed-dir", str(seed), "--etc-dir", str(etc)]) == 0
    out = capsys.readouterr()
    assert "사이트 지문:" in out.out
    for text in (out.out, out.err):
        assert secrets["mariadb"]["super_password"] not in text
    assert stat.S_IMODE((etc / "ansible-secrets.yml").stat().st_mode) == 0o600
    doc = yaml.safe_load((etc / "ansible-secrets.yml").read_text())
    assert doc["bp_secrets"]["mariadb"]["super_password"] == secrets["mariadb"]["super_password"]
    gv = yaml.safe_load((etc / "group_vars" / "all.yml").read_text())
    assert gv["bp_site_fingerprint"] == derive.site_fingerprint(load_example("ha6-lab"), None)
    inv = yaml.safe_load((etc / "inventory.yml").read_text())
    assert list(inv["all"]["children"]["bp_self"]["hosts"]) == ["bp-db1"]
    assert (etc / "host_vars" / "bp-rtp2.yml").is_file()


def test_prepare_with_ovf_passphrase(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    etc = tmp_path / "etc"
    assert run_prepare(["--ovf-xml-file", str(OVF_XML), "--etc-dir", str(etc), "--force", "F80"]) == 0
    out = capsys.readouterr()
    master = derive.derive_master_key(PASSPHRASE, "acme-seoul")
    answer = yaml.safe_load((etc / "answer.yaml").read_text())
    fp = derive.site_fingerprint(answer, master)
    assert f"사이트 지문: {fp}" in out.out
    sec = yaml.safe_load((etc / "ansible-secrets.yml").read_text())["bp_secrets"]
    assert sec["mariadb"]["super_password"] == derive.derive_value(master, "acme-seoul", "mariadb.super")
    assert sec["deploy_ssh"]["public_key"].startswith("ssh-ed25519 ")
    gv = yaml.safe_load((etc / "group_vars" / "all.yml").read_text())
    assert gv["bp_site_fingerprint"] == fp and gv["bp_force"] == ["F80"] and gv["bp_search_domain"] == "bp.local"
    assert gv["bp_options"]["monit"] is True
    assert not (etc / "secrets.input.yaml").exists()  # passphrase path has no secrets input file
    for text in (out.out, out.err, (etc / "answer.yaml").read_text(), (etc / "group_vars" / "all.yml").read_text()):
        assert PASSPHRASE not in text and sec["redis"]["password"] not in text
    assert sec["mariadb"]["super_password"] not in "".join(p.read_text() for p in (etc / "host_vars").glob("*.yml"))


def test_prepare_all_nodes_get_same_fingerprint(tmp_path: Path) -> None:
    secrets = resolve_placeholders(base_secrets())
    fps = set()
    for node in ("bp-db1", "bp-app1", "bp-rtp2"):
        etc = tmp_path / node
        seed = write_seed(
            tmp_path / f"seed-{node}", answer=load_example("ha6-lab"), secrets=secrets, meta_hostname=node
        )
        assert run_prepare(["--seed-dir", str(seed), "--etc-dir", str(etc)]) == 0
        fps.add(yaml.safe_load((etc / "group_vars" / "all.yml").read_text())["bp_site_fingerprint"])
    assert len(fps) == 1


def test_prepare_validation_failure_changes_nothing(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    bad = apply_patch(load_example("ha6-lab"), {"cluster.config_db.slave": "bp-db1"})
    seed = write_seed(tmp_path / "seed", answer=bad, secrets=base_secrets(), meta_hostname="bp-db1")
    etc = tmp_path / "etc"
    assert run_prepare(["--seed-dir", str(seed), "--etc-dir", str(etc)]) == EXIT_VALIDATION
    err = capsys.readouterr().err
    assert "V-07" in err and "[F05] 실패 (종료 코드 2)" in err
    assert not (etc / "ansible-secrets.yml").exists() and not (etc / "inventory.yml").exists()


def test_prepare_secrets_file_with_empty_enc_key_is_v17(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    secrets = resolve_placeholders(apply_patch(base_secrets(), {"users_auth.enc_key": ""}))
    seed = write_seed(tmp_path / "seed", answer=load_example("ha6-lab"), secrets=secrets, meta_hostname="bp-db1")
    assert run_prepare(["--seed-dir", str(seed), "--etc-dir", str(tmp_path / "etc")]) == EXIT_VALIDATION
    assert "V-17" in capsys.readouterr().err


def test_prepare_node_network_mismatch_is_v04(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    node = {"node_name": "bp-db1", "ip": "10.0.6.77"}
    seed = write_seed(
        tmp_path / "seed", answer=load_example("ha6-lab"), secrets=resolve_placeholders(base_secrets()), node=node
    )
    assert run_prepare(["--seed-dir", str(seed), "--etc-dir", str(tmp_path / "etc")]) == EXIT_VALIDATION
    assert "V-04" in capsys.readouterr().err


def test_prepare_wizard_ip_mismatch_is_v25_and_short_passphrase_v24(
    tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    xml = OVF_XML.read_text().replace('oe:key="bp.ip" oe:value="10.0.6.11"', 'oe:key="bp.ip" oe:value="10.0.6.99"')
    xml = xml.replace(
        'oe:value="correct horse battery staple"/>\n         <Property oe:key="bp.opt',
        'oe:value="short"/>\n         <Property oe:key="bp.opt',
    )
    f = tmp_path / "ovf.xml"
    f.write_text(xml)
    assert run_prepare(["--ovf-xml-file", str(f), "--etc-dir", str(tmp_path / "etc")]) == EXIT_VALIDATION
    err = capsys.readouterr().err
    assert "V-25" in err and "V-24" in err
    assert "short" not in err


def test_prepare_no_input_exit_code(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    assert run_prepare(["--etc-dir", str(tmp_path / "etc")]) == EXIT_NO_INPUT
    assert "[F00] 실패 (종료 코드 3)" in capsys.readouterr().err


# ----- bp-validate -----


def test_validate_examples_exit_zero(capsys: pytest.CaptureFixture) -> None:
    files = [str(p) for p in sorted(EXAMPLES.glob("answer-*.yaml"))]
    assert validate_main(files) == 0
    assert "검증 통과" in capsys.readouterr().out


def test_validate_json_output_and_exit_code(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    bad = apply_patch(load_example("ha6-lab"), {"cluster.config_db.slave": "bp-db1"})
    bad["site"].pop("vip")
    f = tmp_path / "answer.yaml"
    f.write_text(yaml.safe_dump(bad))
    assert validate_main([str(f), "--json"]) == EXIT_VALIDATION
    doc = json.loads(capsys.readouterr().out)
    assert doc["ok"] is False and doc["errors"] >= 1 and doc["warnings"] >= 1
    assert {f["id"] for f in doc["findings"]} >= {"V-07", "V-16"}
    assert len(doc["site_fingerprint"]) == 8


def test_validate_text_output_format(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    bad = apply_patch(load_example("ha6-lab"), {"cluster.config_db.slave": "bp-db1"})
    f = tmp_path / "answer.yaml"
    f.write_text(yaml.safe_dump(bad))
    assert validate_main([str(f)]) == EXIT_VALIDATION
    out = capsys.readouterr().out
    assert "ERROR V-07 cluster.config_db.slave:" in out and "\n  → " in out


def test_validate_missing_and_broken_files(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    assert validate_main([str(tmp_path / "nope.yaml")]) == EXIT_NO_INPUT
    broken = tmp_path / "broken.yaml"
    broken.write_text("a: [unclosed\n")
    assert validate_main([str(broken), "--json"]) == EXIT_VALIDATION
    assert json.loads(capsys.readouterr().out)["findings"][0]["id"] == "V-01"


def test_validate_with_secrets_and_node(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    sec = tmp_path / "secrets.input.yaml"
    sec.write_text(yaml.safe_dump(resolve_placeholders(base_secrets())))
    answer = str(EXAMPLES / "answer-ha6-lab.yaml")
    assert validate_main([answer, "--secrets", str(sec), "--node", "bp-db1"]) == 0
    assert validate_main([answer, "--node", "bp-zzz"]) == EXIT_VALIDATION
    assert "V-05" in capsys.readouterr().out


def test_validate_passphrase_file_gives_keyed_fingerprint(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    pf = tmp_path / "pass"
    pf.write_text(PASSPHRASE + "\n")
    answer = str(EXAMPLES / "answer-ha6-lab.yaml")
    assert validate_main([answer, "--passphrase-file", str(pf), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["site_fingerprint"] == "138f8003"


def test_bin_bp_validate_script() -> None:
    proc = subprocess.run(
        [sys.executable, str(ROOT / "bin" / "bp-validate"), str(EXAMPLES / "answer-single.yaml"), "--json"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0 and json.loads(proc.stdout)["ok"] is True


def test_compare_fingerprints(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    f = tmp_path / "fp.json"
    f.write_text(json.dumps({"bp-db1": "aaaaaaaa", "bp-db2": "aaaaaaaa"}))
    assert fingerprints_main([str(f)]) == 0
    f.write_text(json.dumps({"bp-db1": "aaaaaaaa", "bp-db2": "bbbbbbbb", "bp-app1": "aaaaaaaa"}))
    assert fingerprints_main([str(f)]) == EXIT_PEER
    assert "V-23" in capsys.readouterr().err


def test_module_entry_dispatch(capsys: pytest.CaptureFixture) -> None:
    assert main(["validate", str(EXAMPLES / "answer-single.yaml")]) == 0
    assert main([]) == EXIT_NO_INPUT


def test_seed_iso_mount_failure_is_missing_and_retried(tmp_path: Path) -> None:
    calls: list[list[str]] = []
    sleeps: list[float] = []

    def runner(cmd):
        calls.append(list(cmd))
        if cmd[0] == "blkid":
            return (0, "/dev/sr0\n") if cmd[-1] == "cidata" else (2, "")
        if cmd[0] == "mount":
            return 32, ""
        return 127, ""

    with pytest.raises(BpError) as exc:
        inputs.collect_inputs(runner=runner, catalog=CATALOG, retries=10, interval=30, sleep=sleeps.append)
    assert exc.value.code == EXIT_NO_INPUT and sleeps == [30] * 9
    assert sum(1 for c in calls if c[0] == "mount") == 10


def test_prepare_missing_passphrase_confirm_is_v24(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    xml = "\n".join(line for line in OVF_XML.read_text().splitlines() if "site_passphrase_confirm" not in line)
    xml_file = tmp_path / "env.xml"
    xml_file.write_text(xml)
    assert run_prepare(["--ovf-xml-file", str(xml_file), "--etc-dir", str(tmp_path / "etc")]) == EXIT_VALIDATION
    assert "V-24" in capsys.readouterr().err


def test_prepare_non_string_secret_is_v17(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    secrets = resolve_placeholders(apply_patch(base_secrets(), {"redis.password": 12345678}))
    seed = write_seed(tmp_path / "seed", answer=load_example("ha6-lab"), secrets=secrets, meta_hostname="bp-db1")
    assert run_prepare(["--seed-dir", str(seed), "--etc-dir", str(tmp_path / "etc")]) == EXIT_VALIDATION
    assert "V-17" in capsys.readouterr().err


def test_argparse_usage_error_exits_3() -> None:
    for argv in (["validate", "--no-such-option"], ["prepare", "--retries", "x"]):
        with pytest.raises(SystemExit) as exc:
            main(argv)
        assert exc.value.code == EXIT_NO_INPUT


def test_seed_device_mount_failure_keeps_retrying_and_is_named() -> None:
    def runner(cmd):
        if cmd[0] == "blkid":
            return (0, "/dev/sr0\n") if cmd[-1] == "cidata" else (2, "")
        if cmd[0] == "mount":
            return 32, ""
        return no_system(cmd)

    sleeps: list[float] = []
    with pytest.raises(BpError) as exc:
        # OVF input is complete, but the seed device exists: seed has priority, so it is not skipped
        inputs.collect_inputs(
            ovf_xml=OVF_XML.read_text(), runner=runner, catalog=CATALOG, retries=3, interval=1, sleep=sleeps.append
        )
    assert exc.value.code == EXIT_NO_INPUT
    assert "/dev/sr0 장치는 있으나 마운트 실패" in exc.value.hint
    assert sleeps == [1, 1]
