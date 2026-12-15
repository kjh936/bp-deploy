# ruff: noqa: E501, F811
"""QA round 3 (manager): abandon fails closed, the join guard trusts the ledger, add-node slots are locked, abandon holds the jobs."""

from __future__ import annotations

import threading

from manager.deploy import DeployService

from .kvmfake import FakeVmConn
from .test_addnode import controller, image, new_server  # noqa: F401
from .test_deploy import all_done, app, deploy, ledger, ready, vms  # noqa: F401
from .test_qa1 import rtp3_resources
from .test_qa2 import failed_add_node


def _strip_ledger(app, keys):
    led = DeployService(app.state.bp).ledger()
    data = led.read()
    for r in data["resources"]:
        if r.get("slot") == "rtp3":
            for k in keys:
                r.pop(k, None)
    led._write(data)  # noqa: SLF001


def test_ledger_records_hostname_and_ip(client, app, vms, farm, ready, tmp_path):
    failed_add_node(client, app, vms, tmp_path)
    rs = rtp3_resources(client)
    assert rs and all(r["hostname"] == "bp-rtp3" and r["ip"] == new_server()["ip"] for r in rs)


def test_abandon_unreachable_vm_refuses(client, app, vms, farm, ready, tmp_path):
    ctl, nv = failed_add_node(client, app, vms, tmp_path)
    nv.up = False
    r = client.post("/api/add-node/abandon", json={"slot": "rtp3"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "join_state_unknown"
    assert not [c for c in ctl.calls if c[:2] == ["bp-cluster-join", "--abandon-add-node"]]


def test_guard_uses_ledger_values_not_project_edits(client, app, vms, farm, ready, tmp_path):
    ctl, nv = failed_add_node(client, app, vms, tmp_path)
    nv.files["/var/lib/bp-deploy/markers/cluster-joined"] = "x"
    proj = app.state.bp.require_project()
    for s in proj.servers:  # an edit that points at another host must not fool the guard
        if s.slot == "rtp3":
            s.ip, s.hostname = "10.9.9.9", "bp-other"
    r = client.post("/api/deploy/cleanup/preview", json={"mode": "recreate_vm", "slot": "rtp3"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "already_joined"


def test_guard_fails_closed_without_ledger_identity(client, app, vms, farm, ready, tmp_path):
    ctl, nv = failed_add_node(client, app, vms, tmp_path)
    _strip_ledger(app, ["hostname", "ip"])
    r = client.post("/api/deploy/cleanup/preview", json={"mode": "recreate_vm", "slot": "rtp3"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "join_state_unknown"


def test_guard_without_project_slot_still_checks(client, app, vms, farm, ready, tmp_path):
    ctl, nv = failed_add_node(client, app, vms, tmp_path)
    nv.files["/var/lib/bp-deploy/markers/cluster-joined"] = "x"
    proj = app.state.bp.require_project()
    proj.servers = [s for s in proj.servers if s.slot != "rtp3"]
    r = client.post("/api/deploy/cleanup/preview", json={"mode": "recreate_vm", "slot": "rtp3"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "already_joined"


def test_edit_cannot_drop_or_change_open_add_node_slot(client, app, vms, farm, ready, tmp_path):
    failed_add_node(client, app, vms, tmp_path)
    servers = client.get("/api/project").json()["servers"]
    r = client.put("/api/project/servers", json=[s for s in servers if s["slot"] != "rtp3"])
    assert r.status_code == 409 and r.json()["error"]["code"] == "add_node_slot_locked"
    changed = [dict(s, ip="10.9.9.9") if s["slot"] == "rtp3" else s for s in servers]
    assert client.put("/api/project/servers", json=changed).json()["error"]["code"] == "add_node_slot_locked"
    r = client.put("/api/project/topology", json={"topology": "single"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "add_node_slot_locked"
    assert "rtp3" in {s["slot"] for s in client.get("/api/project").json()["servers"]}
    assert client.put("/api/project/servers", json=servers).status_code == 200  # unchanged is fine


def test_abandon_blocks_jobs_while_it_runs(client, app, vms, farm, ready, tmp_path, monkeypatch):
    ctl, nv = failed_add_node(client, app, vms, tmp_path)
    jobs = app.state.bp.jobs
    seen = {}
    orig = FakeVmConn.run

    def slow(self, argv, *a, **k):
        if argv[:2] == ["bp-cluster-join", "--abandon-add-node"]:
            try:
                jobs.submit("cleanup", lambda ctx: None)
            except Exception as e:  # noqa: BLE001
                seen["code"] = getattr(e, "code", None)
            seen["any"] = jobs.any_active()
        return orig(self, argv, *a, **k)

    monkeypatch.setattr(FakeVmConn, "run", slow)
    t = threading.Thread(target=lambda: client.post("/api/add-node/abandon", json={"slot": "rtp3"}))
    t.start()
    t.join(30)
    assert seen.get("code") == "job_running" and seen["any"] is True
    assert not jobs.any_active()
