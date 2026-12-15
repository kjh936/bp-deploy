# ruff: noqa: E501  (Korean messages count as double width)
"""KVM over SSH (paramiko). Design "하이퍼바이저별 배포 방식 / KVM".

Everything runs as argument lists through SshConn (quoted once with shlex.quote). The password goes to the SSH
library only, never to a command line or a log. Before any credential is sent the host key fingerprint must equal
config.trusted_fingerprint (D-33); probe_fingerprint() reads the key and logs in with nothing.
"""

from __future__ import annotations

import posixpath
import re
import xml.etree.ElementTree as ET
from collections.abc import Callable
from typing import Any

from ..errors import ManagerError
from ..sshconn import ParamikoConn, SshConn, probe_host_key
from .base import ConnectionInfo, CreatedResource, Hypervisor, HypervisorConfig, ProgressFn, VmSpec

URI = "qemu:///system"
# TODO(BP 확인): OS variant for the Oracle Linux 9 guest. "generic" always exists in osinfo-db; check on the lab host.
OS_VARIANT = "generic"
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.-]{0,62}$")
POOL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
LONG_TIMEOUT = 3600.0
_UNITS = {"B": 1, "KIB": 1 << 10, "MIB": 1 << 20, "GIB": 1 << 30, "TIB": 1 << 40, "PIB": 1 << 50}

SshFactory = Callable[[HypervisorConfig, str | None, str | None], SshConn]
ProbeFn = Callable[[str, int], str]


def paramiko_factory(config: HypervisorConfig, password: str | None, expected_fp: str | None) -> SshConn:
    return ParamikoConn(
        config.address, config.port, config.username, password=password, expected_fingerprint=expected_fp
    )


def parse_size_bytes(text: str) -> float:
    """'12.5 GiB', '1024 B' -> bytes. Unknown text -> 0."""
    m = re.search(r"([0-9]+(?:\.[0-9]+)?)\s*([A-Za-z]*)", text)
    if not m:
        return 0.0
    return float(m.group(1)) * _UNITS.get(m.group(2).upper() or "B", 1)


def _gb(n: float) -> float:
    return round(n / (1 << 30), 1)


def image_file_name(sha256: str) -> str:
    return f"bp-image-{sha256[:16]}.qcow2"


def vm_paths(pool_path: str, hostname: str) -> dict[str, str]:
    return {
        "os": posixpath.join(pool_path, f"{hostname}-os.qcow2"),
        "data": posixpath.join(pool_path, f"{hostname}-data.qcow2"),
        "seed": posixpath.join(pool_path, f"seed-{hostname}.iso"),
    }


