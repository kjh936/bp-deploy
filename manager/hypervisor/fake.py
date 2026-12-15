# ruff: noqa: E501  (Korean messages count as double width)
"""In-memory Hypervisor for tests. No network, no files."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from ..errors import ManagerError
from .base import ConnectionInfo, CreatedResource, Hypervisor, HypervisorConfig, ProgressFn, VmSpec


class FakeHypervisor(Hypervisor):
    def __init__(self, config: HypervisorConfig, password: str | None = None, **overrides: Any) -> None:
        self.config = config
        self._password = password
        self.fingerprint = overrides.get("fingerprint", "SHA256:fakefingerprint")
        self.reachable = overrides.get("reachable", True)
        self.cpu_avx = overrides.get("cpu_avx", True)
        self.free_disk_gb = overrides.get("free_disk_gb", 1000.0)
        self.free_memory_gb = overrides.get("free_memory_gb", 256.0)
        self.images: dict[str, str] = {}  # target -> sha256
        self.vms: dict[str, VmSpec] = {}
        self.powered: set[str] = set()
        self.deleted: list[tuple[str, str]] = []
        self.deleted_checks: list[tuple[str, str, str, str]] = []  # (kind, ref, instance_uuid, name) as cleanup passed them
        self.fail_create_for: set[str] = set()  # hostnames whose create_vm raises
        self.on_create: Callable[[VmSpec], None] | None = None  # test hook, called before anything is made
        self._counter = 0
        self.uploads_image = config.kind == "kvm"  # like the real classes: VMware sends the OVA with each VM
        self.supports_anti_affinity = config.kind == "vcenter"
        self.rules: list[tuple[str, str, list[str]]] = []
        self.fail_rule = False
        self.detached: list[tuple[str, str]] = []
        self.existing_vm_names: set[str] = set()  # VMs somebody else made; create_vm must refuse the same name
        self.credential_uses = 0  # calls that used the account (must stay 0 before trust)
        self.probes = 0

    def _need_reachable(self) -> None:
        if not self.reachable:
            raise ManagerError(
                502,
                "hypervisor_unreachable",
                f"{self.config.address}:{self.config.port}에 연결하지 못했습니다.",
                "주소와 방화벽을 확인하세요.",
            )

    def _kind(self) -> str:
        return "ssh" if self.config.kind == "kvm" else "x509"

    def probe_fingerprint(self) -> tuple[str, str]:
        self._need_reachable()
        self.probes += 1
        return self.fingerprint, self._kind()

    def info(self) -> ConnectionInfo:
        self._need_reachable()
        self.credential_uses += 1
        return ConnectionInfo(
            fingerprint=self.fingerprint,
            fingerprint_kind=self._kind(),
            version="fake-1.0",
            free_disk_gb=self.free_disk_gb,
            free_memory_gb=self.free_memory_gb,
            standalone_esxi=self.config.kind == "esxi",
            cpu_avx=self.cpu_avx,
        )

    def inventory(self) -> dict[str, Any]:
        self._need_reachable()
        self.credential_uses += 1
        return {
            "hosts": [self.config.address],
            "clusters": [],
            "datastores": [{"name": "datastore1", "free_gb": self.free_disk_gb}],
            "networks": ["br0"],
            "pools": ["default"],
        }

    def has_image(self, target: str, sha256: str) -> bool:
        return self.images.get(target) == sha256

    def upload_image(self, local_path: str, target: str, sha256: str, progress: ProgressFn) -> CreatedResource:
        self._need_reachable()
        progress(100, "upload")
        self.images[target] = sha256
        return CreatedResource("image", f"img-{sha256[:8]}", f"img-{sha256[:8]}", target)

    def register_local_image(self, local_path: str, target: str, sha256: str) -> str:
        return local_path

    def create_anti_affinity_rule(self, cluster: str, name: str, vm_refs: list[str]) -> CreatedResource:
        if self.fail_rule:
            raise ManagerError(502, "vmware_api_error", "DRS 규칙 만들기에 실패했습니다.", "권한을 확인하세요.")
        self.rules.append((cluster, name, list(vm_refs)))
        return CreatedResource("drs_rule", name, f"{cluster}|{name}", f"cluster:{cluster}")

    def planned_resources(self, spec: VmSpec) -> list[CreatedResource]:
        h = spec.hostname
        loc = "pool:default"
        if self.config.kind != "kvm":
            out = []
            if spec.input_mode == "seed_iso":
                out.append(CreatedResource("seed_iso", f"seed-{h}.iso", f"dc1|[ds1] bp-seed/seed-{h}.iso", "datastore:ds1"))
            return out + [CreatedResource("vm", h, "", "datastore:ds1")]
        return [
            CreatedResource("disk", f"{h}-os.qcow2", f"/fake/{h}-os.qcow2", loc),
            CreatedResource("disk", f"{h}-data.qcow2", f"/fake/{h}-data.qcow2", loc),
            CreatedResource("seed_iso", f"seed-{h}.iso", f"/fake/seed-{h}.iso", loc),
            CreatedResource("vm", h, "", loc),
        ]

    def create_vm(self, spec: VmSpec, on_created: Callable[[CreatedResource], None]) -> str:
        self._need_reachable()
        if self.on_create is not None:
            self.on_create(spec)
        if spec.hostname in self.existing_vm_names:
            raise ManagerError(409, "vm_exists", f"같은 이름({spec.hostname})의 VM이 이미 있습니다.", "호스트명을 바꾸세요.")
        self._counter += 1
        ref = f"fake-vm-{self._counter}"
        planned = self.planned_resources(spec)
        for res in planned[:-1] if self.config.kind != "kvm" else planned[:3]:
            on_created(res)
        if spec.hostname in self.fail_create_for:
            raise ManagerError(502, "kvm_command_failed", "KVM 호스트에서 VM 등록에 실패했습니다.", "libvirt 상태를 확인하세요.")
        on_created(CreatedResource("vm", spec.hostname, ref, planned[-1].location, "" if self.config.kind == "kvm" else f"uuid-{ref}"))
        self.vms[ref] = spec
        return ref

    def detach_seed_iso(self, vm_ref: str, iso_ref: str) -> None:
        self.detached.append((vm_ref, iso_ref))

    def power_on(self, ref: str) -> None:
        self.powered.add(ref)

    def vm_stage(self, ref: str) -> str:
        return "power_on" if ref in self.powered else "disk"

    def vm_address(self, ref: str) -> str | None:
        return None

    def delete_resource(self, kind: str, ref: str, instance_uuid: str = "", name: str = "") -> None:
        self.deleted_checks.append((kind, ref, instance_uuid, name))
        self.deleted.append((kind, ref))
        self.vms.pop(ref, None)
