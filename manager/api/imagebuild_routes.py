"""이미지 제작 메뉴 (docs/contracts/manager-api.md section 5)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel

from ..imagebuild import ImageBuildService
from .deps import st

router = APIRouter(prefix="/api/imagebuild")


def svc(request: Request) -> ImageBuildService:
    return ImageBuildService(st(request))


class ServerIn(BaseModel):
    hypervisor_id: str


@router.post("/server/check")
def server_check(body: ServerIn, request: Request) -> dict:
    return svc(request).server_check(body.hypervisor_id)


class MaterialFile(BaseModel):
    role: str
    path: str


class MaterialsIn(BaseModel):
    paths: list[str] | None = None
    files: list[MaterialFile] | None = None


@router.post("/materials", status_code=202)
def materials(body: MaterialsIn, request: Request) -> dict:
    files = [f.model_dump() for f in body.files] if body.files else None
    return {"job_id": svc(request).upload_materials(files, body.paths).id}


class ConfigIn(BaseModel):
    bp_version: str | None = None
    packages: dict[str, bool] = {}
    repo_mode: str = "online"
    build: str
    os_release: str | None = None


@router.put("/config")
def put_config(body: ConfigIn, request: Request) -> dict:
    return svc(request).put_config(body.model_dump())


@router.post("/check")
def check(request: Request) -> dict:
    return svc(request).check()


class StartIn(BaseModel):
    resume: bool = False


@router.post("/start", status_code=202)
def start(request: Request, body: StartIn | None = None) -> dict:
    return {"job_id": svc(request).start(bool(body and body.resume)).id}


@router.get("/status")
def status(request: Request) -> dict:
    return svc(request).status()


@router.post("/release-check")
def release_check(request: Request) -> dict:
    return svc(request).release_check()


@router.get("/outputs")
def outputs(request: Request) -> list[dict[str, Any]]:
    return svc(request).outputs()


class DownloadIn(BaseModel):
    folder: str


@router.post("/outputs/{name}/download", status_code=202)
def download(name: str, body: DownloadIn, request: Request) -> dict:
    return {"job_id": svc(request).download(name, body.folder).id}


@router.post("/outputs/{name}/register")
def register(name: str, request: Request) -> dict:
    return svc(request).register(name)
