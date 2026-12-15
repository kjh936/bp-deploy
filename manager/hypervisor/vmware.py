# ruff: noqa: E501  (Korean messages count as double width)
"""VMware (ESXi standalone and vCenter) through the vSphere API (pyVmomi). Design "하이퍼바이저별 배포 방식 / VMware".

- Connection: the TLS certificate is pinned (SHA-256 fingerprint, D-33). No password is sent before the presented
  certificate equals config.trusted_fingerprint; pyVmomi checks the same thumbprint again on its own connection.
- Deploy: OvfManager.CreateImportSpec + ResourcePool.ImportVApp + HttpNfcLease. The deployment option
  ("<topology>-<slot>") and the OVF property values go in the import spec, so nothing is typed in the vCenter wizard.
  ovftool is NOT used and not bundled.
- After the import: vCPU, memory, a data disk, and (ESXi standalone, where OVF properties never reach the VM) the
  per-VM seed ISO on the datastore attached to a CD-ROM, or guestinfo.bp.<key> in extraConfig.
- Deletion works by managed object id (ref), never by name (T-23).

Everything that touches the network is a replaceable function (connect, probe, upload) so unit tests run with fakes.
"""

from __future__ import annotations

import hashlib
import http.client
import io
import re
import socket
import ssl
import tarfile
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote

from pyVmomi import vim, vmodl

from ..errors import ManagerError
from .base import ConnectionInfo, CreatedResource, Hypervisor, HypervisorConfig, ProgressFn, VmSpec

MANAGEMENT_NETWORK = "Management"  # OVF network name (packaging/bp.ovf.j2)
SEED_DIR = "bp-seed"  # datastore folder for the seed ISOs
LEASE_TIMEOUT = 300.0
TASK_TIMEOUT = 1800.0
POLL = 1.0
MAX_DESCRIPTOR_BYTES = 10 * 1024 * 1024
CHUNK = 1 << 20
AVX_BIT = 28  # CPUID leaf 1, ECX


# ---- certificate pinning -------------------------------------------------------------------------------------


def cert_fingerprint(der: bytes) -> str:
    """SHA256:AA:BB:... (uppercase, colon separated) like the vSphere client shows it."""
    digest = hashlib.sha256(der).hexdigest().upper()
    return "SHA256:" + ":".join(digest[i : i + 2] for i in range(0, len(digest), 2))


def thumbprint_hex(fingerprint: str) -> str:
    return fingerprint.split(":", 1)[1].replace(":", "").lower() if fingerprint.upper().startswith("SHA256:") else ""


def probe_certificate(address: str, port: int, timeout: float = 10.0) -> bytes:
    """DER certificate of the endpoint. TLS handshake only: no credential is sent."""
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    try:
        with socket.create_connection((address, port), timeout=timeout) as raw, ctx.wrap_socket(raw) as tls:
            der = tls.getpeercert(binary_form=True)
    except (OSError, ssl.SSLError):
        raise _unreachable(address, port) from None
    if not der:
        raise _unreachable(address, port)
    return der


def _unreachable(address: str, port: int) -> ManagerError:
    return ManagerError(
        502, "hypervisor_unreachable", f"{address}:{port}에 연결하지 못했습니다.", "주소, 포트(443), 방화벽을 확인하세요."
    )


@dataclass
class Session:
    """A logged-in vSphere session. cookie is the session cookie for datastore file uploads (a secret, never logged)."""

    content: Any
    cookie: str = field(default="", repr=False)
    disconnect: Callable[[], None] = lambda: None


def default_connect(config: HypervisorConfig, password: str | None, expected: str) -> Session:
    """Pinned login. The fingerprint check happens before the credentials are sent."""
    der = probe_certificate(config.address, config.port)
    if cert_fingerprint(der) != expected:
        raise ManagerError(
            409, "fingerprint_changed", "하이퍼바이저 인증서 지문이 확인한 값과 다릅니다.",
            "[연결 테스트]에서 지문을 다시 확인하세요. 중간자 공격이거나 인증서가 바뀌었을 수 있습니다.",
        )  # fmt: skip
    from pyVim.connect import Disconnect, SmartConnect

    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE  # replaced by the thumbprint check below (pyVmomi compares it on its own socket)
    try:
        si = SmartConnect(
            host=config.address, port=config.port, user=config.username, pwd=password or "",
            sslContext=ctx, thumbprint=thumbprint_hex(expected),
        )  # fmt: skip
    except vim.fault.InvalidLogin:
        raise ManagerError(
            502, "hypervisor_login_failed", "하이퍼바이저 로그인에 실패했습니다.", "계정과 비밀번호를 확인하세요."
        ) from None
    except (OSError, ssl.SSLError, vmodl.MethodFault, http.client.HTTPException):
        raise _unreachable(config.address, config.port) from None
    cookie = str(getattr(si._stub, "cookie", "") or "").split(";", 1)[0].strip()  # noqa: SLF001
    return Session(content=si.RetrieveContent(), cookie=cookie, disconnect=lambda: Disconnect(si))


