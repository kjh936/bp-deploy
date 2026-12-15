from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from manager import validation
from manager.app import create_app
from manager.hypervisor.base import HypervisorConfig
from manager.hypervisor.fake import FakeHypervisor

PORT = 8765
TOKEN = "test-token-abc"
PASSWORD = "Hv-Secret-pw-1"
PASSPHRASE = "correct horse battery"


class FakeFarm:
    """Factory that keeps one FakeHypervisor per id so tests can change its behavior."""

    def __init__(self) -> None:
        self.by_id: dict[str, FakeHypervisor] = {}
        self.overrides: dict[str, dict] = {}
        self.passwords: dict[str, str | None] = {}

    def __call__(self, config: HypervisorConfig, password: str | None) -> FakeHypervisor:
        self.passwords[config.id] = password
        if config.id not in self.by_id:
            self.by_id[config.id] = FakeHypervisor(config, password, **self.overrides.get(config.id, {}))
        self.by_id[config.id].config = config
        return self.by_id[config.id]


@pytest.fixture
def farm() -> FakeFarm:
    return FakeFarm()


@pytest.fixture
def app(farm: FakeFarm, tmp_path: Path):
    return create_app(TOKEN, PORT, tmp_path / "logs", factory=farm)


@pytest.fixture
def client(app) -> TestClient:
    return TestClient(app, base_url=f"http://127.0.0.1:{PORT}", headers={"X-BP-Token": TOKEN})


@pytest.fixture
def project(client: TestClient, tmp_path: Path) -> dict:
    r = client.post("/api/projects", json={"name": "acme-seoul", "folder": str(tmp_path / "proj")})
    assert r.status_code == 201, r.text
    return r.json()


@pytest.fixture
def fake_validator(monkeypatch):
    """Stand-in for bpdeploy.validate so endpoint tests do not depend on the parallel work."""
    calls: list[dict] = []

    def fake(answer, *, extra=None):
        calls.append(answer)
        return {"schema_version": 1, "ok": True, "errors": 0, "warnings": 0, "site_fingerprint": None, "findings": []}

    monkeypatch.setattr(
        validation, "run_validator", lambda answer, secrets_input=None, site_fingerprint=None: fake(answer)
    )
    return calls
