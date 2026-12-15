# ruff: noqa: E501  (Korean messages count as double width)
"""NoCloud-format seed ISO builder (design "KVM: NoCloud 형식 seed ISO").

Per VM: seed-<name>.iso, volume label `cidata`, containing meta-data, user-data ("#cloud-config"),
answer.yaml and (optional) secrets.input.yaml. cloud-init is NOT installed in the image; only the format is shared.

Secrets are copied file to file inside a 0700 staging directory. Nothing secret goes on a command line:
the ISO tool only receives the staging directory path.
Python 3.9 compatible; PyYAML only.
"""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import sys
import tempfile
from typing import Any

import yaml

try:  # D-43: one source of truth for the file name (must equal manager/seediso.py PASSPHRASE_FILE)
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from bpdeploy.inputs import SEED_PASSPHRASE_FILE as PASSPHRASE_FILE
except ImportError:  # tools/ copied alone onto a build PC
    PASSPHRASE_FILE = "site-passphrase"

VOLUME_LABEL = "cidata"
USER_DATA = "#cloud-config\n"
ISO_TOOLS = (
    ("xorriso", ["-as", "mkisofs"]),
    ("genisoimage", []),
    ("mkisofs", []),
)


class SeedError(Exception):
    """Message is already Korean: what / why / next step."""


def host_names(answer_path: str) -> list[str]:
    with open(answer_path, encoding="utf-8") as fh:
        data = yaml.safe_load(fh)
    hosts = data.get("hosts") if isinstance(data, dict) else None
    if not isinstance(hosts, list) or not hosts:
        raise SeedError("무엇이: 응답 파일에 hosts[]가 없습니다.\n다음 할 일: answer.yaml의 hosts 목록을 확인하세요.")
    names = []
    for index, host in enumerate(hosts):
        name = host.get("name") if isinstance(host, dict) else None
        if not name or not isinstance(name, str):
            raise SeedError(f"무엇이: hosts[{index}].name이 비어 있습니다.\n다음 할 일: 호스트 이름을 적으세요.")
        names.append(name)
    if len(set(names)) != len(names):
        raise SeedError("무엇이: hosts[].name에 중복이 있습니다.\n다음 할 일: 이름을 서로 다르게 하세요.")
    return names


def meta_data(name: str, serial: int = 1) -> str:
    return f"instance-id: {name}-{serial:04d}\nlocal-hostname: {name}\n"


def find_iso_tool() -> list[str] | None:
    for exe, prefix in ISO_TOOLS:
        path = shutil.which(exe)
        if path:
            return [path] + prefix
    return None


def read_passphrase(path: str) -> str:
    """Passphrase file content, UTF-8, trailing newlines removed. Never echoed."""
    try:
        with open(path, encoding="utf-8") as fh:
            text = fh.read().rstrip("\r\n")
    except (OSError, UnicodeDecodeError):
        raise SeedError("무엇이: 암호문구 파일을 읽지 못했습니다.\n왜: 파일이 없거나 UTF-8이 아닙니다.\n다음 할 일: 경로와 인코딩을 확인하세요.") from None
    if not text:
        raise SeedError("무엇이: 암호문구 파일이 비어 있습니다.\n다음 할 일: 사이트 암호문구를 파일에 적으세요.")
    return text


def stage_files(stage: str, name: str, answer_path: str, secrets_path: str | None,
                passphrase: str | None = None) -> list[str]:
    os.chmod(stage, 0o700)
    with open(os.path.join(stage, "meta-data"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write(meta_data(name))
    with open(os.path.join(stage, "user-data"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write(USER_DATA)
    shutil.copyfile(answer_path, os.path.join(stage, "answer.yaml"))
    files = ["meta-data", "user-data", "answer.yaml"]
    if secrets_path:
        shutil.copyfile(secrets_path, os.path.join(stage, "secrets.input.yaml"))
        files.append("secrets.input.yaml")
    if passphrase:
        with open(os.path.join(stage, PASSPHRASE_FILE), "w", encoding="utf-8", newline="") as fh:
            fh.write(passphrase)
        files.append(PASSPHRASE_FILE)
    return files


def build_iso(stage: str, out_iso: str, tool: list[str]) -> None:
    cmd = tool + ["-quiet", "-iso-level", "3", "-V", VOLUME_LABEL, "-J", "-r", "-o", out_iso, stage]
    result = subprocess.run(cmd, check=False, capture_output=True)  # noqa: S603
    if result.returncode != 0:
        raise SeedError("무엇이: ISO 생성 도구가 실패했습니다.\n왜: {}\n다음 할 일: 출력 폴더 권한과 여유 공간을 확인하세요.".format(result.stderr.decode("utf-8", "replace").strip()[:300]))
    os.chmod(out_iso, stat.S_IRUSR | stat.S_IWUSR)


def make_seed_isos(answer_path: str, secrets_path: str | None, out_dir: str,
                   only: list[str] | None = None, passphrase_file: str | None = None) -> list[dict[str, Any]]:
    """Create one ISO per host. Returns [{name, iso, files}]."""
    names = host_names(answer_path)
    if only:
        unknown = [n for n in only if n not in names]
        if unknown:
            raise SeedError("무엇이: 응답 파일에 없는 호스트입니다: {}\n다음 할 일: hosts[].name과 같은 이름을 쓰세요.".format(", ".join(unknown)))
        names = [n for n in names if n in only]
    if secrets_path and not os.path.isfile(secrets_path):
        raise SeedError(f"무엇이: 비밀 파일이 없습니다: {secrets_path}\n다음 할 일: 경로를 확인하거나 비밀 파일 없이(사이트 암호문구) 실행하세요.")
    passphrase = read_passphrase(passphrase_file) if passphrase_file else None
    tool = find_iso_tool()
    if tool is None:
        raise SeedError("무엇이: ISO 생성 도구(xorriso, genisoimage, mkisofs)가 없습니다.\n다음 할 일: xorriso 패키지를 설치하세요.")
    os.makedirs(out_dir, exist_ok=True)
    results = []
    old_umask = os.umask(0o077)  # the ISO never exists with group/other permissions, even for a moment
    try:
        for name in names:
            out_iso = os.path.join(out_dir, f"seed-{name}.iso")
            with tempfile.TemporaryDirectory(prefix="bp-seed-") as stage:
                files = stage_files(stage, name, answer_path, secrets_path, passphrase)
                build_iso(stage, out_iso, tool)
            results.append({"name": name, "iso": out_iso, "files": files})
    finally:
        os.umask(old_umask)
    return results
