# ruff: noqa: E501  (Korean messages count as double width)
"""build.yaml loading and checking for bp-image-build (design B00).

Stdlib + PyYAML only (runs on the build VM). Findings use the same shape as
docs/contracts/exit-codes.md section 5: id, level (ERROR|WARN), path, message, hint.
Finding ids are IMG-xx (image build input checks; not V-xx, which belong to answer files).
"""

from __future__ import annotations

import os
import platform
import re
from typing import Any

import image_naming
import yaml

SCHEMA_VERSION = 1
REPO_MODES = ("online", "offline")
OPTIONAL_PACKAGES = ("elasticsearch", "influxdb", "ffmpeg", "monit")
REQUIRED_RPMS = ("core", "web", "users_auth")
OPTIONAL_RPMS = ("list_api",)
MIN_OS = (9, 6)


def finding(fid: str, level: str, path: str, message: str, hint: str) -> dict[str, str]:
    return {"id": fid, "level": level, "path": path, "message": message, "hint": hint}


def load_build_yaml(path: str) -> dict[str, Any]:
    with open(path, encoding="utf-8") as fh:
        data = yaml.safe_load(fh)
    if not isinstance(data, dict):
        raise ValueError("build.yaml 최상위는 매핑이어야 합니다")
    return data


def _version_tuple(text: str) -> tuple | None:
    match = re.match(r"^(\d+)\.(\d+)", text.strip())
    return (int(match.group(1)), int(match.group(2))) if match else None


def read_os_release(release_file: str = "/etc/oracle-release") -> str | None:
    try:
        with open(release_file, encoding="utf-8") as fh:
            text = fh.read()
    except OSError:
        return None
    match = re.search(r"release\s+(\d+\.\d+)", text)
    return match.group(1) if match else None


def check_os(release_file: str = "/etc/oracle-release", kernel: str | None = None,
             machine: str | None = None) -> list[dict[str, str]]:
    """Design build step 1: OL >= 9.6, RHCK (no uek), x86_64."""
    out: list[dict[str, str]] = []
    release = read_os_release(release_file)
    if release is None:
        out.append(finding("IMG-20", "WARN", "os", "이 호스트는 Oracle Linux가 아니어서 OS 검사를 건너뛰었습니다.",
                           "실제 빌드는 깨끗한 OL 9.6 이상 VM에서 실행하세요."))
        return out
    parsed = _version_tuple(release)
    if parsed is None or parsed < MIN_OS:
        out.append(finding("IMG-21", "ERROR", "os", f"OL {release}은(는) 최소 요건(9.6)보다 낮습니다.",
                           "OL 9.6 이상 ISO로 빌드 VM을 다시 만드세요."))
    kernel = kernel if kernel is not None else platform.release()
    if "uek" in kernel:
        out.append(finding("IMG-22", "ERROR", "os.kernel", f"UEK 커널({kernel})로 부팅되어 있습니다.",
                           "RHCK로 부팅한 뒤 다시 실행하세요. 설치 가이드는 UEK를 지원하지 않습니다."))
    machine = machine if machine is not None else platform.machine()
    if machine != "x86_64":
        out.append(finding("IMG-23", "ERROR", "os.arch", f"CPU 구조가 {machine}입니다.", "x86_64 빌드 VM을 사용하세요."))
    return out


