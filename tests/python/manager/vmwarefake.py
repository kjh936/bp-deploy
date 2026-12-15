# ruff: noqa: E501
"""Fake pyVmomi managed objects. Data objects (specs, devices) are the real pyVmomi types; only managed objects
are faked, as subclasses of the real classes so typed fields accept them. No network anywhere."""

from __future__ import annotations

import io
import tarfile
from types import SimpleNamespace
from typing import Any

from pyVmomi import vim

from manager.hypervisor.base import HypervisorConfig
from manager.hypervisor.vmware import Session, VmwareHypervisor

FP = "SHA256:" + ":".join(["AB"] * 32)
OPTIONS = ["single-aio", "single-aio-full", "ha6-lab-app1", "ha6-lab-db1", "ha6-lab-db2", "ha6-lab-rtp1"]


def fake(base: type, moid: str, **props: Any) -> Any:
    """Instance of a subclass of `base` whose properties are fixed values (callables stay callable)."""
    ns = {k: property(lambda self, v=v: v) for k, v in props.items()}
    return type("Fake" + base.__name__, (base,), ns)(moid)


def ovf_text(options: list[str] = OPTIONS) -> str:
    cfg = "".join(f'<Configuration ovf:id="{o}"><Label>{o}</Label></Configuration>' for o in options)
    return f'<?xml version="1.0"?><Envelope xmlns:ovf="x"><DeploymentOptionSection>{cfg}</DeploymentOptionSection></Envelope>'


def make_ova(path: Any, options: list[str] = OPTIONS, disk: bytes = b"D" * 5000) -> str:
    with tarfile.open(path, "w") as tar:
        for name, data in (("bp.ovf", ovf_text(options).encode()), ("bp-disk1.vmdk", disk)):
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return str(path)


class Task:
    def __init__(self, result: Any = None, error: str | None = None, on_run: Any = None) -> None:
        self.info = SimpleNamespace(
            state="error" if error else "success", result=result,
            error=SimpleNamespace(msg=error) if error else None,
        )  # fmt: skip
        if on_run:
            on_run()


class Lease:
    def __init__(self, vm: Any, urls: list[Any], state: str = "ready", error: str | None = None) -> None:
        self.state = state
        self.error = SimpleNamespace(msg=error) if error else None
        self.info = SimpleNamespace(entity=vm, deviceUrl=urls)
        self.progress: list[int] = []
        self.completed = False
        self.aborted = False

    def HttpNfcLeaseProgress(self, pct: int) -> None:  # noqa: N802
        self.progress.append(pct)

    def HttpNfcLeaseComplete(self) -> None:  # noqa: N802
        self.completed = True

    def HttpNfcLeaseAbort(self) -> None:  # noqa: N802
        self.aborted = True


