# ruff: noqa: E501
"""A fake image build server (SshConn). Answers the fixed shell snippets of manager/imagebuild.py."""

from __future__ import annotations

import hashlib
import json
import shlex
from collections.abc import Callable, Sequence

from manager.sshconn import RunResult, SshConn

BUILD = "/var/tmp/bp-image-build"


class BuildServer:
    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}
        self.tools = {"virt-install", "virt-sysprep", "qemu-img", "xorriso", "packer"}
        self.kvm = True
        self.free_kb = 300 * (1 << 20)
        self.online = True
        self.repo = True
        self.log = ""
        self.rc: int | None = None
        self.unit_active = False
        self.packer_ok = False
        self.check_result: dict | None = None
        self.check_rc = 0
        self.runs: list[list[str]] = []
        self.systemd_run_rc = 0
        self.images: dict[str, tuple[bytes, str | None]] = {}  # name -> (content, sha256 text on server)
        self.machine_id = ""
        self.ssh_files = ["ssh_config", "sshd_config"]
        self.wants = ["bp-firstboot.service", "sshd.service"]
        self.sha_bad: set[str] = set()
        self.closed = 0

    def sha(self, remote: str) -> str | None:
        data = self.files.get(remote)
        return hashlib.sha256(data).hexdigest() if data is not None else None


class BuildConn(SshConn):
    def __init__(self, srv: BuildServer, on_read: Callable[[], None] | None = None) -> None:
        self.s = srv
        self.on_read = on_read
        self.fingerprint = "SHA256:build"

    def _out(self, text: str = "", rc: int = 0) -> RunResult:
        return RunResult(rc, text, "")

    def run(self, argv: Sequence[str], input: bytes | None = None, timeout: float = 600.0) -> RunResult:  # noqa: A002
        argv = list(argv)
        self.s.runs.append(argv)
        s = self.s
        if argv[0].endswith("/bp-image-build"):
            if s.check_result is None:
                return RunResult(127, "", "not found")
            return RunResult(s.check_rc, json.dumps(s.check_result), "")
        if argv[0] == "systemd-run":
            if s.systemd_run_rc == 0:
                s.unit_active = True
                return self._out()
            return RunResult(s.systemd_run_rc, "", "Failed to connect to bus")
        assert argv[:2] == ["sh", "-c"], argv
        script, args = argv[2], argv[4:]
        if "test -c /dev/kvm" in script:
            return self._out(rc=0 if s.kvm else 1)
        if script.startswith('command -v "$1"'):
            return self._out(f"/usr/bin/{args[0]}\n", 0) if args[0] in s.tools else self._out(rc=1)
        if script.startswith('mkdir -p "$1" 2>/dev/null; df'):
            return self._out(f"/dev/vda1 400000000 1 {s.free_kb} 1% /var/tmp\n")
        if script.startswith("curl"):
            return self._out(rc=0 if s.online else 6)
        if script.startswith("test -x"):
            return self._out(rc=0 if s.repo else 1)
        if script.startswith('mkdir -p "$1/materials"'):
            return self._out()
        if script.startswith('sha256sum "$1"'):
            sha = s.sha(args[0])
            return self._out(f"{sha}  {args[0]}\n") if sha else self._out(rc=1)
        if script.startswith("systemctl is-active"):
            return self._out(rc=0 if s.unit_active else 3)
        if script.startswith('tail -c "+$1"'):
            if self.on_read:
                self.on_read()
            return self._out(s.log.encode()[int(args[0]) - 1 :].decode())
        if script.startswith("tail -c 2000000"):
            return self._out(s.log)
        if script.startswith("tail -n 30"):
            return self._out("\n".join(s.log.splitlines()[-30:]) + "\n")
        if script.startswith('cat "$1/build.rc"'):
            return self._out("" if s.rc is None else f"{s.rc}\n")
        if script.startswith('test "$(cat'):
            return self._out(rc=0 if s.packer_ok else 1)
        if script.startswith('cd "$1/images" 2>/dev/null || exit 0'):
            lines = [f"{n} {len(c)} {sha or ''}".rstrip() for n, (c, sha) in sorted(s.images.items())]
            return self._out("\n".join(lines) + ("\n" if lines else ""))
        if script.startswith('virt-cat -a "$1" /etc/machine-id'):
            return self._out(s.machine_id)
        if script.startswith('virt-ls -a "$1" /etc/ssh'):
            return self._out("\n".join(s.ssh_files) + "\n")
        if script.startswith('virt-ls -a "$1" /etc/systemd'):
            return self._out("\n".join(s.wants) + "\n")
        if script.startswith('cd "$1/images" && sha256sum -c'):
            return self._out(rc=1 if args[1] in s.sha_bad else 0)
        raise AssertionError(f"unexpected command: {shlex.join(argv)}")

    def stream(self, argv, on_line, should_stop=None) -> int:  # noqa: ANN001
        raise AssertionError

    def put_file(self, local_path: str, remote_path: str, progress=None) -> None:  # noqa: ANN001
        with open(local_path, "rb") as f:
            data = f.read()
        self.s.files[remote_path] = data
        if progress:
            progress(len(data), len(data))

    def put_bytes(self, data: bytes, remote_path: str) -> None:
        self.s.files[remote_path] = data

    def get_file(self, remote_path: str, local_path: str, progress=None) -> None:  # noqa: ANN001
        name = remote_path.rsplit("/", 1)[-1]
        content = self.s.images[name][0]
        with open(local_path, "wb") as f:
            f.write(content)
        if progress:
            progress(len(content), len(content))

    def close(self) -> None:
        self.s.closed += 1
