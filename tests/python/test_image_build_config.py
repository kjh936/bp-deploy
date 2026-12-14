"""build.yaml check (bp-image-build --check) tests (stage 1, image)."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))

import build_config  # noqa: E402


@pytest.fixture()
def cfg(tmp_path: Path) -> dict:
    rpms = {}
    for key in ("core", "web", "users_auth"):
        path = tmp_path / f"servicepattern-{key}-5.x.y-1.x86_64.rpm"
        path.write_bytes(b"rpm")
        rpms[key] = str(path)
    return {
        "schema_version": 1,
        "bp_version": "5.x.y",
        "os_release": "9.6",
        "build": "b03",
        "repo_mode": "online",
        "rpms": rpms,
        "packages": {"elasticsearch": False, "monit": False},
    }


def ids(findings: list, level: str = "ERROR") -> list:
    return [f["id"] for f in findings if f["level"] == level]


def test_valid_config_has_no_findings(cfg: dict) -> None:
    assert build_config.check_build_config(cfg) == []


def test_findings_have_contract_shape(cfg: dict) -> None:
    del cfg["bp_version"]
    finding = build_config.check_build_config(cfg)[0]
    assert set(finding) == {"id", "level", "path", "message", "hint"}


@pytest.mark.parametrize(
    ("mutate", "expected"),
    [
        (lambda c: c.pop("bp_version"), "IMG-02"),
        (lambda c: c.pop("build"), "IMG-03"),
        (lambda c: c.update(build="zz"), "IMG-04"),
        (lambda c: c.update(repo_mode="mirror"), "IMG-06"),
        (lambda c: c["rpms"].pop("core"), "IMG-08"),
        (lambda c: c["rpms"].update(web="/nonexistent/web.rpm"), "IMG-11"),
        (lambda c: c["rpms"].update(web="/tmp/web.txt"), "IMG-10"),
        (lambda c: c["packages"].update(oracle=True), "IMG-14"),
        (lambda c: c["packages"].update(monit="yes"), "IMG-15"),
    ],
)
def test_errors(cfg: dict, mutate, expected: str) -> None:
    mutate(cfg)
    assert expected in ids(build_config.check_build_config(cfg))


def test_enabled_optional_without_file_is_only_a_warning(cfg: dict) -> None:
    cfg["packages"]["monit"] = True
    findings = build_config.check_build_config(cfg)
    assert ids(findings) == []
    assert "IMG-16" in ids(findings, "WARN")


def test_os_checks(tmp_path: Path) -> None:
    release = tmp_path / "oracle-release"
    release.write_text("Oracle Linux Server release 9.4\n", encoding="utf-8")
    found = build_config.check_os(str(release), kernel="5.15.0-uek", machine="aarch64")
    assert ids(found) == ["IMG-21", "IMG-22", "IMG-23"]
    release.write_text("Oracle Linux Server release 9.6\n", encoding="utf-8")
    assert build_config.check_os(str(release), kernel="5.14.0-503.el9.x86_64", machine="x86_64") == []
    assert ids(build_config.check_os(str(tmp_path / "none")), "WARN") == ["IMG-20"]


def test_cli_check_mode_and_json(cfg: dict, tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    loader = importlib.machinery.SourceFileLoader("bp_image_build", str(ROOT / "bin" / "bp-image-build"))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    path = tmp_path / "build.yaml"
    path.write_text(yaml.safe_dump(cfg), encoding="utf-8")
    assert module.main(["--check", "--json", str(path)]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["ok"] is True and data["errors"] == 0
    del cfg["bp_version"]
    path.write_text(yaml.safe_dump(cfg), encoding="utf-8")
    assert module.main(["--check", str(path)]) == 2
    assert module.main(["--check", str(tmp_path / "missing.yaml")]) == 2
