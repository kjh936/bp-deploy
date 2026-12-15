# ruff: noqa: E501
"""Deploying to VMware through the service (fake hypervisor): input delivery, ledger, DRS rules (T-21 logic)."""

from __future__ import annotations

import base64
import gzip
import json
from pathlib import Path

import pytest
import yaml

from manager.app import create_app

from .conftest import PASSPHRASE, PASSWORD, PORT, TOKEN

SLOTS = ("app1", "app2", "db1", "db2", "rtp1", "rtp2")


@pytest.fixture
def app(farm, tmp_path):
    app = create_app(TOKEN, PORT, tmp_path / "logs", factory=farm, vm_connect=lambda ip, key: None)  # type: ignore[arg-type,return-value]
    app.state.bp.status_ttl = 0
    return app


def add_hv(client, kind):
    client.post("/api/hypervisors", json={"kind": kind, "address": f"{kind}.lab", "username": "admin", "password": PASSWORD})
    hv_id = next(h["id"] for h in client.get("/api/hypervisors").json() if h["kind"] == kind)
    fp = client.post(f"/api/hypervisors/{hv_id}/test").json()["fingerprint"]
    client.post(f"/api/hypervisors/{hv_id}/trust", json={"fingerprint": fp})
    return hv_id


def prepare(client, project, tmp_path, kind="vcenter", topology="ha6-lab", options=None):
    image = tmp_path / "bp-5.1.0-ol9.6-b03.ova"
    image.write_bytes(b"ova bytes" * 50)
    hv = add_hv(client, kind)
    client.put("/api/project/topology", json={"topology": topology, "single_slot": "aio" if topology == "single" else None})
    servers = client.get("/api/project").json()["servers"]
    for s in servers:
        s.update(hypervisor_id=hv, hostname=f"bp-{s['slot']}", ip=f"10.0.6.{10 + len(s['slot'])}{SLOTS.index(s['slot']) if s['slot'] in SLOTS else 0}")
        s["placement"] = {"datastore": "ds1", "network": "pg-mgmt", "cluster": "c1" if kind == "vcenter" else None, "host": "esx1" if kind == "esxi" else None}
    r = client.put("/api/project/servers", json=servers)
    assert r.status_code == 200, r.text
    client.put("/api/project", json={"image": {"path": str(image)}})
    client.put("/api/project/common", json={
        "prefix": 24, "gateway": "10.0.6.1", "dns": ["10.0.6.2", "10.0.6.3"], "ntp": ["10.0.6.1"], "search_domain": "lab.local",
        "cluster_cidr": "10.0.6.0/24", "public_hostname": "cc.example.com", "timezone": "Asia/Seoul",
    })  # fmt: skip
    if options:
        r = client.put("/api/project/options", json=options)
        assert r.status_code == 200, r.text
    client.put("/api/session/passphrase", json={"passphrase": PASSPHRASE, "confirm": PASSPHRASE})
    return {"hv": hv, "image": image, "folder": Path(client.get("/api/project").json()["path"]).parent}


def deploy(client, app):
    r = client.post("/api/deploy")
    assert r.status_code == 202, r.text
    return app.state.bp.jobs.wait(r.json()["job_id"]).to_dict()


def specs(farm, hv):
    return {s.slot: s for s in farm.by_id[hv].vms.values()}


def test_vcenter_deploy_sends_ovf_properties_and_records_only_the_vm(client, app, farm, project, fake_validator, tmp_path):
    ctx = prepare(client, project, tmp_path)
    job = deploy(client, app)
    assert job["state"] == "succeeded", job
    fake = farm.by_id[ctx["hv"]]
    assert fake.images == {}  # no standing image on VMware
    led = json.loads((ctx["folder"] / "deploy-ledger.json").read_text(encoding="utf-8"))
    assert sorted(r["kind"] for r in led["resources"]) == ["vm"] * 6
    sp = specs(farm, ctx["hv"])["db1"]
    assert sp.topology == "ha6-lab" and sp.input_mode == "ovf_properties" and sp.seed_iso is None
    assert sp.image_ref == str(ctx["image"])
    p = sp.properties
    assert p["bp.hostname"] == "bp-db1" and p["bp.prefix"] == "24" and p["bp.gateway"] == "10.0.6.1"
    assert p["bp.dns"] == "10.0.6.2,10.0.6.3" and p["bp.search_domain"] == "lab.local" and p["bp.timezone"] == "Asia/Seoul"
    assert p["bp.site_name"] == "acme-seoul" and p["bp.bp_version"] == "5.1.0" and p["bp.public_hostname"] == "cc.example.com"
    assert p["bp.slot.rtp2.hostname"] == "bp-rtp2" and p["bp.slot.app1.ip"]
    assert p["bp.site_passphrase"] == PASSPHRASE == p["bp.site_passphrase_confirm"]
    assert p["bp.opt.mongo_auth"] == "false" and not any(k.startswith("bp.option.") for k in p)
    assert "bp.answer_b64" not in p


def test_passphrase_stays_out_of_ledger_logs_and_job_files(client, app, farm, project, fake_validator, tmp_path):
    ctx = prepare(client, project, tmp_path)
    deploy(client, app)
    for f in ctx["folder"].rglob("*"):
        if f.is_file():
            text = f.read_text(encoding="utf-8", errors="ignore")
            assert PASSPHRASE not in text and PASSWORD not in text, f


