# ruff: noqa: E501  (Korean messages count as double width)
"""SSH transport for the manager (paramiko). KVM hosts and VMs both go through SshConn.

Rules (design "보안 규칙", D-33):
- The host key fingerprint is read first. Credentials are sent only after it equals the trusted one.
- Passwords and private keys are passed to paramiko in memory. They never appear in a command line,
  an exception message or a log line.
- Remote commands are argument lists. They are quoted with shlex.quote here, once.
"""

from __future__ import annotations

import base64
import hashlib
import io
import shlex
import socket
import time
from abc import ABC, abstractmethod
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

import paramiko

from .errors import ManagerError

CONNECT_TIMEOUT = 10.0
ProgressBytes = Callable[[int, int], None]  # (sent bytes, total bytes)


@dataclass
class RunResult:
    rc: int
    out: str
    err: str


def quote_argv(argv: Sequence[str]) -> str:
    return " ".join(shlex.quote(str(a)) for a in argv)


def fingerprint_of(key: paramiko.PKey) -> str:
    """OpenSSH style SHA256:<base64 without padding>."""
    digest = hashlib.sha256(key.asbytes()).digest()
    return "SHA256:" + base64.b64encode(digest).decode("ascii").rstrip("=")


def _unreachable(address: str, port: int) -> ManagerError:
    return ManagerError(
        502, "hypervisor_unreachable", f"{address}:{port}에 연결하지 못했습니다.", "주소, 포트, 방화벽을 확인하세요."
    )


class SshConn(ABC):
    """One logged-in SSH session."""

    fingerprint: str = ""

    @abstractmethod
    def run(self, argv: Sequence[str], input: bytes | None = None, timeout: float = 600.0) -> RunResult:  # noqa: A002
        """Run one command (argv is quoted here). Raises nothing for a non-zero exit code."""

    @abstractmethod
    def stream(self, argv: Sequence[str], on_line: Callable[[str], None], should_stop: Callable[[], bool] | None = None) -> int:
        """Run a command, send stdout+stderr line by line to on_line, return the exit code."""

    @abstractmethod
    def put_file(self, local_path: str, remote_path: str, progress: ProgressBytes | None = None) -> None: ...

    @abstractmethod
    def put_bytes(self, data: bytes, remote_path: str) -> None: ...

    def get_file(self, remote_path: str, local_path: str, progress: ProgressBytes | None = None) -> None:
        """Download one file (image build outputs). Optional: connections that never download need not implement it."""
        raise NotImplementedError

    @abstractmethod
    def close(self) -> None: ...


def probe_host_key(address: str, port: int, timeout: float = CONNECT_TIMEOUT) -> str:
    """Read only the SSH host key. No authentication is attempted, so no credential is sent."""
    transport = None
    try:
        sock = socket.create_connection((address, port), timeout=timeout)
        transport = paramiko.Transport(sock)
        transport.start_client(timeout=timeout)
        return fingerprint_of(transport.get_remote_server_key())
    except (OSError, paramiko.SSHException, EOFError):
        raise _unreachable(address, port) from None
    finally:
        if transport is not None:
            transport.close()


