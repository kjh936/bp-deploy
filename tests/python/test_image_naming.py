"""Image file naming rule bp-<BP version>-ol<OS>-b<build> (stage 1, image)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))

import image_naming  # noqa: E402


def test_design_example() -> None:
    name = image_naming.make_image_name("5.x.y", "9.6", "b03")
    assert name.base == "bp-5.x.y-ol9.6-b03"
    assert image_naming.image_file(name, "ova") == "bp-5.x.y-ol9.6-b03.ova"
    assert image_naming.image_file(name, ".qcow2") == "bp-5.x.y-ol9.6-b03.qcow2"


@pytest.mark.parametrize("raw", [3, "3", "03", "b3", "B03", "b03"])
def test_build_is_normalized(raw: object) -> None:
    assert image_naming.normalize_build(raw) == "b03"


def test_large_build_numbers_keep_all_digits() -> None:
    assert image_naming.normalize_build(123) == "b123"


@pytest.mark.parametrize("bad", ["", "x", "b", "-1", "3.5"])
def test_bad_build(bad: str) -> None:
    with pytest.raises(ValueError):
        image_naming.normalize_build(bad)


@pytest.mark.parametrize(("version", "os_release"), [("", "9.6"), ("5 x", "9.6"), ("5.x.y", "9"), ("5.x.y", "ol9.6")])
def test_bad_parts(version: str, os_release: str) -> None:
    with pytest.raises(ValueError):
        image_naming.make_image_name(version, os_release, "b01")


def test_parse_round_trip() -> None:
    for ext in ("qcow2", "ova", "ovf", "qcow2.sha256", "ova.sha256"):
        parsed = image_naming.parse_image_name("/x/y/bp-5.7.1-ol9.6-b12." + ext)
        assert parsed == image_naming.ImageName("5.7.1", "9.6", "b12")
        assert parsed.base == "bp-5.7.1-ol9.6-b12"


def test_parse_rejects_other_names() -> None:
    assert image_naming.parse_image_name("random.qcow2") is None
    assert image_naming.parse_image_name("bp-5.x.y-b03.ova") is None
