"""Project file (.bpproj). Never holds a secret.

Hypervisor passwords and the site passphrase live only in AppState memory. save() writes through
an allowlist model and then scans the result, so a secret cannot reach the disk by mistake.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .errors import ManagerError

SCHEMA_VERSION = 1
SUFFIX = ".bpproj"
_FORBIDDEN_KEY = re.compile(r"password|passphrase|secret|private_key|token", re.I)
_ALLOWED_KEYS = {"passphrase_set"}  # a flag only; always written as false


class HypervisorEntry(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: str
    kind: str
    address: str
    port: int
    username: str
    trusted_fingerprint: str | None = None


class ImageRef(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: str | None = None
    path: str = ""


class Placement(BaseModel):
    model_config = ConfigDict(extra="ignore")
    host: str | None = None
    cluster: str | None = None
    datastore: str | None = None
    pool: str | None = None
    network: str | None = None


class Server(BaseModel):
    model_config = ConfigDict(extra="ignore")
    slot: str
    hostname: str = ""
    ip: str = ""
    hypervisor_id: str | None = None
    placement: Placement = Field(default_factory=Placement)
    vcpu: int = 0
    memory_gb: int = 0
    data_disk_gb: int = 0
    full_copy: bool = False
    template: str | None = None  # added later by 증설: catalog slot whose roles and size this server copies


def default_virtual_router_id() -> int:
    """catalog/roles.yaml roles.vrrp.default_virtual_router_id (D-29)."""
    from . import catalogs

    return int((((catalogs.load("roles").get("roles") or {}).get("vrrp") or {}).get("default_virtual_router_id")) or 51)


class Vip(BaseModel):
    model_config = ConfigDict(extra="ignore")
    address: str
    virtual_router_id: int = Field(default_factory=lambda: default_virtual_router_id())


class Common(BaseModel):
    model_config = ConfigDict(extra="ignore")
    prefix: int | None = None
    gateway: str = ""
    dns: list[str] = Field(default_factory=list)
    ntp: list[str] = Field(default_factory=list)
    timezone: str = "UTC"
    domain: str = ""
    search_domain: str = ""
    cluster_cidr: str = ""
    vip: Vip | None = None
    public_hostname: str = ""


class Options(BaseModel):
    model_config = ConfigDict(extra="ignore")
    elastic: bool = False
    monit: bool = False
    mongo_auth: bool = False
    snmp_source: str | None = None
    drs_anti_affinity: bool = False
    vmware_input: str | None = None  # ovf_properties | seed_iso | guestinfo; None = default by kind


class Project(BaseModel):
    model_config = ConfigDict(extra="ignore")
    schema_version: int = SCHEMA_VERSION
    name: str
    site_name: str = ""  # also sent as OVF bp.site_name and used as answer site.name (D-30)
    hypervisors: list[HypervisorEntry] = Field(default_factory=list)
    image: ImageRef | None = None
    topology: str | None = None
    single_slot: str | None = None
    servers: list[Server] = Field(default_factory=list)
    common: Common = Field(default_factory=Common)
    options: Options = Field(default_factory=Options)
    passphrase_set: bool = False


SITE_NAME_RE = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")  # lowercase RFC 1123 label


def check_site_name(name: str) -> str:
    name = name.strip()
    if not SITE_NAME_RE.match(name):
        raise ManagerError(
            400,
            "bad_site_name",
            "사이트 이름이 올바르지 않습니다.",
            "영문 소문자, 숫자, 하이픈만 쓰고 63자 이하로, 처음과 끝은 하이픈이 아니게 입력하세요.",
        )
    return name


def check_name(name: str) -> str:
    name = name.strip()
    if not name or len(name) > 64 or re.search(r'[\\/:*?"<>|\x00-\x1f]', name) or name in (".", ".."):
        raise ManagerError(
            400,
            "bad_project_name",
            "프로젝트 이름이 올바르지 않습니다.",
            '\\ / : * ? " < > | 문자를 빼고 64자 이하로 쓰세요.',
        )
    return name


def assert_no_secrets(data: Any, secret_values: list[str]) -> None:
    """Defense in depth: stop the write if a secret-looking key or a known secret value appears."""

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                if _FORBIDDEN_KEY.search(str(key)) and key not in _ALLOWED_KEYS:
                    raise ManagerError(500, "internal_error", "내부 오류가 발생했습니다.", "로그를 확인하세요.")
                walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)
        elif isinstance(node, str):
            if any(s and s in node for s in secret_values):
                raise ManagerError(500, "internal_error", "내부 오류가 발생했습니다.", "로그를 확인하세요.")

    walk(data)


def to_file_dict(project: Project) -> dict[str, Any]:
    data = project.model_dump(mode="json")
    data["passphrase_set"] = False
    return data


def save(project: Project, path: Path, secret_values: list[str]) -> None:
    data = to_file_dict(project)
    assert_no_secrets(data, secret_values)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".bpproj-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def load(path: Path) -> Project:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ManagerError(
            404, "project_not_found", "프로젝트 파일을 찾을 수 없습니다.", "경로를 확인하세요."
        ) from None
    except (OSError, ValueError):
        raise ManagerError(
            400, "bad_project_file", "프로젝트 파일을 읽을 수 없습니다.", "파일이 손상되었는지 확인하세요."
        ) from None
    if not isinstance(raw, dict) or raw.get("schema_version") != SCHEMA_VERSION:
        raise ManagerError(
            400, "bad_project_file", "지원하지 않는 프로젝트 파일 버전입니다.", "새 버전의 배포 관리자로 여세요."
        )
    try:
        project = Project.model_validate(raw)
    except ValidationError:
        raise ManagerError(
            400, "bad_project_file", "프로젝트 파일 형식이 올바르지 않습니다.", "파일이 손상되었는지 확인하세요."
        ) from None
    project.passphrase_set = False
    if not project.site_name and SITE_NAME_RE.match(project.name.lower()):
        project.site_name = project.name.lower()  # older files
    return project