class KvmHypervisor(Hypervisor):
    def __init__(
        self,
        config: HypervisorConfig,
        password: str | None = None,
        ssh_factory: SshFactory = paramiko_factory,
        probe: ProbeFn = probe_host_key,
    ) -> None:
        self.config = config
        self._password = password
        self._factory = ssh_factory
        self._probe = probe
        self._conn: SshConn | None = None
        self._pool_paths: dict[str, str] = {}

    # ---- connection ------------------------------------------------------------------------
    def probe_fingerprint(self) -> tuple[str, str]:
        return self._probe(self.config.address, self.config.port), "ssh"

    def _ssh(self) -> SshConn:
        if self._conn is None:
            if not self.config.trusted_fingerprint:
                raise ManagerError(
                    409, "not_trusted", "지문을 확인하지 않은 하이퍼바이저입니다.", "[연결 테스트] 후 지문을 확인하세요."
                )
            self._conn = self._factory(self.config, self._password, self.config.trusted_fingerprint)
        return self._conn

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    def _run(self, argv: list[str], what: str, input: bytes | None = None, timeout: float = 600.0) -> str:  # noqa: A002
        """Run and require exit code 0. The message holds the first stderr line, never the command line."""
        r = self._ssh().run(argv, input=input, timeout=timeout)
        if r.rc != 0:
            first = (r.err.strip().splitlines() or ["(출력 없음)"])[0][:200]
            raise ManagerError(
                502, "kvm_command_failed", f"KVM 호스트에서 {what}에 실패했습니다: {first}", "호스트의 libvirt 상태와 권한을 확인하세요."
            )
        return r.out

    def _virsh(self, *args: str, what: str, timeout: float = 120.0) -> str:
        return self._run(["virsh", "-c", URI, *args], what, timeout=timeout)

    # ---- info ------------------------------------------------------------------------------------
    def _pools(self) -> list[str]:
        out = self._virsh("pool-list", "--all", "--name", what="저장소 풀 조회")
        return [p.strip() for p in out.splitlines() if p.strip()]

    def pool_path(self, pool: str) -> str:
        if not POOL_RE.match(pool):
            raise ManagerError(400, "bad_pool", "저장소 풀 이름이 올바르지 않습니다.", "영문, 숫자, . _ - 만 쓰세요.")
        if pool not in self._pool_paths:
            root = ET.fromstring(self._virsh("pool-dumpxml", pool, what=f"풀 {pool} 조회"))
            path = (root.findtext("./target/path") or "").strip()
            if not path.startswith("/") or "," in path or ".." in path.split("/"):
                raise ManagerError(502, "bad_pool_path", f"풀 {pool}의 경로를 사용할 수 없습니다.", "디렉터리형 풀을 쓰세요.")
            self._pool_paths[pool] = path
        return self._pool_paths[pool]

    def _free_bytes(self, pool: str) -> float:
        for line in self._virsh("pool-info", "--bytes", pool, what=f"풀 {pool} 용량 조회").splitlines():
            if line.startswith("Available:"):
                return parse_size_bytes(line.split(":", 1)[1])
        return 0.0

    def info(self) -> ConnectionInfo:
        conn = self._ssh()  # fingerprint equals the trusted one before the login (ParamikoConn)
        ver = self._virsh("version", what="virsh 버전 조회")
        lib = re.search(r"Using library:\s*libvirt\s+(\S+)", ver)
        qemu = re.search(r"Running hypervisor:\s*(.+)", ver)
        version = ", ".join(x for x in (f"libvirt {lib.group(1)}" if lib else "", qemu.group(1).strip() if qemu else "") if x)
        mem = conn.run(["cat", "/proc/meminfo"])
        m = re.search(r"MemAvailable:\s*(\d+)\s*kB", mem.out)
        free_mem = _gb(int(m.group(1)) * 1024) if m else 0.0
        free_disk = max((self._free_bytes(p) for p in self._pools()), default=0.0)
        avx = conn.run(["grep", "-m1", "-c", "-w", "avx", "/proc/cpuinfo"])
        cpu_avx = True if avx.rc == 0 else (False if avx.rc == 1 else None)
        return ConnectionInfo(
            fingerprint=conn.fingerprint or (self.config.trusted_fingerprint or ""),
            fingerprint_kind="ssh",
            version=version or "unknown",
            free_disk_gb=_gb(free_disk),
            free_memory_gb=free_mem,
            cpu_avx=cpu_avx,
        )

    def inventory(self) -> dict[str, Any]:
        pools = self._pools()
        nets = [n.strip() for n in self._virsh("net-list", "--all", "--name", what="네트워크 조회").splitlines() if n.strip()]
        links = self._ssh().run(["ip", "-o", "link", "show", "type", "bridge"])
        bridges = sorted({m.group(1) for m in re.finditer(r"^\d+:\s*([^\s:@]+)", links.out, re.M)})
        return {
            "hosts": [self.config.address],
            "clusters": [],
            "datastores": [{"name": p, "free_gb": _gb(self._free_bytes(p))} for p in pools],
            "networks": bridges + [f"network:{n}" for n in nets],  # plain name = Linux bridge
            "pools": pools,
        }

    # ---- image -------------------------------------------------------------------------------------
    def image_path(self, target: str, sha256: str) -> str:
        return posixpath.join(self.pool_path(target), image_file_name(sha256))

    def image_location(self, target: str, sha256: str) -> str:
        return self.image_path(target, sha256)

    def has_image(self, target: str, sha256: str) -> bool:
        path = self.image_path(target, sha256)
        conn = self._ssh()
        if conn.run(["test", "-f", path]).rc != 0:
            return False
        side = conn.run(["cat", path + ".sha256"])  # written only after a verified upload
        return side.rc == 0 and side.out.strip() == sha256

    def upload_image(self, local_path: str, target: str, sha256: str, progress: ProgressFn) -> CreatedResource:
        dest = self.image_path(target, sha256)
        part = dest + ".part"
        conn = self._ssh()
        last = [-1]

        def cb(sent: int, total: int) -> None:
            pct = int(sent * 100 / total) if total else 100
            if pct != last[0]:
                last[0] = pct
                progress(pct, "이미지 업로드")

        conn.put_file(local_path, part, cb)
        out = self._run(["sha256sum", "--", part], "체크섬 확인", timeout=LONG_TIMEOUT)
        if out.split()[:1] != [sha256]:
            conn.run(["rm", "-f", "--", part])
            raise ManagerError(
                502, "checksum_mismatch", "업로드한 이미지의 SHA-256이 원본과 다릅니다.", "네트워크를 확인하고 다시 올리세요."
            )
        self._run(["mv", "-f", "--", part, dest], "이미지 파일 이동")
        conn.put_bytes((sha256 + "\n").encode("ascii"), dest + ".sha256")
        self._virsh("pool-refresh", target, what="풀 새로 고침")
        return CreatedResource("image", posixpath.basename(dest), dest, f"pool:{target}")

    # ---- VM ----------------------------------------------------------------------------------------
    @staticmethod
    def _pool_of(spec: VmSpec) -> str:
        pool = spec.placement.get("pool") or spec.placement.get("datastore")
        if not pool:
            raise ManagerError(400, "no_pool", f"{spec.hostname}에 저장소 풀이 지정되지 않았습니다.", "5단계에서 풀을 고르세요.")
        return str(pool)

    def planned_resources(self, spec: VmSpec) -> list[CreatedResource]:
        pool = self._pool_of(spec)
        p = vm_paths(self.pool_path(pool), spec.hostname)
        loc = f"pool:{pool}"
        return [
            CreatedResource("disk", f"{spec.hostname}-os.qcow2", p["os"], loc),
            CreatedResource("disk", f"{spec.hostname}-data.qcow2", p["data"], loc),
            CreatedResource("seed_iso", f"seed-{spec.hostname}.iso", p["seed"], loc),
            CreatedResource("vm", spec.hostname, "", loc),
        ]

    @staticmethod
    def _network_arg(network: str | None) -> str:
        if not network:
            raise ManagerError(400, "no_network", "네트워크가 지정되지 않았습니다.", "5단계에서 브리지를 고르세요.")
        if not re.match(r"^(network:)?[A-Za-z0-9][A-Za-z0-9._-]{0,31}$", network):
            raise ManagerError(400, "bad_network", "네트워크 이름이 올바르지 않습니다.", "영문, 숫자, . _ - 만 쓰세요.")
        return f"network={network[8:]}" if network.startswith("network:") else f"bridge={network}"

    def create_vm(self, spec: VmSpec, on_created: Callable[[CreatedResource], None]) -> str:
        if not NAME_RE.match(spec.hostname):
            raise ManagerError(400, "bad_hostname", "호스트명이 올바르지 않습니다.", "영문, 숫자, . - 만 쓰세요.")
        if spec.seed_iso is None or not spec.image_ref:
            raise ManagerError(500, "internal_error", "내부 오류가 발생했습니다.", "로그를 확인하세요.")
        pool = self._pool_of(spec)
        net = self._network_arg(spec.placement.get("network"))
        plan = {r.kind + (":" + r.name if r.kind == "disk" else ""): r for r in self.planned_resources(spec)}
        conn = self._ssh()
        os_res, data_res = plan[f"disk:{spec.hostname}-os.qcow2"], plan[f"disk:{spec.hostname}-data.qcow2"]
        seed_res = plan["seed_iso"]
        # Never touch something that already exists: it belongs to someone else (T-23).
        if conn.run(["virsh", "-c", URI, "domuuid", spec.hostname]).rc == 0:
            raise ManagerError(409, "vm_exists", f"{spec.hostname} 이름의 VM이 호스트에 이미 있습니다.", "다른 호스트명을 쓰거나 기존 VM을 직접 정리하세요.")
        for res in (os_res, data_res, seed_res):
            if conn.run(["test", "-e", res.ref]).rc == 0:
                raise ManagerError(409, "file_exists", f"{res.name} 파일이 풀에 이미 있습니다.", "다른 호스트명을 쓰거나 기존 파일을 직접 정리하세요.")

        if spec.full_copy:
            self._run(["qemu-img", "convert", "-O", "qcow2", spec.image_ref, os_res.ref], "OS 디스크 복사", timeout=LONG_TIMEOUT)
        else:
            self._run(["qemu-img", "create", "-f", "qcow2", "-F", "qcow2", "-b", spec.image_ref, os_res.ref], "OS 디스크 생성")
        on_created(os_res)
        self._run(["qemu-img", "create", "-f", "qcow2", data_res.ref, f"{spec.data_disk_gb}G"], "데이터 디스크 생성")
        on_created(data_res)
        conn.put_bytes(spec.seed_iso, seed_res.ref)
        self._run(["chmod", "0600", "--", seed_res.ref], "seed ISO 권한 설정")
        on_created(seed_res)

        xml = self._run(
            [
                "virt-install", "--connect", URI, "--name", spec.hostname, "--vcpus", str(spec.vcpu),
                "--memory", str(spec.memory_gb * 1024), "--cpu", "host-model", "--import", "--os-variant", OS_VARIANT,
                "--disk", f"path={os_res.ref},format=qcow2,bus=virtio",
                "--disk", f"path={data_res.ref},format=qcow2,bus=virtio",
                "--disk", f"path={seed_res.ref},device=cdrom,readonly=on",
                "--network", f"{net},model=virtio", "--graphics", "none", "--noautoconsole", "--print-xml",
            ],
            "VM 정의 만들기",
        )  # fmt: skip
        self._run(["virsh", "-c", URI, "define", "/dev/stdin"], "VM 등록", input=xml.encode("utf-8"))
        ref = self._virsh("domuuid", spec.hostname, what="VM ID 조회").strip()
        on_created(CreatedResource("vm", spec.hostname, ref, f"pool:{pool}"))
        return ref

    def power_on(self, ref: str) -> None:
        self._virsh("start", ref, what="VM 시작")

    def vm_stage(self, ref: str) -> str:
        r = self._ssh().run(["virsh", "-c", URI, "domstate", ref])
        if r.rc != 0:
            return "pending"
        state = r.out.strip().lower()
        if state == "shut off":
            return "disk"
        if state in ("crashed", "pmsuspended"):
            return "failed"
        return "power_on"

    def vm_address(self, ref: str) -> str | None:
        for source in ("lease", "agent", "arp"):
            r = self._ssh().run(["virsh", "-c", URI, "domifaddr", ref, "--source", source])
            m = re.search(r"ipv4\s+(\d+\.\d+\.\d+\.\d+)/", r.out) if r.rc == 0 else None
            if m:
                return m.group(1)
        return None

    def detach_seed_iso(self, vm_ref: str, iso_ref: str) -> None:
        """virsh change-media --eject for the CD-ROM that holds this ISO (both the saved definition and, if running, the VM)."""
        out = self._ssh().run(["virsh", "-c", URI, "domblklist", vm_ref, "--details"])
        if out.rc != 0:
            return  # the VM is gone: nothing to eject
        for line in out.out.splitlines():
            cols = line.split()
            if len(cols) >= 4 and cols[1] == "cdrom" and cols[3] == iso_ref:
                target = cols[2]
                self._virsh("change-media", vm_ref, target, "--eject", "--config", "--force", what="seed ISO 분리")
                self._ssh().run(["virsh", "-c", URI, "change-media", vm_ref, target, "--eject", "--live", "--force"])  # not running: fails, fine
                return

    # ---- delete (called only for ledger entries after confirmation) -------------------------------------
    def delete_resource(self, kind: str, ref: str, instance_uuid: str = "", name: str = "") -> None:
        if kind == "vm":
            conn = self._ssh()
            conn.run(["virsh", "-c", URI, "destroy", ref])  # already stopped is fine
            r = conn.run(["virsh", "-c", URI, "undefine", "--nvram", ref])
            if r.rc != 0 and "not found" not in r.err.lower() and "failed to get domain" not in r.err.lower():
                raise ManagerError(502, "kvm_command_failed", "VM 삭제에 실패했습니다.", "호스트의 libvirt 상태를 확인하세요.")
            return
        if kind not in ("disk", "seed_iso", "image"):
            raise ManagerError(400, "bad_kind", "삭제할 수 없는 자원 종류입니다.", "")
        if not ref.startswith("/") or ".." in ref.split("/") or not ref.endswith((".qcow2", ".iso")):
            raise ManagerError(400, "bad_ref", "삭제 대상 경로가 올바르지 않습니다.", "")
        parent = posixpath.dirname(ref)
        if parent not in {self.pool_path(p) for p in self._pools()}:
            raise ManagerError(409, "outside_pool", "풀 밖의 파일은 삭제하지 않습니다.", "배포 기록을 확인하세요.")
        files = [ref, ref + ".sha256"] if kind == "image" else [ref]
        self._run(["rm", "-f", "--", *files], "파일 삭제")