# ---- HTTPS transfers (NFC lease and datastore files) -----------------------------------------------------------


def https_send(
    host: str, port: int, method: str, target: str, headers: dict[str, str], stream: Any, size: int,
    pin: str, on_bytes: Callable[[int], None] | None = None,
) -> None:  # fmt: skip
    """Send `stream` (size bytes) with a pinned TLS peer. pin is a SHA-1 ("aa:bb:..") or SHA-256 hex thumbprint."""
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    conn = http.client.HTTPSConnection(host, port, timeout=600, context=ctx)
    try:
        conn.connect()
        der = conn.sock.getpeercert(binary_form=True)  # type: ignore[union-attr]
        wanted = pin.replace(":", "").lower()
        algo = {40: hashlib.sha1, 64: hashlib.sha256}.get(len(wanted))  # noqa: S324 - vSphere NFC thumbprints are SHA-1
        if algo is None or not der or algo(der).hexdigest() != wanted:
            raise ManagerError(
                409, "fingerprint_changed", "전송 대상 인증서가 알려 준 지문과 다릅니다.", "ESXi 호스트 인증서를 확인하고 다시 시도하세요."
            )  # fmt: skip
        conn.putrequest(method, target)
        for k, v in headers.items():
            conn.putheader(k, v)
        conn.putheader("Content-Length", str(size))
        conn.endheaders()
        sent = 0
        while chunk := stream.read(CHUNK):
            conn.send(chunk)
            sent += len(chunk)
            if on_bytes is not None:
                on_bytes(sent)
        resp = conn.getresponse()
        resp.read()
        if resp.status >= 300:
            raise ManagerError(502, "upload_failed", f"파일 전송이 거부되었습니다(HTTP {resp.status}).", "데이터스토어 권한과 여유 공간을 확인하세요.")
    except (OSError, ssl.SSLError, http.client.HTTPException):
        raise ManagerError(502, "upload_failed", "파일 전송 중 연결이 끊어졌습니다.", "네트워크를 확인하고 다시 시도하세요.") from None
    finally:
        conn.close()


UploadFn = Callable[..., None]


# ---- OVA helpers ------------------------------------------------------------------------------------------------


def read_ova_descriptor(path: str) -> str:
    """Text of the .ovf inside the OVA (a tar file)."""
    try:
        with tarfile.open(path, "r:") as tar:
            for m in tar.getmembers():
                if m.isfile() and m.name.lower().endswith(".ovf"):
                    if m.size > MAX_DESCRIPTOR_BYTES:
                        break
                    f = tar.extractfile(m)
                    if f is not None:
                        return f.read().decode("utf-8")
    except (OSError, tarfile.TarError, UnicodeDecodeError):
        raise ManagerError(422, "bad_ova", "OVA 파일을 읽을 수 없습니다.", "3단계에서 OVA 경로와 파일이 온전한지 확인하세요.") from None
    raise ManagerError(422, "bad_ova", "OVA 안에서 .ovf 설명 파일을 찾지 못했습니다.", "이미지 제작에서 만든 OVA를 쓰세요.")


def ova_option_ids(descriptor: str) -> list[str]:
    """Deployment option ids (Configuration ovf:id) listed in the descriptor."""
    return re.findall(r"<Configuration\b[^>]*?\bovf:id=\"([^\"]+)\"", descriptor)


def option_id(topology: str, slot: str) -> str:
    """Same rule as tools/render_ovf.py option_id()."""
    return f"{topology}-{slot}"


@contextmanager
def _ova_member(path: str, name: str) -> Iterator[tuple[Any, int]]:
    base = name.replace("\\", "/").rsplit("/", 1)[-1]
    with tarfile.open(path, "r:") as tar:
        for m in tar.getmembers():
            if m.isfile() and m.name.replace("\\", "/").rsplit("/", 1)[-1] == base:
                f = tar.extractfile(m)
                if f is None:
                    break
                yield f, m.size
                return
    raise ManagerError(422, "bad_ova", f"OVA 안에 디스크 파일({base})이 없습니다.", "OVA를 다시 만들거나 내려받으세요.")


# ---- the hypervisor --------------------------------------------------------------------------------------------


def _gb(n: float) -> float:
    return round(n / (1 << 30), 1)


