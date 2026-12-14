"""Process-wide state of one manager run. Secrets exist only here, in memory."""

from __future__ import annotations

import threading
from pathlib import Path

from .errors import ManagerError, no_project
from .hypervisor import default_factory
from .hypervisor.base import Hypervisor, HypervisorConfig, HypervisorFactory
from .jobs import JobStore
from .project import Project, save


class AppState:
    def __init__(self, token: str, port: int, log_dir: Path, factory: HypervisorFactory | None = None) -> None:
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
        self.clear_passphrase()

    def hypervisor(self, hv_id: str) -> Hypervisor:
        project = self.require_project()
        entry = next((h for h in project.hypervisors if h.id == hv_id), None)
        if entry is None:
            raise ManagerError(404, "hypervisor_not_found", "하이퍼바이저를 찾을 수 없습니다.", "목록을 새로 고치세요.")
        config = HypervisorConfig(**entry.model_dump())
        return self.factory(config, self.hv_passwords.get(hv_id))
