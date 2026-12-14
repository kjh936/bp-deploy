"""OVA packaging without ovftool and the export scripts (stage 1, image)."""

from __future__ import annotations

import hashlib
import importlib.machinery
import importlib.util
import io
import sys
import tarfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))

import ova_pack  # noqa: E402


def load_script(name: str):
    path = ROOT / "tools" / name
    loader = importlib.machinery.SourceFileLoader(name.replace("-", "_"), str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


@pytest.fixture()
def parts(tmp_path: Path) -> tuple:
    ovf = tmp_path / "x.ovf"
    disk = tmp_path / "x-disk1.vmdk"
    ovf.write_text("<Envelope/>", encoding="utf-8")
    disk.write_bytes(b"disk-bytes" * 1000)
    return ovf, disk, tmp_path / "x.ova"


def test_manifest_format(parts: tuple) -> None:
    ovf, disk, _ = parts
    mf = ovf.with_suffix(".mf")
    ova_pack.write_manifest(str(mf), [str(ovf), str(disk)])
    lines = mf.read_text(encoding="utf-8").splitlines()
    assert lines[0] == f"SHA256(x.ovf)= {hashlib.sha256(ovf.read_bytes()).hexdigest()}"
    assert lines[1] == f"SHA256(x-disk1.vmdk)= {hashlib.sha256(disk.read_bytes()).hexdigest()}"


def test_ova_is_tar_with_ovf_first_and_manifest(parts: tuple) -> None:
    ovf, disk, ova = parts
    ova_pack.make_ova(str(ovf), [str(disk)], str(ova))
    with tarfile.open(ova) as tar:
        assert tar.getnames() == ["x.ovf", "x.mf", "x-disk1.vmdk"]
        assert tar.getmember("x.ovf").uid == 0
    assert ova_pack.verify_ova(str(ova)) == []


def test_verify_detects_corruption(parts: tuple, tmp_path: Path) -> None:
    ovf, disk, ova = parts
    ova_pack.make_ova(str(ovf), [str(disk)], str(ova))
    bad = tmp_path / "bad.ova"
    with tarfile.open(ova) as src, tarfile.open(bad, "w", format=tarfile.USTAR_FORMAT) as dst:
        for member in src.getmembers():
            data = src.extractfile(member).read()
            if member.name.endswith(".vmdk"):
                data = b"X" + data[1:]
            member.size = len(data)
            dst.addfile(member, io.BytesIO(data))
    assert any("SHA-256" in p for p in ova_pack.verify_ova(str(bad)))


def test_sha256_sidecar_uses_sha256sum_format(parts: tuple) -> None:
    _, disk, _ = parts
    side = Path(ova_pack.write_sha256_sidecar(str(disk)))
    assert side.name == "x-disk1.vmdk.sha256"
    assert side.read_text(encoding="utf-8") == f"{hashlib.sha256(disk.read_bytes()).hexdigest()}  x-disk1.vmdk\n"


def test_ovftool_is_optional(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", "")
    assert ova_pack.ovftool_validate("x.ovf") is None


def test_export_ova_end_to_end_without_ovftool(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", "")
    vmdk = tmp_path / "in.vmdk"
    vmdk.write_bytes(b"v" * 4096)
    out = tmp_path / "out"
    script = load_script("export-ova")
    rc = script.main(
        ["--vmdk", str(vmdk), "--bp-version", "5.x.y", "--os-release", "9.6", "--build", "3", "--out-dir", str(out)]
    )
    assert rc == 0
    ova = out / "bp-5.x.y-ol9.6-b03.ova"
    assert ova.is_file()
    side = out / "bp-5.x.y-ol9.6-b03.ova.sha256"
    assert side.read_text(encoding="utf-8").split()[0] == hashlib.sha256(ova.read_bytes()).hexdigest()
    with tarfile.open(ova) as tar:
        assert tar.getnames() == ["bp-5.x.y-ol9.6-b03.ovf", "bp-5.x.y-ol9.6-b03.mf", "bp-5.x.y-ol9.6-b03-disk1.vmdk"]
    assert ova_pack.verify_ova(str(ova)) == []


def test_export_ova_requires_input(tmp_path: Path) -> None:
    script = load_script("export-ova")
    rc = script.main(["--bp-version", "5.x.y", "--os-release", "9.6", "--build", "3", "--out-dir", str(tmp_path)])
    assert rc == 2


def test_export_qcow2_dry_run_names_and_commands(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    src = tmp_path / "build.qcow2"
    src.write_bytes(b"q")
    script = load_script("export-qcow2")
    rc = script.main(
        [
            "--src",
            str(src),
            "--bp-version",
            "5.x.y",
            "--os-release",
            "9.6",
            "--build",
            "b03",
            "--out-dir",
            str(tmp_path / "o"),
            "--dry-run",
        ]
    )
    assert rc == 0
    out = capsys.readouterr().out
    assert "virt-sysprep -a" in out and "machine-id,ssh-hostkeys,logfiles,bash-history" in out
    assert "virt-sparsify --compress" in out and "bp-5.x.y-ol9.6-b03.qcow2" in out
    assert src.read_bytes() == b"q"


def test_export_qcow2_missing_source(tmp_path: Path) -> None:
    script = load_script("export-qcow2")
    rc = script.main(
        [
            "--src",
            str(tmp_path / "none.qcow2"),
            "--bp-version",
            "5.x.y",
            "--os-release",
            "9.6",
            "--build",
            "b03",
            "--out-dir",
            str(tmp_path),
            "--dry-run",
        ]
    )
    assert rc == 4


def test_oversized_member_is_refused_with_korean_message(parts: tuple, monkeypatch: pytest.MonkeyPatch) -> None:
    ovf, disk, ova = parts
    monkeypatch.setattr(ova_pack, "USTAR_MAX_MEMBER", 100)
    with pytest.raises(ova_pack.OvaError, match="USTAR"):
        ova_pack.make_ova(str(ovf), [str(disk)], str(ova))
    assert not ova.exists() and not Path(str(ova) + ".part").exists()


def test_export_ova_oversized_and_errors_use_allowed_exit_codes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    monkeypatch.setenv("PATH", "")
    vmdk = tmp_path / "in.vmdk"
    vmdk.write_bytes(b"v" * 4096)
    argv = ["--vmdk", str(vmdk), "--bp-version", "5.x.y", "--os-release", "9.6", "--build", "3"]
    script = load_script("export-ova")
    monkeypatch.setattr(ova_pack, "USTAR_MAX_MEMBER", 100)
    assert script.main(argv + ["--out-dir", str(tmp_path / "o1")]) == 4
    assert "다음 할 일" in capsys.readouterr().err
    monkeypatch.setattr(ova_pack, "USTAR_MAX_MEMBER", 8 * 1024**3 - 1)
    assert script.main(argv + ["--out-dir", str(tmp_path / "o2"), "--catalog", str(tmp_path / "none.yaml")]) == 4
    err = capsys.readouterr().err
    assert "Traceback" not in err and "다음 할 일" in err
