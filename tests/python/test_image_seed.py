"""NoCloud seed ISO builder tests (stage 1, image). The ISO tool is replaced by a fake that records its argv."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import os
import stat
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))

import seed_iso  # noqa: E402

SECRET = "S3cr3t-Value-Do-Not-Leak"


@pytest.fixture()
def fake_tool(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A fake mkisofs: stores argv and a listing of the staged directory instead of making an ISO."""
    log = tmp_path / "calls.jsonl"
    exe = tmp_path / "bin" / "xorriso"
    exe.parent.mkdir()
    exe.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, sys\n"
        "argv = sys.argv[1:]\n"
        "stage = argv[-1]\n"
        "files = {n: open(os.path.join(stage, n)).read() for n in sorted(os.listdir(stage))}\n"
        "mode = oct(os.stat(stage).st_mode & 0o777)\n"
        "entry = {'argv': argv, 'files': files, 'mode': mode}\n"
        f"open({str(log)!r}, 'a').write(json.dumps(entry) + '\\n')\n"
        "out = argv[argv.index('-o') + 1]\n"
        "open(out, 'wb').write(b'ISO')\n",
        encoding="utf-8",
    )
    exe.chmod(0o755)
    monkeypatch.setenv("PATH", str(exe.parent) + os.pathsep + os.environ["PATH"])
    return log


def write_inputs(tmp_path: Path, names: list) -> tuple:
    answer = tmp_path / "answer.yaml"
    answer.write_text(
        "hosts:\n" + "".join(f"  - name: {n}\n    ip: 10.0.0.{i + 1}\n" for i, n in enumerate(names)), encoding="utf-8"
    )
    secrets = tmp_path / "secrets.input.yaml"
    secrets.write_text(f"mariadb:\n  super_password: {SECRET}\n", encoding="utf-8")
    return answer, secrets


def calls(log: Path) -> list:
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]


def test_one_iso_per_host_with_expected_files(tmp_path: Path, fake_tool: Path) -> None:
    answer, secrets = write_inputs(tmp_path, ["bp-db1", "bp-db2", "bp-app1"])
    results = seed_iso.make_seed_isos(str(answer), str(secrets), str(tmp_path / "seeds"))
    assert [r["name"] for r in results] == ["bp-db1", "bp-db2", "bp-app1"]
    for r in results:
        assert Path(r["iso"]).name == f"seed-{r['name']}.iso"
        assert stat.S_IMODE(os.stat(r["iso"]).st_mode) == 0o600
    first = calls(fake_tool)[0]
    assert sorted(first["files"]) == ["answer.yaml", "meta-data", "secrets.input.yaml", "user-data"]
    assert first["files"]["meta-data"] == "instance-id: bp-db1-0001\nlocal-hostname: bp-db1\n"
    assert first["files"]["user-data"] == "#cloud-config\n"
    assert first["mode"] == "0o700"


def test_volume_label_cidata(tmp_path: Path, fake_tool: Path) -> None:
    answer, _ = write_inputs(tmp_path, ["bp-aio"])
    seed_iso.make_seed_isos(str(answer), None, str(tmp_path / "s"))
    argv = calls(fake_tool)[0]["argv"]
    assert argv[argv.index("-V") + 1] == "cidata"


def test_secrets_never_appear_on_the_command_line(tmp_path: Path, fake_tool: Path) -> None:
    answer, secrets = write_inputs(tmp_path, ["bp-db1"])
    seed_iso.make_seed_isos(str(answer), str(secrets), str(tmp_path / "s"))
    for call in calls(fake_tool):
        assert SECRET not in " ".join(call["argv"])
    # the secret only travels file to file
    assert SECRET in calls(fake_tool)[0]["files"]["secrets.input.yaml"]


def test_without_secret_file_no_secret_entry(tmp_path: Path, fake_tool: Path) -> None:
    answer, _ = write_inputs(tmp_path, ["bp-db1"])
    seed_iso.make_seed_isos(str(answer), None, str(tmp_path / "s"))
    assert "secrets.input.yaml" not in calls(fake_tool)[0]["files"]


