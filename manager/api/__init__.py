"""HTTP API (docs/contracts/manager-api.md)."""

from __future__ import annotations

from fastapi import FastAPI

from . import (
    addnode_routes,
    app_routes,
    deploy_routes,
    edit_routes,
    hypervisor_routes,
    imagebuild_routes,
    job_routes,
    project_routes,
    stubs,
    validate_routes,
)


def register(app: FastAPI) -> None:
    for module in (
        app_routes, project_routes, hypervisor_routes, edit_routes,
        validate_routes, deploy_routes, addnode_routes, imagebuild_routes, job_routes, stubs,
    ):  # fmt: skip
        app.include_router(module.router)
