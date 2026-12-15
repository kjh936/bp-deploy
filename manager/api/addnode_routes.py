"""증설 (docs/contracts/manager-api.md section 4)."""

from __future__ import annotations

from fastapi import APIRouter, Request
from pydantic import BaseModel

from ..addnode import AddNodeService
from ..project import Server
from .deps import st

router = APIRouter(prefix="/api")


class AddNodeIn(BaseModel):
    image_id: str | None = None
    image_path: str | None = None  # until the image register exists: path of the image to add with
    servers: list[Server]


@router.post("/add-node/check")
def add_node_check(body: AddNodeIn, request: Request) -> dict:
    return AddNodeService(st(request)).check(body.image_id, body.image_path, body.servers)


@router.post("/add-node", status_code=202)
def add_node(body: AddNodeIn, request: Request) -> dict:
    return {"job_id": AddNodeService(st(request)).start(body.image_id, body.image_path, body.servers).id}


class AbandonIn(BaseModel):
    slot: str


@router.post("/add-node/abandon")
def add_node_abandon(body: AbandonIn, request: Request) -> dict:
    return AddNodeService(st(request)).abandon(body.slot)