class Cloud:
    """One fake vSphere. kind: "vcenter" (cluster c1 with hosts esx1, esx2) or "esxi" (one host, no cluster)."""

    def __init__(self, kind: str = "vcenter", existing_vms: tuple[str, ...] = ()) -> None:
        self.kind = kind
        self.calls: list[tuple[str, Any]] = []
        self.created_vms: list[Any] = []
        self.rules: list[Any] = []
        self.destroyed: list[str] = []
        self.powered: dict[str, str] = {}
        self.files_deleted: list[tuple[str, str]] = []
        self.import_error: str | None = None
        self.lease_error: str | None = None
        self._n = 100
        self.vms: list[Any] = [self._vm(f"vm-{i}", n, "poweredOn") for i, n in enumerate(existing_vms, start=1)]
        self.network = fake(vim.Network, "network-1", name="pg-mgmt")
        self.ds = fake(
            vim.Datastore, "datastore-1", name="ds1",
            summary=SimpleNamespace(freeSpace=500 << 30, accessible=True),
        )  # fmt: skip
        self.pool = fake(vim.ResourcePool, "resgroup-1", name="Resources")
        self._build()

    # ---- objects -------------------------------------------------------------------------------------------------
    def _vm(self, moid: str, name: str, power: str = "poweredOff", devices: list[Any] | None = None) -> Any:
        cloud = self
        state = {"power": power}

        def power_on() -> Task:
            return Task(on_run=lambda: (state.update(power="poweredOn"), cloud.powered.__setitem__(moid, "on")))

        def power_off() -> Task:
            return Task(on_run=lambda: state.update(power="poweredOff"))

        def destroy() -> Task:
            return Task(on_run=lambda: (cloud.destroyed.append(moid), cloud.vms.remove(vm)))

        def reconfig(spec: Any) -> Task:
            cloud.calls.append(("reconfig", (moid, spec)))
            return Task(error=cloud.reconfig_error) if getattr(cloud, "reconfig_error", None) else Task()

        vm = fake(
            vim.VirtualMachine, moid, name=name,
            runtime=type("R", (), {"powerState": property(lambda s: state["power"])})(),
            guest=SimpleNamespace(ipAddress="10.0.0.50"),
            config=SimpleNamespace(instanceUuid=f"uuid-{moid}", hardware=SimpleNamespace(device=devices if devices is not None else self.default_devices())),
            PowerOnVM_Task=power_on, PowerOffVM_Task=power_off, Destroy_Task=destroy, ReconfigVM_Task=reconfig,
        )  # fmt: skip
        return vm

    @staticmethod
    def default_devices() -> list[Any]:
        return [
            vim.vm.device.ParaVirtualSCSIController(key=1000, busNumber=0, scsiCtlrUnitNumber=7),
            vim.vm.device.VirtualDisk(key=2000, controllerKey=1000, unitNumber=0),
            vim.vm.device.VirtualIDEController(key=200, busNumber=0),
            vim.vm.device.VirtualCdrom(key=3000, controllerKey=200, unitNumber=0),
        ]

    def _build(self) -> None:
        cloud = self
        self.dc = fake(vim.Datacenter, "datacenter-1", name="dc1" if self.kind == "vcenter" else "ha-datacenter",
                       vmFolder=fake(vim.Folder, "group-v1", name="vm"))  # fmt: skip
        quick = SimpleNamespace(overallMemoryUsage=64 * 1024)
        avx_ecx = "0001:0000:0000:0000:0000:0000:0000:0000"  # bit 28 set
        no_avx_ecx = "0000:0000:0000:0000:0000:0000:0000:0000"
        self.avx_host2 = False if self.kind == "vcenter" else True

        def host(moid: str, name: str, parent: Any, avx: bool) -> Any:
            return fake(
                vim.HostSystem, moid, name=name, parent=parent,
                hardware=SimpleNamespace(
                    memorySize=256 << 30,
                    cpuFeature=[SimpleNamespace(level=1, ecx=avx_ecx if avx else no_avx_ecx)],
                ),
                summary=SimpleNamespace(quickStats=quick),
            )  # fmt: skip

        def import_vapp(spec: Any, folder: Any, host: Any) -> Lease:
            return cloud._import(spec, folder, host)

        self.rule_list: list[Any] = []

        def reconfigure_cluster(spec: Any, modify: bool) -> Task:
            cloud.calls.append(("cluster_reconfig", spec))
            for rs in spec.rulesSpec:
                if rs.operation == "add":
                    rs.info.key = 1000 + len(cloud.rule_list)
                    cloud.rule_list.append(rs.info)
                elif rs.operation == "edit":
                    cloud.rule_list[:] = [rs.info if r.key == rs.info.key else r for r in cloud.rule_list]
                else:
                    cloud.rule_list[:] = [r for r in cloud.rule_list if r.key != rs.removeKey]
            return Task()

        if self.kind == "vcenter":
            cluster_pool = fake(vim.ResourcePool, "resgroup-c1", name="Resources", ImportVApp=import_vapp)
            self.cluster = fake(
                vim.ClusterComputeResource, "domain-c1", name="c1", parent=self.dc, resourcePool=cluster_pool,
                configurationEx=SimpleNamespace(rule=self.rule_list), ReconfigureComputeResource_Task=reconfigure_cluster,
            )  # fmt: skip
            self.hosts = [host("host-1", "esx1", self.cluster, True), host("host-2", "esx2", self.cluster, self.avx_host2)]
            self.clusters = [self.cluster]
        else:
            pool = fake(vim.ResourcePool, "resgroup-h1", name="Resources", ImportVApp=import_vapp)
            cr = fake(vim.ComputeResource, "ha-compute-res", name="esx9", parent=self.dc, resourcePool=pool)
            self.hosts = [host("ha-host", "esx9", cr, True)]
            self.clusters = []

        cloud_ref = self

        def create_view(root: Any, types: list[Any], recursive: bool) -> Any:
            t = types[0]
            table = {
                vim.HostSystem: cloud_ref.hosts, vim.ClusterComputeResource: cloud_ref.clusters,
                vim.Datastore: [cloud_ref.ds], vim.Network: [cloud_ref.network], vim.ResourcePool: [cloud_ref.pool],
                vim.VirtualMachine: cloud_ref.vms, vim.Datacenter: [cloud_ref.dc],
            }
            return SimpleNamespace(view=list(table[t]), Destroy=lambda: None)

        def make_dir(name: str, datacenter: Any, createParentDirectories: bool) -> None:  # noqa: N803
            cloud.calls.append(("mkdir", name))

        def delete_file(name: str, datacenter: Any) -> Task:
            cloud.files_deleted.append((datacenter.name, name))
            return Task()

        self.content = SimpleNamespace(
            about=SimpleNamespace(apiType="VirtualCenter" if self.kind == "vcenter" else "HostAgent", fullName="VMware fake 8.0"),
            rootFolder=object(), viewManager=SimpleNamespace(CreateContainerView=create_view),
            ovfManager=SimpleNamespace(CreateImportSpec=self._create_import_spec),
            fileManager=SimpleNamespace(MakeDirectory=make_dir, DeleteDatastoreFile_Task=delete_file),
        )  # fmt: skip

    # ---- ovf import ----------------------------------------------------------------------------------------------
    def _create_import_spec(self, descriptor: str, pool: Any, datastore: Any, cisp: Any) -> Any:
        self.calls.append(("import_spec", cisp))
        if self.import_error:
            return SimpleNamespace(error=[SimpleNamespace(msg=self.import_error)], importSpec=None, fileItem=[])
        item = SimpleNamespace(deviceId="/vm/disk1", path="bp-disk1.vmdk", create=True, size=5000)
        return SimpleNamespace(error=[], importSpec=SimpleNamespace(name=cisp.entityName), fileItem=[item])

    def _import(self, spec: Any, folder: Any, host: Any) -> Lease:
        self._n += 1
        vm = self._vm(f"vm-{self._n}", spec.name)
        self.vms.append(vm)
        self.created_vms.append(vm)
        url = SimpleNamespace(importKey="/vm/disk1", url="https://*/nfc/abc/disk-0.vmdk", sslThumbprint="aa:" * 19 + "aa")
        lease = Lease(vm, [url], error=self.lease_error, state="error" if self.lease_error else "ready")
        self.lease = lease
        self.calls.append(("import_vapp", (spec.name, folder, host)))
        return lease


