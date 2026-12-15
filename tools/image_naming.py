# ruff: noqa: E501  (Korean messages count as double width)
"""Image file naming rule: bp-<BP version>-ol<OS minor>-b<build> (design "파일 이름 규칙").

Example: bp-5.x.y-ol9.6-b03.  The qcow2 and the OVA of one build share this base name.
Python 3.9 compatible, standard library only.
"""

from __future__ import annotations

import re
from typing import NamedTuple

NAME_RE = re.compile(r"^bp-(?P<bp_version>[0-9A-Za-z][0-9A-Za-z._+~-]*?)-ol(?P<os_release>[0-9]+\.[0-9]+)-b(?P<build>[0-9]+)$")
_VERSION_RE = re.compile(r"^[0-9A-Za-z][0-9A-Za-z._+~]*$")
_OS_RE = re.compile(r"^[0-9]+\.[0-9]+$")
_BUILD_RE = re.compile(r"^b?([0-9]+)$")


class ImageName(NamedTuple):
    bp_version: str
    os_release: str
    build: str  # normalized, e.g. "b03"

    @property
    def base(self) -> str:
        return f"bp-{self.bp_version}-ol{self.os_release}-{self.build}"


def normalize_build(build: object) -> str:
    """Return the build tag ("b03") from 3, "3", "03" or "b03". Two digits minimum."""
    match = _BUILD_RE.match(str(build).strip().lower())
    if not match:
        raise ValueError(f"빌드 번호 형식이 올바르지 않습니다: {build!r} (예: b03)")
    return f"b{int(match.group(1)):02d}"


def make_image_name(bp_version: object, os_release: object, build: object) -> ImageName:
    version = str(bp_version).strip()
    os_text = str(os_release).strip()
    if not _VERSION_RE.match(version):
        raise ValueError(f"BP 버전 형식이 올바르지 않습니다: {version!r} (예: 5.x.y)")
    if not _OS_RE.match(os_text):
        raise ValueError(f"OS 부버전 형식이 올바르지 않습니다: {os_text!r} (예: 9.6)")
    return ImageName(version, os_text, normalize_build(build))


def parse_image_name(name: str) -> ImageName | None:
    """Parse a file or base name (extension allowed). None when it does not follow the rule."""
    base = re.sub(r"(\.(qcow2|ova|ovf|vmdk|sha256|mf))+$", "", name.rsplit("/", 1)[-1])
    match = NAME_RE.match(base)
    if not match:
        return None
    return ImageName(match.group("bp_version"), match.group("os_release"), "b" + match.group("build"))


def image_file(name: ImageName, ext: str) -> str:
    return "{}.{}".format(name.base, ext.lstrip("."))


def add_name_arguments(parser) -> None:  # type: ignore[no-untyped-def]
    """Shared CLI arguments of export-qcow2 and export-ova."""
    parser.add_argument("--bp-version", required=True, help="BP 버전 (예: 5.x.y)")
    parser.add_argument("--os-release", required=True, help="OL 부버전 (예: 9.6)")
    parser.add_argument("--build", required=True, help="빌드 번호 (예: b03 또는 3)")
