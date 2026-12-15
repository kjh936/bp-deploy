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
    ("POST", "/deploy/vms/{slot}/retry", "VM 재시도"),
    ("POST", "/deploy/cleanup/preview", "정리 미리보기"),
    ("POST", "/deploy/cleanup", "정리"),
    ("POST", "/cluster-join", "클러스터 구성"),
    ("GET", "/hc-checklist", "H&C 체크리스트"),
    ("GET", "/hc-checklist/file", "H&C 체크리스트 파일"),
    ("POST", "/hc-confirm", "H&C 등록 확인"),
    ("POST", "/add-node/check", "증설 검사"),
    ("POST", "/add-node", "증설"),
    ("POST", "/imagebuild/server/check", "빌드 서버 점검"),
    ("POST", "/imagebuild/materials", "재료 업로드"),
    ("PUT", "/imagebuild/config", "빌드 설정"),
    ("POST", "/imagebuild/check", "빌드 점검"),
    ("POST", "/imagebuild/start", "이미지 제작"),
    ("GET", "/imagebuild/status", "제작 진행 상태"),
    ("POST", "/imagebuild/release-check", "출고 검사"),
    ("GET", "/imagebuild/outputs", "결과물 목록"),
    ("POST", "/imagebuild/outputs/{name}/download", "결과물 내려받기"),
    ("POST", "/imagebuild/outputs/{name}/register", "결과물 등록"),
]


def _make(label: str):  # type: ignore[no-untyped-def]
    def handler() -> None:
        raise not_implemented(label)

    return handler


for _method, _path, _label in STUBS:
    router.add_api_route(_path, _make(_label), methods=[_method], include_in_schema=False)