def check_build_config(cfg: dict[str, Any], *, check_files: bool = True) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []

    def err(fid: str, path: str, msg: str, hint: str) -> None:
        out.append(finding(fid, "ERROR", path, msg, hint))

    def warn(fid: str, path: str, msg: str, hint: str) -> None:
        out.append(finding(fid, "WARN", path, msg, hint))

    if cfg.get("schema_version", SCHEMA_VERSION) != SCHEMA_VERSION:
        err("IMG-01", "schema_version", "지원하지 않는 build.yaml 버전입니다.", "schema_version: 1로 맞추세요.")

    version = cfg.get("bp_version")
    os_release = cfg.get("os_release") or read_os_release()
    build = cfg.get("build")
    if not version:
        err("IMG-02", "bp_version", "bp_version이 비어 있습니다.", "BP RPM의 버전을 적으세요 (예: 5.x.y).")
    if not build:
        err("IMG-03", "build", "build(빌드 번호)가 비어 있습니다.", "예: b03")
    if version and build and os_release:
        try:
            image_naming.make_image_name(version, os_release, build)
        except ValueError as exc:
            err("IMG-04", "bp_version", f"이미지 이름을 만들 수 없습니다: {exc}", "bp_version, os_release, build 값을 고치세요.")
    elif version and build:
        warn("IMG-05", "os_release", "os_release를 알 수 없습니다.", "build.yaml에 os_release: \"9.6\"처럼 적으세요.")

    mode = cfg.get("repo_mode", "online")
    if mode not in REPO_MODES:
        err("IMG-06", "repo_mode", f"repo_mode가 {mode!r}입니다.", "online 또는 offline 중 하나를 쓰세요.")

    rpms = cfg.get("rpms")
    if not isinstance(rpms, dict):
        err("IMG-07", "rpms", "rpms 항목이 없습니다.", "core, web, users_auth RPM 경로를 적으세요.")
        rpms = {}
    for key in REQUIRED_RPMS:
        if not rpms.get(key):
            err("IMG-08", f"rpms.{key}", f"필수 RPM 경로({key})가 비어 있습니다.", "파트너 담당자에게 받은 RPM 경로를 적으세요.")
    for key, value in rpms.items():
        if key not in REQUIRED_RPMS + OPTIONAL_RPMS:
            warn("IMG-09", f"rpms.{key}", "알 수 없는 RPM 항목입니다.", "core, web, users_auth, list_api만 씁니다.")
            continue
        if not value:
            continue
        if not str(value).endswith(".rpm"):
            err("IMG-10", f"rpms.{key}", "RPM 파일 이름이 .rpm으로 끝나지 않습니다.", "경로를 확인하세요.")
        elif check_files and not os.path.isfile(str(value)):
            err("IMG-11", f"rpms.{key}", f"RPM 파일이 없습니다: {value}", "빌드 서버에 파일을 올렸는지 확인하세요.")
        elif version and key == "core" and str(version) not in os.path.basename(str(value)):
            warn("IMG-12", "rpms.core", f"RPM 파일 이름에 bp_version({version})이 보이지 않습니다.",
                 "bp_version과 RPM 버전이 같은지 확인하세요.")

    packages = cfg.get("packages") or {}
    optional_rpms = cfg.get("optional_rpms") or {}
    if not isinstance(packages, dict) or not isinstance(optional_rpms, dict):
        err("IMG-13", "packages", "packages와 optional_rpms는 매핑이어야 합니다.", "build.yaml 예시를 참고하세요.")
        packages, optional_rpms = {}, {}
    for key, value in packages.items():
        if key not in OPTIONAL_PACKAGES:
            err("IMG-14", f"packages.{key}", "알 수 없는 선택 패키지입니다.", "elasticsearch, influxdb, ffmpeg, monit만 씁니다.")
        elif not isinstance(value, bool):
            err("IMG-15", f"packages.{key}", "true 또는 false여야 합니다.", "예: elasticsearch: true")
        elif value and not optional_rpms.get(key):
            warn("IMG-16", f"optional_rpms.{key}", f"{key} 패키지 파일이 없어 저장소에서 받습니다.",
                 f"폐쇄망 빌드라면 optional_rpms.{key}에 파일 경로를 적으세요.")
    for key, value in optional_rpms.items():
        if check_files and value and not os.path.isfile(str(value)):
            err("IMG-17", f"optional_rpms.{key}", f"선택 패키지 파일이 없습니다: {value}", "경로를 확인하세요.")
    return out


def has_errors(findings: list[dict[str, str]]) -> bool:
    return any(f["level"] == "ERROR" for f in findings)


def format_findings(findings: list[dict[str, str]]) -> str:
    lines = []
    for f in findings:
        lines.append("{} {} {}: {}".format(f["level"], f["id"], f["path"], f["message"]))
        lines.append("  → {}".format(f["hint"]))
    return "\n".join(lines)