def _avx(host: Any) -> bool | None:
    """CPUID leaf 1 ECX bit 28 from HostSystem.hardware.cpuFeature (bit string, MSB first, ':' every 4 bits)."""
    try:
        features = host.hardware.cpuFeature
    except Exception:  # noqa: BLE001 - host not responding: unknown
        return None
    for f in features or []:
        if getattr(f, "level", None) == 1:
            bits = str(getattr(f, "ecx", "")).replace(":", "")
            if len(bits) == 32:
                return bits[31 - AVX_BIT] == "1"
    return None


class VmwareHypervisor(Hypervisor):
    uploads_image = False
    supports_anti_affinity = True

    def __init__(
        self,
        config: HypervisorConfig,
        password: str | None = None,
        *,
        connect: Callable[[HypervisorConfig, str | None, str], Session] = default_connect,
        probe: Callable[[str, int], bytes] = probe_certificate,
        send: UploadFn = https_send,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.config = config
        self._password = password
        self._connect = connect
        self._probe = probe
        self._send = send
        self._sleep = sleep
        self._session: Session | None = None
        self._standalone: bool | None = None

    # ---- connection -----------------------------------------------------------------------------------------------
    def probe_fingerprint(self) -> tuple[str, str]:
        return cert_fingerprint(self._probe(self.config.address, self.config.port)), "x509"

    def _s(self) -> Session:
        if self._session is None:
            if not self.config.trusted_fingerprint:
                raise ManagerError(
                    409, "not_trusted", "지문을 확인하지 않은 하이퍼바이저입니다.", "[연결 테스트] 후 지문을 확인하세요."
                )
            self._session = self._connect(self.config, self._password, self.config.trusted_fingerprint)
        return self._session

    @property
    def content(self) -> Any:
        return self._s().content

    def close(self) -> None:
        if self._session is not None:
            try:
                self._session.disconnect()
            except Exception:  # noqa: BLE001 - closing must never raise
                pass
            self._session = None

    @contextmanager
    def _api(self, what: str) -> Iterator[None]:
        """Turn vSphere faults into the manager's error type. The fault text is cut short and never holds the password."""
        try:
            yield
        except ManagerError:
            raise
        except vim.fault.NoPermission:
            raise ManagerError(502, "vmware_no_permission", f"{what}에 필요한 권한이 없습니다.", "하이퍼바이저 계정의 역할(권한)을 확인하세요.") from None
        except vmodl.MethodFault as e:
            msg = (getattr(e, "msg", "") or type(e).__name__)[:200]
            raise ManagerError(502, "vmware_api_error", f"{what}에 실패했습니다: {msg}", "vSphere의 작업 기록과 권한을 확인하세요.") from None
        except (OSError, http.client.HTTPException):
            raise _unreachable(self.config.address, self.config.port) from None

    def _is_standalone(self) -> bool:
        if self._standalone is None:
            self._standalone = getattr(self.content.about, "apiType", "") == "HostAgent"
        return self._standalone

    # ---- inventory --------------------------------------------------------------------------------------------------
    def _objects(self, vim_type: Any) -> list[Any]:
        view = self.content.viewManager.CreateContainerView(self.content.rootFolder, [vim_type], True)
        try:
            return list(view.view)
        finally:
            view.Destroy()

    def info(self) -> ConnectionInfo:
        with self._api("하이퍼바이저 정보 조회"):
            about = self.content.about
            hosts = self._objects(vim.HostSystem)
            datastores = self._objects(vim.Datastore)
            free_disk = sum(float(d.summary.freeSpace or 0) for d in datastores if getattr(d.summary, "accessible", True))
            free_mem = 0.0
            for h in hosts:
                total = float(h.hardware.memorySize or 0)
                used = float(getattr(h.summary.quickStats, "overallMemoryUsage", 0) or 0) * (1 << 20)
                free_mem += max(total - used, 0.0)
            flags = [_avx(h) for h in hosts]
            avx: bool | None = None
            if flags and all(f is not None for f in flags):
                avx = all(flags)
            elif any(f is False for f in flags):
                avx = False
            return ConnectionInfo(
                fingerprint=self.config.trusted_fingerprint or "",
                fingerprint_kind="x509",
                version=str(getattr(about, "fullName", "") or getattr(about, "version", "")),
                free_disk_gb=_gb(free_disk),
                free_memory_gb=_gb(free_mem),
                standalone_esxi=self._is_standalone(),
                cpu_avx=avx,
            )

    def inventory(self) -> dict[str, Any]:
        with self._api("인벤토리 조회"):
            return {
                "datacenters": sorted(str(d.name) for d in self._objects(vim.Datacenter)),
                "hosts": sorted(str(h.name) for h in self._objects(vim.HostSystem)),
                "clusters": sorted(str(c.name) for c in self._objects(vim.ClusterComputeResource)),
                "datastores": [
                    {"name": str(d.name), "free_gb": _gb(float(d.summary.freeSpace or 0))}
                    for d in sorted(self._objects(vim.Datastore), key=lambda d: str(d.name))
                ],
                "networks": sorted({str(n.name) for n in self._objects(vim.Network)}),
                "pools": sorted(str(p.name) for p in self._objects(vim.ResourcePool)),
            }

    # ---- image -------------------------------------------------------------------------------------------------------
    def has_image(self, target: str, sha256: str) -> bool:
        return True  # nothing is stored on the host: the OVA goes with each VM

    def image_location(self, target: str, sha256: str) -> str:
        return f"ova:{sha256[:16]}"

    def upload_image(self, local_path: str, target: str, sha256: str, progress: ProgressFn) -> CreatedResource:
        raise ManagerError(500, "internal_error", "VMware는 이미지를 따로 올리지 않습니다.", "로그를 확인하세요.")

    def register_local_image(self, local_path: str, target: str, sha256: str) -> str:
        descriptor = read_ova_descriptor(local_path)
        if not ova_option_ids(descriptor):
            raise ManagerError(
                422, "bad_ova", "이 OVA에는 배포 옵션(토폴로지/슬롯)이 없습니다.",
                "이미지 제작 B90에서 만든 OVA(packaging/bp.ovf.j2)를 쓰세요.",
            )  # fmt: skip
        return local_path  # image_ref = the local OVA path

    # ---- placement -----------------------------------------------------------------------------------------------------
    @staticmethod
    def _by_name(items: list[Any], name: str, label: str) -> Any:
        for it in items:
            if str(it.name) == name:
                return it
        raise ManagerError(422, "placement_not_found", f"{label} '{name}'을(를) 하이퍼바이저에서 찾을 수 없습니다.", "5단계에서 인벤토리에 있는 이름을 고르세요.")

    @staticmethod
    def _datacenter_of(obj: Any) -> Any:
        node = obj
        for _ in range(32):
            if hasattr(node, "vmFolder"):
                return node
            node = getattr(node, "parent", None)
            if node is None:
                break
        raise ManagerError(502, "vmware_api_error", "데이터센터를 찾지 못했습니다.", "인벤토리 구조를 확인하세요.")

    def _target(self, placement: dict[str, Any]) -> dict[str, Any]:
        """Resolve names to objects: host (or None), resource pool, datastore, network, datacenter, folder."""
        hosts = self._objects(vim.HostSystem)
        host = cluster = None
        if placement.get("host"):
            host = self._by_name(hosts, str(placement["host"]), "ESXi 호스트")
            pool = host.parent.resourcePool
        elif placement.get("cluster"):
            cluster = self._by_name(self._objects(vim.ClusterComputeResource), str(placement["cluster"]), "클러스터")
            pool = cluster.resourcePool
        elif self._is_standalone() and len(hosts) == 1:
            host = hosts[0]
            pool = host.parent.resourcePool
        else:
            raise ManagerError(422, "placement_missing", "VM을 놓을 ESXi 호스트 또는 클러스터가 지정되지 않았습니다.", "5단계에서 호스트나 클러스터를 입력하세요.")
        ds_name = placement.get("datastore")
        if not ds_name:
            raise ManagerError(422, "placement_missing", "데이터스토어가 지정되지 않았습니다.", "5단계에서 데이터스토어를 고르세요.")
        datastore = self._by_name(self._objects(vim.Datastore), str(ds_name), "데이터스토어")
        net_name = placement.get("network")
        if not net_name:
            raise ManagerError(422, "placement_missing", "네트워크(포트그룹)가 지정되지 않았습니다.", "5단계에서 포트그룹을 고르세요.")
        network = self._by_name(self._objects(vim.Network), str(net_name), "네트워크")
        dc = self._datacenter_of(host or cluster)
        return {
            "host": host, "cluster": cluster, "pool": pool, "datastore": datastore, "network": network,
            "datacenter": dc, "folder": dc.vmFolder,
        }  # fmt: skip

    # ---- planned resources (ledger) ---------------------------------------------------------------------------------------
    @staticmethod
    def seed_path(datastore: str, hostname: str) -> str:
        return f"[{datastore}] {SEED_DIR}/seed-{hostname}.iso"

    def planned_resources(self, spec: VmSpec) -> list[CreatedResource]:
        out: list[CreatedResource] = []
        ds = str(spec.placement.get("datastore") or "")
        loc = f"datastore:{ds}"
        if spec.input_mode == "seed_iso":
            # ref stays "" until the file really exists (on_created sets it): a planned path may belong to somebody else's file
            out.append(CreatedResource("seed_iso", f"seed-{spec.hostname}.iso", "", loc))
        out.append(CreatedResource("vm", spec.hostname, "", loc))
        return out

    # ---- create -----------------------------------------------------------------------------------------------------------------
    def _progress(self, pct: int, step: str) -> None:
        if self.on_progress is not None:
            self.on_progress(pct, step)

    def _wait_task(self, task: Any, what: str) -> Any:
        waited = 0.0
        while True:
            state = str(task.info.state)
            if state == "success":
                return task.info.result
            if state == "error":
                err = task.info.error
                msg = (getattr(err, "msg", "") or type(err).__name__)[:200]
                raise ManagerError(502, "vmware_task_failed", f"{what}에 실패했습니다: {msg}", "vSphere의 작업 기록을 확인하세요.")
            if waited >= TASK_TIMEOUT:
                raise ManagerError(504, "vmware_task_timeout", f"{what}이(가) 너무 오래 걸립니다.", "vSphere에서 작업 상태를 확인하세요.")
            self._sleep(POLL)
            waited += POLL

    def _wait_lease(self, lease: Any) -> None:
        waited = 0.0
        while True:
            state = str(lease.state)
            if state == "ready":
                return
            if state == "error":
                msg = (getattr(lease.error, "msg", "") or "알 수 없는 오류")[:200]
                raise ManagerError(502, "vmware_import_failed", f"OVA 가져오기가 거부되었습니다: {msg}", "데이터스토어 여유 공간, 네트워크 이름, 권한을 확인하세요.")
            if waited >= LEASE_TIMEOUT:
                raise ManagerError(504, "vmware_import_timeout", "OVA 가져오기 준비가 시간 안에 끝나지 않았습니다.", "하이퍼바이저 상태를 확인하세요.")
            self._sleep(POLL)
            waited += POLL

    def _existing_vm(self, name: str) -> bool:
        return any(str(v.name) == name for v in self._objects(vim.VirtualMachine))

    def create_vm(self, spec: VmSpec, on_created: Callable[[CreatedResource], None]) -> str:
        with self._api(f"{spec.hostname} VM 만들기"):
            return self._create_vm(spec, on_created)

    def _create_vm(self, spec: VmSpec, on_created: Callable[[CreatedResource], None]) -> str:
        if self._existing_vm(spec.hostname):
            # T-23: never touch a VM we did not create. Stop before anything is made.
            raise ManagerError(
                409, "vm_exists", f"같은 이름({spec.hostname})의 VM이 이미 있습니다.",
                "이 도구가 만들지 않은 VM은 건드리지 않습니다. 호스트명을 바꾸거나 기존 VM을 직접 정리하세요.",
            )  # fmt: skip
        descriptor = read_ova_descriptor(spec.image_ref)
        opt = option_id(spec.topology, spec.template or spec.slot)  # add-node: the new slot has no option of its own
        if opt not in ova_option_ids(descriptor):
            raise ManagerError(
                422, "no_deployment_option", f"OVA에 배포 옵션 '{opt}'이(가) 없습니다.",
                "이미지의 catalog 버전과 배포 관리자의 catalog가 같은지 확인하세요.",
            )  # fmt: skip
        t = self._target(spec.placement)
        cisp = vim.OvfManager.CreateImportSpecParams(
            entityName=spec.hostname, deploymentOption=opt, diskProvisioning="thin",
            networkMapping=[vim.OvfManager.NetworkMapping(name=MANAGEMENT_NETWORK, network=t["network"])],
        )  # fmt: skip
        if t["host"] is not None:
            cisp.hostSystem = t["host"]
        if spec.input_mode == "ovf_properties":
            cisp.propertyMapping = [vim.KeyValue(key=k, value=v) for k, v in spec.properties.items()]
        result = self.content.ovfManager.CreateImportSpec(descriptor, t["pool"], t["datastore"], cisp)
        if getattr(result, "error", None):
            first = (getattr(result.error[0], "msg", "") or "")[:200]
            raise ManagerError(422, "ovf_import_spec_failed", f"OVA 가져오기 설정이 거부되었습니다: {first}", "배포 옵션, 네트워크, OVF 속성 값을 확인하세요.")
        lease = t["pool"].ImportVApp(spec=result.importSpec, folder=t["folder"], host=t["host"])
        try:
            self._wait_lease(lease)
            vm = lease.info.entity  # exists from here: the ledger must know it before the upload starts
            uuid = str(getattr(getattr(vm, "config", None), "instanceUuid", "") or "")
            on_created(CreatedResource("vm", spec.hostname, str(vm._moId), f"datastore:{t['datastore'].name}", uuid))  # noqa: SLF001
            self._upload_disks(lease, result.fileItem, spec.image_ref, spec.hostname)
            lease.HttpNfcLeaseComplete()
        except BaseException:
            try:
                lease.HttpNfcLeaseAbort()  # vCenter removes the half-made VM itself
            except Exception:  # noqa: BLE001
                pass
            raise
        self._progress(90, f"{spec.hostname}: 사양 설정")
        self._reconfigure(vm, spec, t, on_created)
        return str(vm._moId)  # noqa: SLF001

    def _upload_disks(self, lease: Any, file_items: list[Any], ova_path: str, hostname: str) -> None:
        urls = {u.importKey: u for u in lease.info.deviceUrl}
        total = sum(int(getattr(fi, "size", 0) or 0) for fi in file_items) or 1
        done = 0
        for fi in file_items:
            dev = urls.get(fi.deviceId)
            if dev is None:
                raise ManagerError(502, "vmware_import_failed", "가져오기 서버가 디스크 전송 주소를 주지 않았습니다.", "다시 시도하세요.")
            url = str(dev.url).replace("*", self.config.address)
            m = re.match(r"^https://([^/:]+)(?::(\d+))?(/.*)$", url)
            if not m:
                raise ManagerError(502, "vmware_import_failed", "전송 주소 형식이 올바르지 않습니다.", "다시 시도하세요.")
            with _ova_member(ova_path, str(fi.path)) as (stream, size):
                base = done

                def on_bytes(sent: int, base: int = base) -> None:
                    pct = min(99, (base + sent) * 100 // total)
                    lease.HttpNfcLeaseProgress(pct)
                    self._progress(10 + pct * 80 // 100, f"{hostname}: OVA 전송 {pct}%")

                self._send(
                    m.group(1), int(m.group(2) or 443), "POST" if getattr(fi, "create", False) else "PUT", m.group(3),
                    {"Content-Type": "application/x-vnd.vmware-streamVmdk"}, stream, size,
                    str(getattr(dev, "sslThumbprint", "") or ""), on_bytes,
                )  # fmt: skip
                done += int(getattr(fi, "size", 0) or size)

    # ---- after the import: CPU, memory, data disk, input -------------------------------------------------------------------------
    def _reconfigure(self, vm: Any, spec: VmSpec, t: dict[str, Any], on_created: Callable[[CreatedResource], None]) -> None:
        cfg = vim.vm.ConfigSpec(numCPUs=spec.vcpu, memoryMB=spec.memory_gb * 1024)
        changes: list[Any] = []
        devices = list(vm.config.hardware.device)
        if spec.data_disk_gb > 0:
            changes.append(self._data_disk_spec(devices, spec.data_disk_gb, t["datastore"]))
        if spec.input_mode == "seed_iso":
            if spec.seed_iso is None:
                raise ManagerError(500, "internal_error", "seed ISO가 준비되지 않았습니다.", "로그를 확인하세요.")
            ds = str(t["datastore"].name)
            dc = str(t["datacenter"].name)
            path = self.seed_path(ds, spec.hostname)
            self._put_seed(dc, ds, path, spec.seed_iso)
            on_created(CreatedResource("seed_iso", f"seed-{spec.hostname}.iso", f"{dc}|{path}", f"datastore:{ds}"))
            changes.append(self._cdrom_spec(devices, path, t["datastore"]))
        elif spec.input_mode == "guestinfo":
            cfg.extraConfig = [vim.option.OptionValue(key=f"guestinfo.{k}", value=v) for k, v in spec.properties.items()]
        cfg.deviceChange = changes
        self._wait_task(vm.ReconfigVM_Task(spec=cfg), f"{spec.hostname} 사양 변경")

    @staticmethod
    def _data_disk_spec(devices: list[Any], size_gb: int, datastore: Any) -> Any:
        ctrl = next((d for d in devices if isinstance(d, vim.vm.device.VirtualSCSIController)), None)
        if ctrl is None:
            raise ManagerError(422, "no_scsi_controller", "OVA에 SCSI 컨트롤러가 없어 데이터 디스크를 붙일 수 없습니다.", "이미지를 다시 만드세요.")
        used = {int(d.unitNumber) for d in devices if isinstance(d, vim.vm.device.VirtualDisk) and d.controllerKey == ctrl.key}
        used.add(int(ctrl.scsiCtlrUnitNumber if ctrl.scsiCtlrUnitNumber is not None else 7))
        unit = next(u for u in range(16) if u not in used)
        disk = vim.vm.device.VirtualDisk(
            key=-101, controllerKey=ctrl.key, unitNumber=unit, capacityInKB=int(size_gb) * 1024 * 1024,
            backing=vim.vm.device.VirtualDisk.FlatVer2BackingInfo(
                diskMode="persistent", thinProvisioned=True, fileName="", datastore=datastore
            ),
        )  # fmt: skip
        return vim.vm.device.VirtualDeviceSpec(
            operation=vim.vm.device.VirtualDeviceSpec.Operation.add,
            fileOperation=vim.vm.device.VirtualDeviceSpec.FileOperation.create,
            device=disk,
        )

    @staticmethod
    def _cdrom_spec(devices: list[Any], iso_path: str, datastore: Any) -> Any:
        backing = vim.vm.device.VirtualCdrom.IsoBackingInfo(fileName=iso_path, datastore=datastore)
        connectable = vim.vm.device.VirtualDevice.ConnectInfo(startConnected=True, connected=False, allowGuestControl=True)
        existing = next((d for d in devices if isinstance(d, vim.vm.device.VirtualCdrom)), None)
        if existing is not None:
            existing.backing, existing.connectable = backing, connectable
            return vim.vm.device.VirtualDeviceSpec(operation=vim.vm.device.VirtualDeviceSpec.Operation.edit, device=existing)
        ide = next((d for d in devices if isinstance(d, vim.vm.device.VirtualIDEController)), None)
        if ide is None:
            raise ManagerError(422, "no_ide_controller", "OVA에 IDE 컨트롤러가 없어 seed ISO를 붙일 수 없습니다.", "이미지를 다시 만드세요.")
        used = {int(d.unitNumber) for d in devices if getattr(d, "controllerKey", None) == ide.key and d.unitNumber is not None}
        unit = next(u for u in range(2) if u not in used)
        cd = vim.vm.device.VirtualCdrom(key=-102, controllerKey=ide.key, unitNumber=unit, backing=backing, connectable=connectable)
        return vim.vm.device.VirtualDeviceSpec(operation=vim.vm.device.VirtualDeviceSpec.Operation.add, device=cd)

    def _put_seed(self, dc: str, ds: str, path: str, data: bytes) -> None:
        """Upload the seed ISO to the datastore with HTTPS PUT on /folder (session cookie, pinned certificate)."""
        folder = path.split("] ", 1)[1]
        try:
            self.content.fileManager.MakeDirectory(
                name=f"[{ds}] {SEED_DIR}", datacenter=self._datacenter_named(dc), createParentDirectories=False
            )
        except vim.fault.FileAlreadyExists:
            pass
        target = f"/folder/{quote(folder)}?dcPath={quote(dc)}&dsName={quote(ds)}"
        cookie = self._s().cookie
        self._send(
            self.config.address, self.config.port, "PUT", target,
            {"Content-Type": "application/octet-stream", "Cookie": cookie}, io.BytesIO(data), len(data),
            thumbprint_hex(self.config.trusted_fingerprint or ""), None,
        )  # fmt: skip

    def _datacenter_named(self, name: str) -> Any:
        return self._by_name(self._objects(vim.Datacenter), name, "데이터센터")

    # ---- DRS anti-affinity (optional) ----------------------------------------------------------------------------------------------
    def create_anti_affinity_rule(self, cluster: str, name: str, vm_refs: list[str]) -> CreatedResource:
        with self._api("DRS 규칙 만들기"):
            cl = self._by_name(self._objects(vim.ClusterComputeResource), cluster, "클러스터")
            vms = [self._vm_by_ref(r) for r in vm_refs]
            if any(v is None for v in vms) or len(vms) < 2:
                raise ManagerError(409, "drs_vm_missing", "DRS 규칙에 넣을 VM을 찾지 못했습니다.", "VM이 만들어졌는지 확인하세요.")
            have = next((r for r in (getattr(cl.configurationEx, "rule", None) or []) if r.name == name), None)
            if have is not None:  # a recreated VM joins the rule that exists (the old VM left it when it was deleted)
                rule = vim.cluster.AntiAffinityRuleSpec(key=have.key, name=name, enabled=True, mandatory=False, vm=vms)
                spec = vim.cluster.ConfigSpecEx(rulesSpec=[vim.cluster.RuleSpec(operation="edit", info=rule)])
            else:
                rule = vim.cluster.AntiAffinityRuleSpec(name=name, enabled=True, mandatory=False, vm=vms)
                spec = vim.cluster.ConfigSpecEx(rulesSpec=[vim.cluster.RuleSpec(operation="add", info=rule)])
            self._wait_task(cl.ReconfigureComputeResource_Task(spec=spec, modify=True), "DRS 규칙 만들기")
            return CreatedResource("drs_rule", name, f"{cl._moId}|{name}", f"cluster:{cluster}")  # noqa: SLF001

    # ---- power, status ---------------------------------------------------------------------------------------------------------------
    def _vm_by_ref(self, ref: str) -> Any | None:
        for v in self._objects(vim.VirtualMachine):
            if str(v._moId) == ref:  # noqa: SLF001
                return v
        return None

    def detach_seed_iso(self, vm_ref: str, iso_ref: str) -> None:
        """Point the CD-ROM back at a client device so the ISO file on the datastore is no longer in use."""
        with self._api("seed ISO 분리"):
            vm = self._vm_by_ref(vm_ref)
            if vm is None:
                return
            path = iso_ref.partition("|")[2]
            for d in vm.config.hardware.device:
                if isinstance(d, vim.vm.device.VirtualCdrom) and getattr(d.backing, "fileName", None) == path:
                    d.backing = vim.vm.device.VirtualCdrom.RemotePassthroughBackingInfo(deviceName="", exclusive=False)
                    d.connectable = vim.vm.device.VirtualDevice.ConnectInfo(startConnected=False, connected=False, allowGuestControl=True)
                    change = vim.vm.device.VirtualDeviceSpec(operation=vim.vm.device.VirtualDeviceSpec.Operation.edit, device=d)
                    self._wait_task(vm.ReconfigVM_Task(spec=vim.vm.ConfigSpec(deviceChange=[change])), "seed ISO 분리")

    def power_on(self, ref: str) -> None:
        with self._api("전원 켜기"):
            vm = self._vm_by_ref(ref)
            if vm is None:
                raise ManagerError(404, "vm_not_found", "VM을 찾을 수 없습니다.", "하이퍼바이저에서 VM이 지워지지 않았는지 확인하세요.")
            self._wait_task(vm.PowerOnVM_Task(), "전원 켜기")

    def vm_stage(self, ref: str) -> str:
        with self._api("VM 상태 조회"):
            vm = self._vm_by_ref(ref)
            if vm is None:
                return "failed"
            return "power_on" if str(vm.runtime.powerState) == "poweredOn" else "disk"

    def vm_address(self, ref: str) -> str | None:
        with self._api("VM 주소 조회"):
            vm = self._vm_by_ref(ref)
            return (getattr(vm.guest, "ipAddress", None) or None) if vm is not None else None

    @staticmethod
    def _check_identity(vm: Any, ref: str, instance_uuid: str, name: str) -> None:
        """A moref can be reused. Destroy only the VM the ledger describes: same instance UUID and name."""
        have_uuid = str(getattr(getattr(vm, "config", None), "instanceUuid", "") or "")
        have_name = str(getattr(vm, "name", "") or "")
        if (instance_uuid and have_uuid != instance_uuid) or (name and have_name != name):
            raise ManagerError(
                409, "vm_identity_mismatch", f"{ref}가 가리키는 VM이 배포 기록의 VM({name or ref})과 다릅니다.",
                "다른 VM이 같은 ID를 받았을 수 있어 지우지 않았습니다. vSphere에서 직접 확인하고, 이 VM이 아니면 기록만 정리하세요.",
            )  # fmt: skip

    # ---- delete (by ref only) ----------------------------------------------------------------------------------------------------------
    def delete_resource(self, kind: str, ref: str, instance_uuid: str = "", name: str = "") -> None:
        with self._api("자원 삭제"):
            if kind == "vm":
                vm = self._vm_by_ref(ref)
                if vm is None:
                    return  # already gone (for example the lease was aborted)
                self._check_identity(vm, ref, instance_uuid, name)
                if str(vm.runtime.powerState) == "poweredOn":
                    self._wait_task(vm.PowerOffVM_Task(), "전원 끄기")
                self._wait_task(vm.Destroy_Task(), "VM 삭제")
            elif kind == "seed_iso":
                dc_name, _, path = ref.partition("|")
                try:
                    dc = self._datacenter_named(dc_name)
                except ManagerError:
                    return
                try:
                    self._wait_task(self.content.fileManager.DeleteDatastoreFile_Task(name=path, datacenter=dc), "seed ISO 삭제")
                except ManagerError as e:
                    if "not found" not in e.message.lower() and "FileNotFound" not in e.message:
                        raise
            elif kind == "drs_rule":
                cluster_id, _, rule_name = ref.partition("|")
                cl = next((c for c in self._objects(vim.ClusterComputeResource) if str(c._moId) == cluster_id), None)  # noqa: SLF001
                if cl is None:
                    return
                rule = next((r for r in (cl.configurationEx.rule or []) if r.name == rule_name), None)
                if rule is None:
                    return
                spec = vim.cluster.ConfigSpecEx(rulesSpec=[vim.cluster.RuleSpec(operation="remove", removeKey=rule.key)])
                self._wait_task(cl.ReconfigureComputeResource_Task(spec=spec, modify=True), "DRS 규칙 삭제")
            # "image" and "disk" never exist on VMware: the data disk goes with the VM.
