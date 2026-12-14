import sys
import types

import pytest

from manager import validation
from manager.errors import ManagerError
from manager.project import Common, Project, Server

from .conftest import PASSPHRASE


def ha_client(client):
    client.post("/api/hypervisors", json={"kind": "kvm", "address": "10.0.0.5", "username": "u", "password": "pw"})
    client.put("/api/project/topology", json={"topology": "ha6-lab"})
    servers = client.get("/api/project").json()["servers"]
    for i, s in enumerate(servers):
        s.update(hypervisor_id="kvm-01", hostname=f"bp-{s['slot']}", ip=f"10.0.6.{10 + i}")
    client.put("/api/project/servers", json=servers)
    client.put(
        "/api/project/common",
        json={
            "prefix": 24,
            "gateway": "10.0.6.1",
            "dns": ["10.0.6.2"],
            "ntp": ["10.0.6.1"],
            "cluster_cidr": "10.0.6.0/24",
            "public_hostname": "cc.example.com",
        },
    )


def test_build_answer_follows_schema():
    p = Project(
        name="acme",
        topology="ha6-lab",
        common=Common(prefix=24, gateway="10.0.6.1", ntp=["10.0.6.1"]),
        servers=[
            Server(slot=s, hostname=f"bp-{s}", ip="10.0.6.1") for s in ("app1", "app2", "db1", "db2", "rtp1", "rtp2")
        ],
    )
    a = validation.build_answer(p)
    assert a["site"]["mode"] == "ha" and a["schema_version"] == 1
    assert a["cluster"]["config_db"] == {"master": "bp-db1", "slave": "bp-db2"}
    assert a["cluster"]["mongo"]["replset"] == "rs0"  # non-slot strings stay
    rtp = next(h for h in a["hosts"] if h["name"] == "bp-rtp1")
    assert rtp["roles"] == ["rtp"] and "RTP Processor" in rtp["bp_components"]
    single = validation.build_answer(
        Project(name="s", topology="single", servers=[Server(slot="aio", hostname="bp-aio")])
    )
    assert single["site"]["mode"] == "single" and "cluster" not in single


def test_validate_endpoint_with_fake_validator(client, project, fake_validator):
    ha_client(client)
    r = client.post("/api/validate")
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True and body["schema_version"] == 1
    assert len(body["vms"]) == 6 and body["resources"][0]["hypervisor_id"] == "kvm-01"
    assert body["can_deploy"] is False  # no passphrase, hypervisor not trusted
    assert any(f["id"] == "V-31" for f in body["findings"])  # all six on one host
    assert fake_validator and fake_validator[0]["cluster"]["controller"] == "bp-db1"


def test_can_deploy_needs_passphrase_and_trust(client, project, fake_validator):
    ha_client(client)
    fp = client.post("/api/hypervisors/kvm-01/test").json()["fingerprint"]
    client.post("/api/hypervisors/kvm-01/trust", json={"fingerprint": fp})
    assert client.post("/api/validate").json()["can_deploy"] is False
    client.put("/api/session/passphrase", json={"passphrase": PASSPHRASE, "confirm": PASSPHRASE})
    assert client.post("/api/validate").json()["can_deploy"] is True


def test_validator_error_blocks_deploy(client, project, monkeypatch):
    ha_client(client)
    err = {"id": "V-07", "level": "ERROR", "path": "cluster.config_db.slave", "message": "m", "hint": "h"}
    monkeypatch.setattr(
        validation, "run_validator", lambda a, secrets_input=None: {"schema_version": 1, "findings": [err]}
    )
    body = client.post("/api/validate").json()
    assert body["ok"] is False and body["errors"] == 1 and body["can_deploy"] is False
    r = client.post("/api/deploy")
    assert r.status_code == 422 and r.json()["findings"]


def test_env_avx_warning(client, project, farm, fake_validator):
    farm.overrides["kvm-01"] = {"cpu_avx": False}
    ha_client(client)
    body = client.post("/api/validate").json()
    assert any(f["id"] == "ENV-AVX" and f["level"] == "WARN" for f in body["findings"])
    assert body["resources"][0]["cpu_avx"] is False


def test_insufficient_resources(client, project, farm, fake_validator):
    farm.overrides["kvm-01"] = {"free_memory_gb": 1.0}
    ha_client(client)
    assert client.post("/api/validate").json()["resources"][0]["enough"] is False


def test_unreachable_hypervisor_is_not_enough_not_crash(client, project, farm, fake_validator):
    farm.overrides["kvm-01"] = {"reachable": False}
    ha_client(client)
    body = client.post("/api/validate").json()
    assert body["resources"][0]["enough"] is False and body["can_deploy"] is False


def test_deploy_when_allowed_is_stub(client, project, fake_validator):
    ha_client(client)
    fp = client.post("/api/hypervisors/kvm-01/test").json()["fingerprint"]
    client.post("/api/hypervisors/kvm-01/trust", json={"fingerprint": fp})
    client.put("/api/session/passphrase", json={"passphrase": PASSPHRASE, "confirm": PASSPHRASE})
    assert client.post("/api/deploy").status_code == 501


# ---- adapter against the real bpdeploy.validate ----------------------------------------------


def test_adapter_calls_bpdeploy(monkeypatch):
    """Uses a stub module so the adapter contract is checked even before bpdeploy is finished."""
    seen = {}
    stub = types.ModuleType("bpdeploy.validate")

    def validate_answer(answer, secrets_input=None, catalog=None):
        seen.update(answer=answer, secrets_input=secrets_input, catalog=catalog)
        return ["F"]

    stub.validate_answer = validate_answer
    stub.findings_to_json = lambda f: '{"schema_version": 1, "ok": true, "errors": 0, "warnings": 0, "findings": []}'
    import bpdeploy

    monkeypatch.setitem(sys.modules, "bpdeploy.validate", stub)
    monkeypatch.setattr(bpdeploy, "validate", stub, raising=False)
    out = validation.run_validator({"x": 1})
    assert out["ok"] is True and seen["answer"] == {"x": 1} and seen["secrets_input"] is None


def test_adapter_missing_functions_is_500(monkeypatch):
    import bpdeploy

    stub = types.ModuleType("bpdeploy.validate")
    monkeypatch.setitem(sys.modules, "bpdeploy.validate", stub)
    monkeypatch.setattr(bpdeploy, "validate", stub, raising=False)
    with pytest.raises(ManagerError) as e:
        validation.run_validator({})
    assert e.value.status == 500 and e.value.code == "validator_unavailable"


def test_real_bpdeploy_validate_if_ready():
    v = pytest.importorskip("bpdeploy.validate")
    if not (hasattr(v, "validate_answer") and hasattr(v, "findings_to_json")):
        pytest.skip("bpdeploy.validate.validate_answer/findings_to_json not implemented yet (input member)")
    out = validation.run_validator({"schema_version": 1})
    assert {"schema_version", "ok", "errors", "warnings", "findings"} <= set(out)
    merged = validation.merge(out, [validation.finding("V-31", "WARN", "x", "m")])
    assert merged["warnings"] >= 1