def test_esxi_standalone_defaults_to_seed_iso_with_passphrase_file(client, app, farm, project, fake_validator, tmp_path):
    ctx = prepare(client, project, tmp_path, kind="esxi", topology="single")
    assert client.get("/api/project").json()["options"]["vmware_input"] == "seed_iso"
    assert deploy(client, app)["state"] == "succeeded"
    sp = specs(farm, ctx["hv"])["aio"]
    assert sp.input_mode == "seed_iso" and sp.seed_iso and not sp.properties
    from manager import seediso

    files = seediso.read_seed_iso(sp.seed_iso)
    assert files["site-passphrase"].decode() == PASSPHRASE and b"bp-aio" in files["meta-data"]
    led = json.loads((ctx["folder"] / "deploy-ledger.json").read_text(encoding="utf-8"))
    assert [r["kind"] for r in led["resources"]] == ["seed_iso", "vm"] and led["resources"][0]["ref"].startswith("dc1|")


def test_esxi_guestinfo_keys_carry_the_option_marker(client, app, farm, project, fake_validator, tmp_path):
    ctx = prepare(client, project, tmp_path, kind="esxi", topology="single", options={"vmware_input": "guestinfo"})
    assert deploy(client, app)["state"] == "succeeded"
    sp = specs(farm, ctx["hv"])["aio"]
    assert sp.input_mode == "guestinfo" and sp.seed_iso is None
    assert sp.properties["bp.option.single.aio"] == "1" and sp.properties["bp.hostname"] == "bp-aio"
    assert "bp.slot.aio.hostname" not in sp.properties  # single has no category 3


def test_esxi_with_ovf_properties_is_refused(client, project, fake_validator, tmp_path):
    prepare(client, project, tmp_path, kind="esxi", topology="single")
    r = client.put("/api/project/options", json={"vmware_input": "ovf_properties"})
    assert r.status_code == 422 and r.json()["error"]["code"] == "esxi_ovf_properties"


def test_vmware_needs_an_ova_and_placement(client, project, fake_validator, tmp_path):
    ctx = prepare(client, project, tmp_path)
    qcow = tmp_path / "x.qcow2"
    qcow.write_bytes(b"x")
    client.put("/api/project", json={"image": {"path": str(qcow)}})
    r = client.post("/api/deploy")
    assert r.status_code == 422 and r.json()["error"]["code"] == "bad_image"
    client.put("/api/project", json={"image": {"path": str(ctx["image"])}})
    servers = client.get("/api/project").json()["servers"]
    servers[0]["placement"]["network"] = None
    client.put("/api/project/servers", json=servers)
    r = client.post("/api/deploy")
    assert r.status_code == 422 and r.json()["error"]["code"] == "no_placement"


def test_answer_b64_for_topologies_without_wizard_slots(client, project, fake_validator, tmp_path):
    from manager import ovfprops, validation
    from manager.project import Project, Server

    prepare(client, project, tmp_path)
    p = Project.model_validate(client.get("/api/project").json())
    p.topology = "custom"
    p.site_name = "acme-seoul"
    srv = Server(slot="h1", hostname="bp-h1", ip="10.0.6.20")
    answer = {"schema_version": 1, "site": {"name": "acme-seoul", "bp_version": "5.1.0"}, "hosts": [{"name": "bp-h1"}]}
    props = ovfprops.vmware_properties(p, answer, srv, "ovf_properties", PASSPHRASE)
    assert props["bp.node_name"] == "bp-h1" and not any(k.startswith("bp.slot.") for k in props)
    assert yaml.safe_load(gzip.decompress(base64.b64decode(props["bp.answer_b64"]))) == answer
    assert validation is not None


def test_drs_rules_for_redundant_pairs_are_optional_and_recorded(client, app, farm, project, fake_validator, tmp_path):
    ctx = prepare(client, project, tmp_path)
    deploy(client, app)
    assert farm.by_id[ctx["hv"]].rules == []  # default off

    client.put("/api/project/options", json={"drs_anti_affinity": True})
    # a second deployment needs an empty ledger: use a fresh project folder
    ctx2 = prepare_second(client, tmp_path)
    assert deploy(client, app)["state"] == "succeeded"
    fake = farm.by_id[ctx2]
    names = sorted(n for _c, n, _r in fake.rules)
    assert "bp-acme2-config-db" in names and "bp-acme2-redis" in names and "bp-acme2-web" in names
    assert all(c == "c1" and len(r) >= 2 for c, _n, r in fake.rules)


def prepare_second(client, tmp_path):
    r = client.post("/api/projects", json={"name": "acme2", "folder": str(tmp_path / "proj2")})
    assert r.status_code == 201
    ctx = prepare(client, r.json(), tmp_path, options={"drs_anti_affinity": True})
    return ctx["hv"]


def test_drs_rule_failure_does_not_fail_the_deploy(client, app, farm, project, fake_validator, tmp_path):
    ctx = prepare(client, project, tmp_path, options={"drs_anti_affinity": True})
    client.post(f"/api/hypervisors/{ctx['hv']}/test")
    farm.by_id[ctx["hv"]].fail_rule = True
    job = deploy(client, app)
    assert job["state"] == "succeeded"
    led = json.loads((ctx["folder"] / "deploy-ledger.json").read_text(encoding="utf-8"))
    assert {r["state"] for r in led["resources"] if r["kind"] == "drs_rule"} == {"creating"}  # traced, never created
