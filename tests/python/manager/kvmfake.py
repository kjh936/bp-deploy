# ruff: noqa: E501  (Korean strings and long literals)
"""A fake KVM host behind SshConn. It understands exactly the commands manager.hypervisor.kvm sends."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Sequence

from manager.sshconn import RunResult, SshConn

POOL_XML = "<pool type='dir'><name>default</name><target><path>/var/lib/libvirt/images</path></target></pool>"
POOL = "/var/lib/libvirt/images"


class FakeKvmHost:
    """State of one host. Every command and every file lands here for assertions."""

    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}
        self.domains: dict[str, dict] = {}  # name -> {"uuid", "state"}
        self.commands: list[list[str]] = []
        self.avx_rc = 0
        self.fail: set[str] = set()  # command words that fail, e.g. "virt-install"
        self.corrupt_upload = False
        self.mem_kb = 64 * 1024 * 1024
        self.free_bytes = 500 * (1 << 30)
        self.logins: list[tuple[str, str | None, str | None]] = []  # (username, password, expected fp)
        self.ejected: list[list[str]] = []
        self.fingerprint = "SHA256:hostkeyfp"
        self.address_lines = " vnet0      52:54:00:aa:bb:cc    ipv4         10.0.6.11/24\n"


class FakeKvmConn(SshConn):
    def __init__(self, host: FakeKvmHost) -> None:
        self.h = host
        self.fingerprint = host.fingerprint
        self.closed = False

    def _ok(self, out: str = "") -> RunResult:
        return RunResult(0, out, "")

    def _bad(self, err: str = "error: failed") -> RunResult:
        return RunResult(1, "", err)

    def run(self, argv: Sequence[str], input: bytes | None = None, timeout: float = 600.0) -> RunResult:  # noqa: A002
        a = list(argv)
        self.h.commands.append(a)
        if a[0] in self.h.fail:
            return self._bad(f"error: {a[0]} failed")
        if a[0] == "virsh":
            return self._virsh(a[3:], input)
        if a[0] == "cat" and a[1] == "/proc/meminfo":
            return self._ok(f"MemTotal: 1 kB\nMemAvailable:   {self.h.mem_kb} kB\n")
        if a[0] == "grep":
            return RunResult(self.h.avx_rc, "1\n" if self.h.avx_rc == 0 else "0\n", "")
        if a[0] == "ip":
            return self._ok("3: br0: <BROADCAST,MULTICAST,UP> mtu 1500\n5: virbr0: <BROADCAST> mtu 1500\n")
        if a[0] == "test":
            return self._ok() if a[2] in self.h.files else RunResult(1, "", "")
        if a[0] == "cat":
            return self._ok(self.h.files[a[1]].decode()) if a[1] in self.h.files else self._bad("no such file")
        if a[0] == "sha256sum":
            data = self.h.files[a[2]]
            digest = "0" * 64 if self.h.corrupt_upload else hashlib.sha256(data).hexdigest()
            return self._ok(f"{digest}  {a[2]}\n")
        if a[0] == "mv":
            self.h.files[a[-1]] = self.h.files.pop(a[-2])
            return self._ok()
        if a[0] == "rm":
            for f in a[3:]:
                self.h.files.pop(f, None)
            return self._ok()
        if a[0] == "chmod":
            return self._ok()
        if a[0] == "qemu-img":
            dest = a[-2] if a[1] == "convert" else (a[-1] if a[1] == "create" and "-b" in a else a[-2])
            self.h.files[dest] = b"qcow2:" + " ".join(a).encode()
            return self._ok()
        if a[0] == "virt-install":
            name = a[a.index("--name") + 1]
            return self._ok(f"<domain><name>{name}</name><args>{' '.join(a)}</args></domain>")
        return self._bad(f"unknown command {a[0]}")

    def _virsh(self, a: list[str], input: bytes | None) -> RunResult:  # noqa: A002
        cmd = a[0]
        if cmd == "version":
            return self._ok("Compiled against library: libvirt 9.0.0\nUsing library: libvirt 9.0.0\nRunning hypervisor: QEMU 7.2.0\n")
        if cmd == "pool-list":
            return self._ok("default\n\n")
        if cmd == "pool-dumpxml":
            return self._ok(POOL_XML)
        if cmd == "pool-info":
            return self._ok(f"Name: default\nAvailable:      {self.h.free_bytes} B\n")
        if cmd == "pool-refresh":
            return self._ok()
        if cmd == "net-list":
            return self._ok("default\n\n")
        if cmd == "define":
            assert input is not None
            text = input.decode()
            name = text.split("<name>")[1].split("</name>")[0]
            self.h.domains[name] = {"uuid": f"uuid-{name}", "state": "shut off"}
            return self._ok()
        by_ref = {d["uuid"]: n for n, d in self.h.domains.items()}
        if cmd == "domuuid":
            return self._ok(self.h.domains[a[1]]["uuid"] + "\n") if a[1] in self.h.domains else self._bad("error: failed to get domain")
        name = by_ref.get(a[-1] if cmd == "undefine" else a[1])
        if name is None:
            return self._bad("error: failed to get domain")
        if cmd == "start":
            self.h.domains[name]["state"] = "running"
            return self._ok()
        if cmd == "domblklist":
            isos = [f for f in self.h.files if f.endswith(".iso") and name in f]
            rows = "".join(f" file   cdrom    sda      {f}\n" for f in isos)
            return self._ok(" Type   Device   Target   Source\n" + "-" * 40 + "\n file   disk     vda      /x.qcow2\n" + rows)
        if cmd == "change-media":
            self.h.ejected.append(list(a))
            return self._ok() if "--config" in a else self._bad("error: domain is not running")
        if cmd == "domstate":
            return self._ok(self.h.domains[name]["state"] + "\n")
        if cmd == "domifaddr":
            return self._ok(" Name  MAC  Protocol  Address\n" + self.h.address_lines) if "lease" in a else self._ok("")
        if cmd == "destroy":
            self.h.domains[name]["state"] = "shut off"
            return self._ok()
        if cmd == "undefine":
            del self.h.domains[name]
            return self._ok()
        return self._bad("unknown virsh command")

    def stream(self, argv, on_line, should_stop=None) -> int:  # noqa: ANN001
        raise AssertionError("KVM host never streams")

    def put_file(self, local_path: str, remote_path: str, progress: Callable[[int, int], None] | None = None) -> None:
        with open(local_path, "rb") as f:
            data = f.read()
        self.h.files[remote_path] = data
        if progress:
            progress(len(data) // 2, len(data))
            progress(len(data), len(data))

    def put_bytes(self, data: bytes, remote_path: str) -> None:
        self.h.files[remote_path] = data

    def close(self) -> None:
        self.closed = True


class FakeVm:
    """What one VM answers over SSH."""

    def __init__(self) -> None:
        self.up = False  # SSH answers
        self.status: dict | None = None  # bp-status --json content (None = bp-status prints nothing yet)
        self.join_rc = 0
        self.abandon_rc = 0
        self.status_seq: list[dict] = []  # successive bp-status answers; the last one stays
        self.join_lines = ["J00 preflight", "J10 db-replication"]
        self.calls: list[list[str]] = []
        self.files: dict[str, str] = {}  # remote path -> text, answered to `cat <path>`


def status_json(
    overall: str, current: str = "F45", error: dict | None = None, failed_step: str | None = None, phase: str = "firstboot"
) -> dict:
    return {
        "schema_version": 1, "node_name": "bp-x", "site_fingerprint": "3fa91c0d", "phase": phase,
        "overall": overall, "current_step": current, "steps": {"F00": "done", "F45": "running"}, "exit_code": None,
        "report": {"error": error, "failed_step": failed_step} if error else None,
    }  # fmt: skip


class FakeVmConn(SshConn):
    def __init__(self, vm: FakeVm) -> None:
        self.vm = vm
        self.fingerprint = "SHA256:vm"

    def run(self, argv, input=None, timeout=600.0) -> RunResult:  # noqa: ANN001, A002
        self.vm.calls.append(list(argv))
        if argv[0] == "cat":
            text = self.vm.files.get(argv[1])
            return RunResult(0, text, "") if text is not None else RunResult(1, "", "No such file")
        if argv[:2] == ["bp-cluster-join", "--abandon-add-node"]:
            return RunResult(self.vm.abandon_rc, "", "")
        assert list(argv) == ["bp-status", "--json"]
        if self.vm.status_seq:
            self.vm.status = self.vm.status_seq.pop(0) if len(self.vm.status_seq) > 1 else self.vm.status_seq[0]
        return RunResult(0, json.dumps(self.vm.status) if self.vm.status else "", "")

    def stream(self, argv, on_line, should_stop=None) -> int:  # noqa: ANN001
        self.vm.calls.append(list(argv))
        for line in self.vm.join_lines:
            on_line(line)
        return self.vm.join_rc

    def put_file(self, *a, **k) -> None:  # noqa: ANN002, ANN003
        raise AssertionError

    def put_bytes(self, data: bytes, remote_path: str) -> None:
        self.vm.files[remote_path] = data.decode("utf-8")

    def close(self) -> None:
        pass
