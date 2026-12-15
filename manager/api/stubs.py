"""Contract paths that stage 1 does not implement. They answer 501 in the contract error format.

Replace an entry here with a real route in the stage that implements it.
"""

from __future__ import annotations

from fastapi import APIRouter

from ..errors import not_implemented

router = APIRouter(prefix="/api")

STUBS: list[tuple[str, str, str]] = [
    ("GET", "/images", "이미지 목록"),
    ("POST", "/images/register", "이미지 등록"),
    ("POST", "/images/{image_id}/upload", "이미지 업로드"),
    ("GET", "/hc-checklist", "H&C 체크리스트"),
    ("GET", "/hc-checklist/file", "H&C 체크리스트 파일"),
]


def _make(label: str):  # type: ignore[no-untyped-def]
    def handler() -> None:
        raise not_implemented(label)

    return handler


for _method, _path, _label in STUBS:
    router.add_api_route(_path, _make(_label), methods=[_method], include_in_schema=False)
