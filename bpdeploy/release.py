# ruff: noqa: E501  (Korean messages count as double width)
"""bpdeploy.release: cluster-release.json (contract state.md section 4), /etc/bp-image-release (section 5) and V-32.

Public API:
    read_json_file(path) -> dict | None                 missing or unreadable file -> None
    read_image_release(path=IMAGE_RELEASE_FILE) -> dict | None
    read_cluster_release(path=CLUSTER_RELEASE_FILE) -> dict | None
    check_image_release(cluster_release, image_release) -> list[Finding]      V-32
        bp_version differs -> ERROR; only the build differs -> WARN
    record_release(path, *, cluster_name, site_name, bp_version, image=None, recorded_by="record-release",
                   now=None) -> dict
        write or update cluster-release.json (history grows only when bp_version or image_name changes)

The file written here has the same keys as the J90 task of the bp_join_finalize role, so either side can
update a file written by the other. Nothing here is secret.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from .fsutil import atomic_write
from .validate import ERROR, WARN, Finding

CLUSTER_RELEASE_FILE = "/etc/bp-deploy/cluster-release.json"
IMAGE_RELEASE_FILE = "/etc/bp-image-release"
SCHEMA_VERSION = 1
RECORDED_BY = ("cluster-join", "record-release")


def read_json_file(path: Any) -> dict | None:
    try:
        with open(path, encoding="utf-8") as fh:
            doc = json.load(fh)
    except (OSError, ValueError):
        return None
    return doc if isinstance(doc, dict) else None


def read_image_release(path: Any = IMAGE_RELEASE_FILE) -> dict | None:
    return read_json_file(path)


def read_cluster_release(path: Any = CLUSTER_RELEASE_FILE) -> dict | None:
    return read_json_file(path)


def _text(doc: dict | None, key: str) -> str:
    value = (doc or {}).get(key)
    return str(value).strip() if isinstance(value, (str, int, float)) and not isinstance(value, bool) else ""


def _image_build(doc: dict | None) -> str:
    """Image build number: cluster-release.json uses image_build, /etc/bp-image-release uses build."""
    return _text(doc, "image_build") or _text(doc, "build")


def check_image_release(cluster_release: dict | None, image_release: dict | None) -> list[Finding]:
    """V-32: the image of a new server must have the same BP version as the running cluster."""
    if cluster_release is None:
        return [
            Finding(
                "V-32",
                ERROR,
                "cluster-release.json",
                "컨트롤러의 cluster-release.json을 읽을 수 없어 이미지 버전을 비교하지 못했습니다.",
                "클러스터의 cluster-join(J90)이 끝났는지 확인하세요. 업그레이드한 클러스터는 'bp-deploy record-release'로 기록합니다.",
            )
        ]
    if image_release is None:
        return [
            Finding(
                "V-32",
                ERROR,
                "image-release",
                "증설 이미지의 /etc/bp-image-release를 읽을 수 없어 BP 버전을 비교하지 못했습니다.",
                "새 VM이 켜져 SSH로 접속되는지 확인하거나 --image-release <파일>로 이미지 릴리스 파일을 지정하세요.",
            )
        ]
    want, have = _text(cluster_release, "bp_version"), _text(image_release, "bp_version")
    if not want or not have or want != have:
        return [
            Finding(
                "V-32",
                ERROR,
                "image-release.bp_version",
                f"증설 이미지의 BP 버전({have or '알 수 없음'})이 클러스터의 BP 버전({want or '알 수 없음'})과 다릅니다.",
                "클러스터와 같은 BP 버전의 이미지(images/ 보관본)로 새 VM을 다시 배포하세요.",
            )
        ]
    want_build, have_build = _image_build(cluster_release), _image_build(image_release)
    if want_build and have_build and want_build != have_build:
        return [
            Finding(
                "V-32",
                WARN,
                "image-release.build",
                f"증설 이미지의 빌드 번호({have_build})가 클러스터({want_build})와 다릅니다(BP 버전은 같음, OS 패치 차이).",
                "계속해도 되지만, 가능하면 클러스터와 같은 빌드의 이미지를 쓰세요.",
            )
        ]
    return []


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def record_release(
    path: Any,
    *,
    cluster_name: str,
    site_name: str,
    bp_version: str,
    image: dict | None = None,
    recorded_by: str = "record-release",
    now: str | None = None,
) -> tuple[dict, bool]:
    """Write cluster-release.json. Returns (document, changed).

    Unchanged when bp_version and image_name equal the recorded ones (like J90, so reruns do not grow history).
    image: /etc/bp-image-release content (image_name, build, os_release); None keeps the fields empty.
    """
    prev = read_json_file(path) or {}
    image = image or {}
    stamp = now or _now()
    image_name = _text(image, "image_name")
    if _text(prev, "bp_version") == bp_version and _text(prev, "image_name") == image_name and prev:
        return prev, False
    entry = {"bp_version": bp_version, "image_name": image_name, "recorded_at": stamp, "recorded_by": recorded_by}
    prev_history = prev.get("history") if isinstance(prev.get("history"), list) else []
    doc = {
        "schema_version": SCHEMA_VERSION,
        "cluster_name": cluster_name,
        "site_name": site_name,
        "bp_version": bp_version,
        "image_name": image_name,
        "image_build": _image_build(image),
        "os_release": _text(image, "os_release"),
        "recorded_at": stamp,
        "recorded_by": recorded_by,
        "history": [*prev_history, entry],
    }
    atomic_write(Path(path), json.dumps(doc, ensure_ascii=False, indent=2) + "\n", 0o644)
    return doc, True