class Uploads:
    """Records what the hypervisor tried to send (instead of HTTPS)."""

    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self.fail: Exception | None = None

    def __call__(self, host, port, method, target, headers, stream, size, pin, on_bytes=None):  # type: ignore[no-untyped-def]
        if self.fail:
            raise self.fail
        data = stream.read()
        if on_bytes:
            on_bytes(len(data))
        self.sent.append({
            "host": host, "port": port, "method": method, "target": target, "headers": dict(headers),
            "size": size, "len": len(data), "pin": pin, "data": data,
        })  # fmt: skip


def make_hv(cloud: Cloud, trusted: str | None = FP, password: str = "pw-secret-9") -> tuple[VmwareHypervisor, Uploads, list[tuple]]:
    sent = Uploads()
    connects: list[tuple] = []

    def connect(config: HypervisorConfig, pw: str | None, expected: str) -> Session:
        connects.append((config.address, expected, pw))
        return Session(content=cloud.content, cookie="vmware_soap_session=SECRETCOOKIE")

    cfg = HypervisorConfig("vc-01", cloud.kind, "10.0.0.7", 443, "administrator", trusted)
    hv = VmwareHypervisor(
        cfg, password, connect=connect, probe=lambda a, p: b"der-bytes", send=sent, sleep=lambda s: None
    )  # fmt: skip
    return hv, sent, connects
