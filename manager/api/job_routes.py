from __future__ import annotations

from fastapi import APIRouter, Request

from .deps import st

router = APIRouter(prefix="/api/jobs")


@router.get("")
def list_jobs(request: Request, project: str = "current") -> list[dict]:
    return [j.to_dict() for j in st(request).jobs.list()]


@router.get("/{job_id}")
def get_job(job_id: str, request: Request) -> dict:
    return st(request).jobs.get(job_id).to_dict()


@router.get("/{job_id}/log")
def job_log(job_id: str, request: Request, offset: int = 0) -> dict:
    return st(request).jobs.log(job_id, offset)


@router.post("/{job_id}/cancel", status_code=202)
def cancel(job_id: str, request: Request) -> dict:
    return st(request).jobs.cancel(job_id).to_dict()
