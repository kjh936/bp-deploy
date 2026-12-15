# ruff: noqa: E501  (Korean messages count as double width)
"""Process-wide state of one manager run. Secrets exist only here, in memory."""

from __future__ import annotations

import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .errors import ManagerError, no_project
from .hypervisor import default_factory
from .hypervisor.base import Hypervisor, HypervisorConfig, HypervisorFactory
from .jobs import JobStore
from .project import Project, save
from .sshconn import SshConn

VmConnect = Callable[[str, str], SshConn]  # (ip, deploy_ssh private key PEM) -> logged-in session


SshConnect = Callable[[str], SshConn]  # (hypervisor id) -> logged-in session to that KVM host (image build server)


def default_vm_connect(ip: str, key_pem: str) -> SshConn:
    """Public-key login as root with the deploy_ssh key derived from the site passphrase.

    The VM host key is not pinned: key authentication sends nothing a fake server could reuse,
    and VM host keys are created during first boot.
    """
    from .sshconn import ParamikoConn

    return ParamikoConn(ip, 22, "root", key_pem=key_pem, timeout=5.0)


class AppState:
    def __init__(
        self,
        token: str,
        port: int,
        log_dir: Path,
        factory: HypervisorFactory | None = None,
        vm_connect: VmConnect | None = None,
        ssh_connect: SshConnect | None = None,
    ) -> None:
        self.token = token
        self.port = port
        self.log_dir = log_dir
        self.factory: HypervisorFactory = factory or default_factory
        self.project: Project | None = None
        self.project_path: Path | None = None
        self.hv_passwords: dict[str, str] = {}  # hypervisor id -> password (memory only)
        self.passphrase: str | None = None  # site passphrase (memory only)
        self._master: tuple[str, str, bytes] | None = None  # (site name, passphrase, key); memory only
        self.seen_fingerprints: dict[str, str] = {}  # hypervisor id -> last fingerprint from test
        self.vm_connect: VmConnect = vm_connect or default_vm_connect
        self.ssh_connect: SshConnect = ssh_connect or self._default_ssh_connect
        self.imagebuild_poll_interval = 3.0  # seconds between reads of the build log on the build server
        self.join_poll_interval = 5.0  # single: seconds between bp-status reads while watching the join
        self.join_watch_timeout = 7200.0
        self.addnode_wait_timeout = 3600.0  # 증설: seconds to wait for the new VMs' first-boot
        self.status_ttl = 2.0  # seconds a VM status stays cached (the screen polls every 2 s)
        self.deploy_runtime: dict[str, dict[str, Any]] = {}  # slot -> {"stage", "error"} of this run
        self.status_cache: dict[str, tuple[float, dict[str, Any]]] = {}
        self.cleanup_previews: dict[str, dict[str, Any]] = {}  # confirm_id -> {mode, slot, ids} shown to the person
        self.lock = threading.RLock()
        self.shutdown_requested = False
        self.jobs = JobStore(lambda: self.project_path.parent if self.project_path else None, self.secret_values)

    def secret_values(self) -> list[str]:
        vals = list(self.hv_passwords.values())
        if self.passphrase:
            vals.append(self.passphrase)
        vals.append(self.token)
        return vals

    def require_project(self) -> Project:
        if self.project is None:
            raise no_project()
        return self.project

    def save_project(self) -> None:
        project = self.require_project()
        assert self.project_path is not None
        save(project, self.project_path, self.secret_values())

    def master_key(self) -> bytes | None:
        """Scrypt master key for (passphrase, site name), cached in memory (~1 s to derive)."""
        if not self.passphrase or self.project is None or not self.project.site_name:
            return None
        site = self.project.site_name
        if self._master is not None and self._master[:2] == (site, self.passphrase):
            return self._master[2]
        from bpdeploy.derive import derive_master_key

        key = derive_master_key(self.passphrase, site)
        self._master = (site, self.passphrase, key)
        return key

    def clear_passphrase(self) -> None:
        self.passphrase = None
        self._master = None

    def open(self, project: Project, path: Path) -> None:
        self.project, self.project_path = project, path
        self.hv_passwords.clear()
        self.seen_fingerprints.clear()
        self.deploy_runtime.clear()
        self.status_cache.clear()
        self.cleanup_previews.clear()
        self.clear_passphrase()

    def _default_ssh_connect(self, hv_id: str) -> SshConn:
        """SSH to a registered KVM host with the pinned host key (D-33). The password stays in memory."""
        from .sshconn import ParamikoConn

        entry = next((h for h in self.require_project().hypervisors if h.id == hv_id), None)
        if entry is None or entry.kind != "kvm":
            raise ManagerError(404, "hypervisor_not_found", "빌드 서버로 쓸 KVM 호스트를 찾을 수 없습니다.", "2단계에서 KVM 호스트를 추가하세요.")
        if not entry.trusted_fingerprint:
            raise ManagerError(409, "not_trusted", "지문을 확인하지 않은 하이퍼바이저입니다.", "[연결 테스트] 후 지문을 확인하세요.")
        return ParamikoConn(
            entry.address, entry.port, entry.username,
            password=self.hv_passwords.get(hv_id), expected_fingerprint=entry.trusted_fingerprint,
        )  # fmt: skip

    def hypervisor(self, hv_id: str) -> Hypervisor:
        project = self.require_project()
        entry = next((h for h in project.hypervisors if h.id == hv_id), None)
        if entry is None:
            raise ManagerError(404, "hypervisor_not_found", "하이퍼바이저를 찾을 수 없습니다.", "목록을 새로 고치세요.")
        config = HypervisorConfig(**entry.model_dump())
        return self.factory(config, self.hv_passwords.get(hv_id))
