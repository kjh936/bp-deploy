"""Hypervisor interface. Real KVM (paramiko) and VMware (pyVmomi) classes come in stage 2 and 3.

Everything the deploy code needs from a hypervisor goes through this class, so tests use
FakeHypervisor. Implementations must never log or return the password.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

KINDS = ("kvm", "esxi", "vcenter")


@dataclass
class HypervisorConfig:
    id: str
    kind: str  # kvm | esxi | vcenter
    address: str
    port: int
    username: str
    trusted_fingerprint: str | None = None


@dataclass
class ConnectionInfo:
    """Result of info(). fingerprint is shown to the person on first connect."""

    fingerprint: str
    fingerprint_kind: str  # ssh | x509
    version: str
    free_disk_gb: float
    free_memory_gb: float
    standalone_esxi: bool = False
    cpu_avx: bool | None = None


@dataclass
class VmSpec:
    slot: str
    hostname: str
    vcpu: int
    memory_gb: int
    data_disk_gb: int
    full_copy: bool
    placement: dict[str, Any] = field(default_factory=dict)
    image_ref: str = ""
    seed_iso: bytes | None = field(default=None, repr=False)  # the ISO may hold the site passphrase (D-43)
    # VMware only (stage 3). input_mode: how the VM gets its input: ovf_properties (vCenter), seed_iso, guestinfo.
    topology: str = ""
    # add-node: catalog slot this server copies. Deployment option and guestinfo marker use it (the new slot has none).
    template: str = ""
    input_mode: str = "seed_iso"
    # OVF property values or guestinfo.bp.<key> values (keys like "bp.hostname"). May hold the site passphrase.
    properties: dict[str, str] = field(default_factory=dict, repr=False)


@dataclass
class CreatedResource:
    """One thing the hypervisor made. The manager writes it to deploy-ledger.json."""

    kind: str  # vm | disk | seed_iso | image | drs_rule
    name: str
    ref: str  # id given by the hypervisor (deletion uses ref, never the name)
    location: str
    instance_uuid: str = ""  # VMware vm only: config.instanceUuid, checked with ref before Destroy


ProgressFn = Callable[[int, str], None]


class Hypervisor(ABC):
    config: HypervisorConfig
    # False for VMware: the OVA is sent with every VM (ImportVApp), nothing stays on the host between VMs.
    uploads_image: bool = True
    supports_anti_affinity: bool = False
    # Set by the caller before create_vm to get byte-level progress (percent, step text) inside one VM.
    on_progress: ProgressFn | None = None

    @abstractmethod
    def probe_fingerprint(self) -> tuple[str, str]:
        """Return (fingerprint, kind "ssh"|"x509") WITHOUT logging in (D-33).

        Reads only the SSH host key or TLS certificate. No credentials may be sent: the
        other side is not yet confirmed by the person. Raises ManagerError(code="hypervisor_unreachable").
        """

    @abstractmethod
    def info(self) -> ConnectionInfo:
        """Log in and read version and free resources. Call only after the fingerprint is trusted.

        Implementations must check that the presented fingerprint equals config.trusted_fingerprint
        before sending credentials.
        """

    @abstractmethod
    def inventory(self) -> dict[str, Any]:
        """{"hosts", "clusters", "datastores": [{"name", "free_gb"}], "networks", "pools"}"""

    @abstractmethod
    def has_image(self, target: str, sha256: str) -> bool:
        """True if an image with this checksum already sits in the target pool or datastore."""

    @abstractmethod
    def upload_image(self, local_path: str, target: str, sha256: str, progress: ProgressFn) -> CreatedResource:
        """Upload once and verify the SHA-256. Returns the resource for the ledger."""

    def image_location(self, target: str, sha256: str) -> str:
        """Reference passed to create_vm as VmSpec.image_ref (a path for KVM). Optional override."""
        return f"{target}/{sha256}"

    def register_local_image(self, local_path: str, target: str, sha256: str) -> str:
        """For hypervisors with uploads_image False: check the local file and return the image_ref for create_vm."""
        return self.image_location(target, sha256)

    @abstractmethod
    def create_vm(self, spec: VmSpec, on_created: Callable[[CreatedResource], None]) -> str:
        """Create disks and the VM and return the VM ref.

        on_created is called for every resource right after it exists so the caller can keep
        the ledger current (the caller writes state "creating" before and "created" after).
        """

    def planned_resources(self, spec: VmSpec) -> list[CreatedResource]:
        """What create_vm will make, with ref known in advance (disk and ISO paths; "" for the VM itself).

        The caller writes these to the ledger as "creating" BEFORE create_vm (state.md section 6).
        TODO(lead): optional method added in stage 2 (not in the stage 1 abstract class).
        """
        return []

    def create_anti_affinity_rule(self, cluster: str, name: str, vm_refs: list[str]) -> CreatedResource:
        """VM-VM separation rule (vCenter DRS). Optional; only when supports_anti_affinity."""
        raise NotImplementedError

    def detach_seed_iso(self, vm_ref: str, iso_ref: str) -> None:  # noqa: B027 - optional hook
        """Eject the seed ISO from the VM's CD-ROM so the file can be deleted (it may hold the passphrase, D-43)."""

    @abstractmethod
    def power_on(self, ref: str) -> None: ...

    @abstractmethod
    def vm_stage(self, ref: str) -> str:
        """pending | disk | power_on | firstboot | done | failed (hypervisor-side view only)."""

    @abstractmethod
    def vm_address(self, ref: str) -> str | None:
        """IP seen by the hypervisor (virsh domifaddr, VMware Tools), or None."""

    @abstractmethod
    def delete_resource(self, kind: str, ref: str, instance_uuid: str = "", name: str = "") -> None:
        """Delete one resource found by ref. Called only for ledger entries after confirmation.

        For a VM, implementations that can (VMware) also compare instance_uuid and name with the object behind ref and
        raise ManagerError instead of destroying a different VM that got the same ref.
        """

    def close(self) -> None:  # noqa: B027 - optional hook
        """Release connections."""


# (config, password, trusted fingerprint) -> Hypervisor. The password stays in memory only.
HypervisorFactory = Callable[[HypervisorConfig, str | None], Hypervisor]
