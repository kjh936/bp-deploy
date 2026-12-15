"""Hypervisor interface and implementations."""

from __future__ import annotations

from ..errors import ManagerError
from .base import Hypervisor, HypervisorConfig


def default_factory(config: HypervisorConfig, password: str | None) -> Hypervisor:
    """Real KVM/VMware classes are added in stage 2 and 3."""
    raise ManagerError(
        501,
        "not_implemented",
        f"{config.kind} 하이퍼바이저 연결은 아직 구현되지 않았습니다.",
        "다음 단계 구현 후 사용할 수 있습니다.",
    )
