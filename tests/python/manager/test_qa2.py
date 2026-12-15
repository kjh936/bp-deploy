# ruff: noqa: E501, F811
"""QA round 2 (manager): grown answer from the controller (D-78), durable add-node done (D-79), abandon (D-80),
partial resources on resume (N7)."""

from __future__ import annotations

import json

import yaml

from manager import validation
from manager.deploy import DeployService

from .kvmfake import FakeVm, status_json
from .test_addnode import controller, image, new_server  # noqa: F401
from .test_cleanup import run_cleanup
from .test_deploy import all_done, app, deploy, ledger, ready, vms  # noqa: F401
from .test_qa1 import add_node, rtp3_resources, started_cluster

CURRENT = "/etc/bp-deploy/answer.yaml"
PENDING = "/etc/bp-deploy/add-node-pending.json"
MARKER = "/var/lib/bp-deploy/markers/cluster-joined"


def failed_add_node(client, app, vms, tmp_path):
    """A started cluster and an add-node that stopped at the join (rc 2): VM exists, not part of the cluster."""
    started_cluster(client, app, vms)
    ctl = controller(vms, app)
    ctl.join_rc = 2
    nv = vms.setdefault(new_server()["ip"], FakeVm())
    nv.up, nv.status = True, status_json("done", "F90")
    assert add_node(client, app, tmp_path)["state"] == "failed"
    return ctl, nv


# ---- N1 -----------------------------------------------------------------------------------------------------------------


def test_n1_grown_answer_is_the_controller_answer_plus_new_hosts(client, app, vms, farm, ready, tmp_path):
    from bpdeploy.validate import validate_add_node

    started_cluster(client, app, vms)
    ctl = controller(vms, app)
    wizard = validation.build_answer(app.state.bp.require_project())  # the wizard path adds keys the manager never builds
    wizard["options"] = {"redis_cluster": False}
    wizard["site"]["search_domain"] = "corp.example.com"
    ctl.files[CURRENT] = yaml.safe_dump(wizard, sort_keys=False)
    nv = vms.setdefault(new_server()["ip"], FakeVm())
    nv.up, nv.status = True, status_json("done", "F90")
    res = client.post("/api/add-node/check", json={"image_path": image(tmp_path), "servers": [new_server()]}).json()
    assert res["ok"] is True and not [f for f in res["findings"] if f["id"] == "V-27"], res["findings"]
    assert add_node(client, app, tmp_path)["state"] == "succeeded"
    sent = yaml.safe_load(ctl.files["/etc/bp-deploy/answer.add-node.yaml"])
    assert sent["options"] == wizard["options"] and sent["site"]["search_domain"] == "corp.example.com"
    assert sent["hosts"][:-1] == wizard["hosts"] and sent["hosts"][-1]["name"] == "bp-rtp3"
    assert not validate_add_node(sent, ["bp-rtp3"], current=wizard, controller="bp-db1")


def test_n1_unreadable_controller_answer_stops_the_check(client, app, vms, farm, ready, tmp_path):
    deploy(client, app)
    ctl = controller(vms, app)
    del ctl.files[CURRENT]
    res = client.post("/api/add-node/check", json={"image_path": image(tmp_path), "servers": [new_server()]}).json()
    assert res["ok"] is False and "ENV-ANSWER" in {f["id"] for f in res["findings"]}


# ---- N2 -----------------------------------------------------------------------------------------------------------------


def test_n2_marker_on_the_vm_blocks_resume_retry_and_cleanup_and_fixes_the_ledger(client, app, vms, farm, ready, tmp_path):
    ctl, nv = failed_add_node(client, app, vms, tmp_path)
    nv.files[MARKER] = "x"  # the playbook finished on the new node but its result never came back
    body = {"image_path": image(tmp_path), "servers": [new_server()]}
    r = client.post("/api/add-node", json=body)
    assert r.status_code == 409 and r.json()["error"]["code"] == "already_joined"
    assert all(x.get("add_node_done") for x in rtp3_resources(client))
    # now the normal rules apply: no retry, no recreate
    assert client.post("/api/deploy/vms/rtp3/retry").json()["error"]["code"] == "cluster_join_started"
    assert client.post("/api/deploy/cleanup/preview", json={"mode": "recreate_vm", "slot": "rtp3"}).json()["error"]["code"] == "cluster_join_started"