class ParamikoConn(SshConn):
    def __init__(
        self,
        address: str,
        port: int,
        username: str,
        *,
        password: str | None = None,
        key_pem: str | None = None,
        expected_fingerprint: str | None = None,
        timeout: float = CONNECT_TIMEOUT,
    ) -> None:
        self.address, self.port = address, port
        self._transport: Any = None
        self._sftp: Any = None
        try:
            sock = socket.create_connection((address, port), timeout=timeout)
            self._transport = paramiko.Transport(sock)
            self._transport.start_client(timeout=timeout)
        except (OSError, paramiko.SSHException, EOFError):
            self.close()
            raise _unreachable(address, port) from None
        self.fingerprint = fingerprint_of(self._transport.get_remote_server_key())
        if expected_fingerprint is not None and self.fingerprint != expected_fingerprint:
            self.close()  # before any credential leaves this PC
            raise ManagerError(
                409,
                "fingerprint_mismatch",
                f"{address}의 호스트 키 지문이 신뢰한 값과 다릅니다.",
                "서버가 바뀌었거나 중간자 공격일 수 있습니다. 담당자에게 확인한 뒤 지문을 다시 신뢰하세요.",
            )
        try:
            if key_pem is not None:
                pkey = paramiko.Ed25519Key.from_private_key(io.StringIO(key_pem))
                self._transport.auth_publickey(username, pkey)
            else:
                self._transport.auth_password(username, password or "")
        except (paramiko.SSHException, ValueError, EOFError):
            self.close()
            raise ManagerError(
                401, "ssh_auth_failed", f"{address}에 로그인하지 못했습니다.", "계정과 비밀번호(또는 암호문구)를 확인하세요."
            ) from None

    def run(self, argv: Sequence[str], input: bytes | None = None, timeout: float = 600.0) -> RunResult:  # noqa: A002
        chan = self._transport.open_session(timeout=CONNECT_TIMEOUT)
        chan.exec_command(quote_argv(argv))
        if input is not None:
            chan.sendall(input)
        chan.shutdown_write()
        out, err = bytearray(), bytearray()
        deadline = time.monotonic() + timeout
        while True:
            got = False
            if chan.recv_ready():
                out += chan.recv(65536)
                got = True
            if chan.recv_stderr_ready():
                err += chan.recv_stderr(65536)
                got = True
            if not got:
                if chan.exit_status_ready() and not chan.recv_ready() and not chan.recv_stderr_ready():
                    break
                if time.monotonic() > deadline:
                    chan.close()
                    raise ManagerError(504, "ssh_timeout", "원격 명령이 시간 안에 끝나지 않았습니다.", "서버 상태를 확인하세요.")
                time.sleep(0.02)
        rc = chan.recv_exit_status()
        chan.close()
        return RunResult(rc, out.decode("utf-8", "replace"), err.decode("utf-8", "replace"))

    def stream(self, argv: Sequence[str], on_line: Callable[[str], None], should_stop: Callable[[], bool] | None = None) -> int:
        chan = self._transport.open_session(timeout=CONNECT_TIMEOUT)
        chan.set_combine_stderr(True)
        chan.exec_command(quote_argv(argv))
        buf = b""
        while True:
            if chan.recv_ready():
                buf += chan.recv(65536)
                *lines, buf = buf.split(b"\n")
                for line in lines:
                    on_line(line.decode("utf-8", "replace").rstrip("\r"))
                continue
            if chan.exit_status_ready() and not chan.recv_ready():
                break
            if should_stop is not None and should_stop():
                chan.close()
                return -1
            time.sleep(0.05)
        if buf:
            on_line(buf.decode("utf-8", "replace").rstrip("\r"))
        rc = chan.recv_exit_status()
        chan.close()
        return int(rc)

    def _sftp_client(self) -> Any:
        if self._sftp is None:
            self._sftp = paramiko.SFTPClient.from_transport(self._transport)
        return self._sftp

    def put_file(self, local_path: str, remote_path: str, progress: ProgressBytes | None = None) -> None:
        with open(local_path, "rb") as f:
            self._sftp_client().putfo(f, remote_path, callback=progress)

    def put_bytes(self, data: bytes, remote_path: str) -> None:
        self._sftp_client().putfo(io.BytesIO(data), remote_path)

    def get_file(self, remote_path: str, local_path: str, progress: ProgressBytes | None = None) -> None:
        with open(local_path, "wb") as f:
            self._sftp_client().getfo(remote_path, f, callback=progress)

    def close(self) -> None:
        for obj in (self._sftp, self._transport):
            try:
                if obj is not None:
                    obj.close()
            except Exception:  # noqa: BLE001, S110 - closing must never raise
                pass
        self._sftp = self._transport = None