def test_only_filter_and_unknown_host(tmp_path: Path, fake_tool: Path) -> None:
    answer, _ = write_inputs(tmp_path, ["a", "b"])
    assert [r["name"] for r in seed_iso.make_seed_isos(str(answer), None, str(tmp_path / "s"), ["b"])] == ["b"]
    with pytest.raises(seed_iso.SeedError):
        seed_iso.make_seed_isos(str(answer), None, str(tmp_path / "s"), ["zzz"])


def test_duplicate_and_empty_hosts_rejected(tmp_path: Path) -> None:
    answer = tmp_path / "a.yaml"
    answer.write_text("hosts:\n  - name: x\n  - name: x\n", encoding="utf-8")
    with pytest.raises(seed_iso.SeedError):
        seed_iso.host_names(str(answer))
    answer.write_text("site: {}\n", encoding="utf-8")
    with pytest.raises(seed_iso.SeedError):
        seed_iso.host_names(str(answer))


def test_missing_iso_tool_message(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    answer, _ = write_inputs(tmp_path, ["a"])
    monkeypatch.setenv("PATH", "")
    with pytest.raises(seed_iso.SeedError, match="xorriso"):
        seed_iso.make_seed_isos(str(answer), None, str(tmp_path / "s"))


def test_cli_exit_codes(tmp_path: Path, fake_tool: Path) -> None:
    loader = importlib.machinery.SourceFileLoader("make_seed_iso", str(ROOT / "tools" / "make-seed-iso"))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    answer, secrets = write_inputs(tmp_path, ["bp-db1"])
    assert module.main([str(answer), str(secrets), "--out", str(tmp_path / "o")]) == 0
    assert module.main([str(tmp_path / "nope.yaml"), "--out", str(tmp_path / "o")]) == 3


def test_iso_is_created_under_umask_077(fake_tool: Path, tmp_path: Path) -> None:
    seen = tmp_path / "umask.txt"
    exe = Path(os.environ["PATH"].split(os.pathsep)[0]) / "xorriso"
    exe.write_text(
        exe.read_text(encoding="utf-8")
        + f"m = os.umask(0); os.umask(m); open({str(seen)!r}, 'w').write(oct(m))\n",
        encoding="utf-8",
    )
    answer, secrets = write_inputs(tmp_path, ["a"])
    before = os.umask(0o022)
    try:
        seed_iso.make_seed_isos(str(answer), str(secrets), str(tmp_path / "out"))
        assert os.umask(0o022) == 0o022  # restored
    finally:
        os.umask(before)
    assert seen.read_text(encoding="utf-8") == "0o77"


def _load_cli():
    loader = importlib.machinery.SourceFileLoader("make_seed_iso2", str(ROOT / "tools" / "make-seed-iso"))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def test_passphrase_file_reaches_seed_reader(tmp_path: Path, fake_tool: Path, capsys: pytest.CaptureFixture) -> None:
    from bpdeploy.inputs import SEED_PASSPHRASE_FILE, read_seed_dir

    sys.path.insert(0, str(ROOT))
    answer, _ = write_inputs(tmp_path, ["bp-aio"])
    pw = tmp_path / "pw.txt"
    pw.write_text("사이트-암호문구-xyz\n", encoding="utf-8")
    assert seed_iso.PASSPHRASE_FILE == SEED_PASSPHRASE_FILE
    assert _load_cli().main([str(answer), "--passphrase-file", str(pw), "--out", str(tmp_path / "o")]) == 0
    captured = capsys.readouterr()
    assert "사이트-암호문구-xyz" not in captured.out + captured.err
    call = calls(fake_tool)[0]
    assert "-iso-level" in call["argv"]
    assert "사이트-암호문구-xyz" not in " ".join(call["argv"])
    stage = tmp_path / "stage"
    stage.mkdir()
    for fname, content in call["files"].items():
        (stage / fname).write_text(content, encoding="utf-8")
    data = read_seed_dir(stage)
    assert data.passphrase == "사이트-암호문구-xyz"


def test_cli_needs_secrets_or_passphrase(tmp_path: Path, fake_tool: Path) -> None:
    answer, _ = write_inputs(tmp_path, ["bp-aio"])
    assert _load_cli().main([str(answer), "--out", str(tmp_path / "o")]) == 3
    missing = str(tmp_path / "none")
    assert _load_cli().main([str(answer), "--passphrase-file", missing, "--out", str(tmp_path / "o")]) == 2