def test_n2_done_list_on_the_controller_blocks_cleanup_and_retry(client, app, vms, farm, ready, tmp_path):
    ctl, nv = failed_add_node(client, app, vms, tmp_path)
    ctl.files[PENDING] = json.dumps({"pending": [], "done": ["bp-rtp3"], "updated_at": "2026-12-15T10:00:00+09:00"})
    r = client.post("/api/deploy/cleanup/preview", json={"mode": "recreate_vm", "slot": "rtp3"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "already_joined"
    assert all(x.get("add_node_done") for x in rtp3_resources(client))


def test_n2_retry_checks_before_rerunning(client, app, vms, farm, ready, tmp_path):
    ctl, nv = failed_add_node(client, app, vms, tmp_path)
    nv.files[MARKER] = "x"
    r = client.post("/api/deploy/vms/rtp3/retry")
    assert r.status_code == 409 and r.json()["error"]["code"] == "already_joined"
    assert not [c for c in nv.calls if c[:1] == ["bp-firstboot"]]


def test_n2_unreachable_vm_refuses_deletion_but_not_when_there_is_no_vm(client, app, vms, farm, ready, tmp_path):
    ctl, nv = failed_add_node(client, app, vms, tmp_path)
    nv.up = False  # cannot tell whether it joined
    r = client.post("/api/deploy/cleanup/preview", json={"mode": "recreate_vm", "slot": "rtp3"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "join_state_unknown"
    nv.up = True  # reachable, no marker, not in done: allowed
    shown, cleaned = run_cleanup(client, app, "recreate_vm", "rtp3")
    assert cleaned["state"] == "succeeded"


def test_n2_unreachable_vm_with_no_vm_resource_may_be_cleaned(client, app, vms, farm, ready, tmp_path):
    started_cluster(client, app, vms)
    controller(vms, app)
    fake = farm.by_id["kvm-01"]
    fake.fail_create_for.add("bp-rtp3")
    assert add_node(client, app, tmp_path)["state"] == "failed"
    assert vms.get(new_server()["ip"]) is None or not vms[new_server()["ip"]].up
    _shown, cleaned = run_cleanup(client, app, "recreate_vm", "rtp3")
    assert cleaned["state"] == "succeeded"


def test_n2_old_pending_format_is_read_as_pending():
    from manager.joinguard import pending_lists

    assert pending_lists(json.dumps({"targets": ["a"]})) == (["a"], [])
    assert pending_lists(json.dumps({"pending": ["a"], "done": ["b"], "updated_at": "t"})) == (["a"], ["b"])


# ---- N4 -----------------------------------------------------------------------------------------------------------------


def test_n4_abandon_runs_on_the_controller_and_frees_the_slot_for_cleanup(client, app, vms, farm, ready, tmp_path):
    ctl, nv = failed_add_node(client, app, vms, tmp_path)
    r = client.post("/api/add-node/abandon", json={"slot": "rtp3"})
    assert r.status_code == 200, r.text
    assert ["bp-cluster-join", "--abandon-add-node", "bp-rtp3"] in ctl.calls
    assert "rtp3" not in {s["slot"] for s in client.get("/api/project").json()["servers"]}
    assert rtp3_resources(client)  # still listed in the ledger, nothing deleted
    nv.up = False  # even an unreachable VM: the controller already checked the marker
    shown, cleaned = run_cleanup(client, app, "recreate_vm", "rtp3")
    assert cleaned["state"] == "succeeded" and {x["slot"] for x in shown["resources"]} == {"rtp3"}
    assert not [x for x in rtp3_resources(client) if x["state"] != "deleted"]


def test_n4_abandon_refusals(client, app, vms, farm, ready, tmp_path):
    ctl, nv = failed_add_node(client, app, vms, tmp_path)
    assert client.post("/api/add-node/abandon", json={"slot": "rtp1"}).json()["error"]["code"] == "not_abandonable"  # an original server
    ctl.abandon_rc = 2  # the controller says no (V-27)
    r = client.post("/api/add-node/abandon", json={"slot": "rtp3"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "abandon_refused"
    assert "rtp3" in {s["slot"] for s in client.get("/api/project").json()["servers"]}  # nothing changed
    ctl.abandon_rc = 0
    before = len(ctl.calls)
    nv.files[MARKER] = "x"
    assert client.post("/api/add-node/abandon", json={"slot": "rtp3"}).json()["error"]["code"] == "already_joined"
    assert not [c for c in ctl.calls[before:] if c[:2] == ["bp-cluster-join", "--abandon-add-node"]]


def test_n4_screen_has_the_abandon_button():
    from pathlib import Path

    js = (Path(__file__).resolve().parents[3] / "manager" / "web" / "addnode" / "addnode.js").read_text(encoding="utf-8")
    assert "/api/add-node/abandon" in js and "증설 포기" in js


# ---- N7 -----------------------------------------------------------------------------------------------------------------


def test_n7_vm_created_but_other_planned_resource_not_is_partial(client, app, vms, farm, ready, tmp_path):
    ctl, nv = failed_add_node(client, app, vms, tmp_path)
    mine = rtp3_resources(client)
    assert {x["kind"] for x in mine} > {"vm"} and len(mine) > 1  # more than the VM is planned
    other = next(x for x in mine if x["kind"] != "vm")
    DeployService(app.state.bp).ledger().update(other["id"], state="creating")
    ctl.join_rc = 0
    r = client.post("/api/add-node", json={"image_path": image(tmp_path), "servers": [new_server()]})
    assert r.status_code == 409 and r.json()["error"]["code"] == "partial_resources"
