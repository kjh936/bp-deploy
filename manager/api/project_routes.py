from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from fastapi import APIRouter, Request
from fastapi.responses import Response
from pydantic import BaseModel

from .. import project as proj
from .. import validation
from ..errors import ManagerError, not_implemented
from ..state import AppState
from .deps import st

router = APIRouter(prefix="/api")


def project_view(state: AppState) -> dict[str, Any]:
    """Project for responses: file content plus path and the in-memory passphrase flag."""
    project = state.require_project()
    data = project.model_dump(mode="json")
    data["path"] = str(state.project_path)
    data["passphrase_set"] = state.passphrase is not None
    data["options"]["vmware_input"] = effective_vmware_input(state)
    return data


def effective_vmware_input(state: AppState) -> str:
    project = state.require_project()
    if project.options.vmware_input:
        return project.options.vmware_input
    used = {s.hypervisor_id for s in project.servers}
    esxi = [h for h in project.hypervisors if h.kind == "esxi" and (not used or h.id in used)]
    if esxi:
        return "seed_iso"
    if any(h.kind == "vcenter" for h in project.hypervisors):
        return "ovf_properties"
    return "seed_iso"


class NewProject(BaseModel):
    name: str
    folder: str
    site_name: str | None = None


class OpenProject(BaseModel):
    path: str


@router.post("/projects", status_code=201)
def create_project(body: NewProject, request: Request) -> dict:
    state = st(request)
    name = proj.check_name(body.name)
    folder = Path(body.folder)
    if not body.folder.strip() or not folder.is_absolute():
        raise ManagerError(400, "bad_folder", "저장 폴더가 올바르지 않습니다.", "전체 경로를 입력하세요.")
    path = folder / f"{name}{proj.SUFFIX}"
    if path.exists():
        raise ManagerError(
            409,
            "project_exists",
            "같은 이름의 프로젝트 파일이 이미 있습니다.",
            "다른 이름을 쓰거나 기존 프로젝트를 여세요.",
        )
    findings: list[dict[str, str]] = []
    if body.site_name is not None and body.site_name.strip():
        site_name = proj.check_site_name(body.site_name)
    elif proj.SITE_NAME_RE.match(name.lower()):
        site_name = name.lower()
    else:
        site_name = ""
        findings.append(
            validation.finding(
                "bad_site_name",
                "error",
                "site_name",
                "프로젝트 이름으로 사이트 이름을 만들 수 없습니다. 사이트 이름을 직접 입력하세요.",
                "공통 화면의 사이트 이름에 영문 소문자, 숫자, 하이픈만 쓰세요.",
            )
        )
    project = proj.Project(name=name, site_name=site_name)
    with state.lock:
        proj.save(project, path, state.secret_values())
        state.open(project, path)
    view = project_view(state)
    if findings:
        view["findings"] = findings
    return view


@router.post("/projects/open")
def open_project(body: OpenProject, request: Request) -> dict:
    state = st(request)
    path = Path(body.path)
    if path.suffix != proj.SUFFIX:
        raise ManagerError(400, "bad_project_file", f"{proj.SUFFIX} 파일을 선택하세요.", "")
    with state.lock:
        state.open(proj.load(path), path)
    return project_view(state)


@router.get("/project")
def get_project(request: Request) -> dict:
    return project_view(st(request))


class ProjectPatch(BaseModel):
    name: str | None = None
    site_name: str | None = None
    image: proj.ImageRef | None = None


@router.put("/project")
def put_project(body: ProjectPatch, request: Request) -> dict:
    state = st(request)
    with state.lock:
        project = state.require_project()
        if body.name is not None:
            project.name = proj.check_name(body.name)
        if body.site_name is not None:
            project.site_name = proj.check_site_name(body.site_name)
        if body.image is not None:
            project.image = body.image
        state.save_project()
    return project_view(state)


@router.post("/project/import-sheet")
def import_sheet() -> None:
    raise not_implemented("설치 정보 시트 가져오기")


@router.get("/project/export/{kind}")
def export(kind: str, request: Request) -> Response:
    state = st(request)
    project = state.require_project()
    if kind == "answer":
        text = yaml.safe_dump(validation.build_answer(project), allow_unicode=True, sort_keys=False)
        return Response(
            text,
            media_type="application/x-yaml; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="answer.yaml"'},
        )
    if kind in ("sheet", "ovftool", "virt-install"):
        raise not_implemented("내보내기")
    raise ManagerError(
        404,
        "unknown_export",
        "알 수 없는 내보내기 종류입니다.",
        "answer, sheet, ovftool, virt-install 중에서 고르세요.",
    )
