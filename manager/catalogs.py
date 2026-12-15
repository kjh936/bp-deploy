"""Reads catalog/*.yaml (shared constants owned by the lead). Read only."""

from __future__ import annotations

import sys
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml


def catalog_dir() -> Path:
    bundled = getattr(sys, "_MEIPASS", None)  # PyInstaller
    if bundled:
        return Path(bundled) / "catalog"
    return Path(__file__).resolve().parent.parent / "catalog"


@lru_cache(maxsize=None)
def load(name: str) -> dict[str, Any]:
    with open(catalog_dir() / f"{name}.yaml", encoding="utf-8") as f:
        data = yaml.safe_load(f)
    return data if isinstance(data, dict) else {}


def topologies() -> dict[str, Any]:
    return load("topologies")


def presets() -> dict[str, Any]:
    return load("presets")
