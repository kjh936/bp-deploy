# ruff: noqa: E501  (Korean messages count as double width)
"""Hypervisor interface and implementations."""

from __future__ import annotations

from ..errors import ManagerError
from .base import Hypervisor, HypervisorConfig


def default_factory(config: HypervisorConfig, password: str | None) -> Hypervisor:
    """KVM through SSH, ESXi and vCenter through pyVmomi."""
    if config.kind == "kvm":
        from .kvm import KvmHypervisor

        return KvmHypervisor(config, password)
    if config.kind in ("esxi", "vcenter"):
        from .vmware import VmwareHypervisor

        return VmwareHypervisor(config, password)
    raise ManagerError(400, "bad_kind", f"알 수 없는 하이퍼바이저 종류입니다: {config.kind}", "kvm, esxi, vcenter 중에서 고르세요.")
