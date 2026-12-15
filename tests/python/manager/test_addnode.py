# ruff: noqa: E501, F811
"""증설: cluster-release.json 비교(V-32, T-24), V-27, V-31 경고, 컨트롤러에서 bp-cluster-join --add-node."""

from __future__ import annotations

import json

from manager import validation
from manager.project import Common, HypervisorEntry, ImageRef, Project, Server

from .conftest import PASSPHRASE
from .kvmfake import FakeVm
from .test_deploy import SLOTS, all_done, app, deploy, ip_of, ledger, ready, statuses, vms  # noqa: F401

RELEASE = {
    "schema_version": 1, "cluster_name": "default", "site_name": "acme-seoul", "bp_version": "5.1.0",
    "image_name": "bp-5.1.0-ol9.6-b03", "image_build": "b03", "os_release": "9.6", "recorded_at": "2026-12-14T14:02:11+09:00",
    "recorded_by": "cluster-join", "history": [],
}  # fmt: skip


def new_server(slot="rtp3", **kw):
    s = {"slot": slot, "hostname": f"bp-{slot}", "ip": "10.0.6.30", "hypervisor_id": "kvm-01", "template": "rtp1",
         "placement": {"pool": "default", "network": "br0"}}  # fmt: skip
    s.update(kw)
    return s


def image(tmp_path, name="bp-5.1.0-ol9.6-b05.qcow2"):
    p = tmp_path / name
    p.write_bytes(b"img")
    return str(p)


def controller(vms, app, release=RELEASE):
    """The controller VM: cluster-release.json and the answer.yaml it was deployed with."""
    import yaml

    vm = vms.setdefault(ip_of("db1"), FakeVm())
    vm.up = True
    project = app.state.bp.require_project()
    if "/etc/bp-deploy/answer.yaml" not in vm.files:
        vm.files["/etc/bp-deploy/answer.yaml"] = yaml.safe_dump(validation.build_answer(project), sort_keys=False, allow_unicode=True)
    if release is not None:
        vm.files["/etc/bp-deploy/cluster-release.json"] = json.dumps(release)
    return vm


def check(client, tmp_path, name="bp-5.1.0-ol9.6-b05.qcow2", servers=None):
    r = client.post("/api/add-node/check", json={"image_path": image(tmp_path, name), "servers": servers or [new_server()]})
    assert r.status_code == 200, r.text
    return r.json()


def ids(res):
    return {(f["id"], f["level"]) for f in res["findings"]}


def test_same_bp_version_other_build_is_a_warning_only(client, app, vms, ready, tmp_path):
    deploy(client, app)
    controller(vms, app)
    res = check(client, tmp_path)
    assert ("V-32", "WARN") in ids(res) and res["ok"] is True and res["can_add"] is True
    assert res["release"]["bp_version"] == "5.1.0" and res["image"] == {
        "bp_version": "5.1.0", "os_release": "9.6", "build": "05", "image_name": "bp-5.1.0-ol9.6-b05",
    }
    assert res["servers"][0]["template"] == "rtp1" and res["servers"][0]["vcpu"] == 4  # size copied from the template slot


def test_same_build_is_quiet(client, app, vms, ready, tmp_path):
    deploy(client, app)
    controller(vms, app)
    assert not [f for f in check(client, tmp_path, "bp-5.1.0-ol9.6-b03.qcow2")["findings"] if f["id"] == "V-32"]


def test_t24_other_bp_version_stops_and_v31_shows(client, app, vms, farm, ready, tmp_path):
    deploy(client, app)
    controller(vms, app)
    res = check(client, tmp_path, "bp-5.2.0-ol9.6-b01.qcow2")
    assert ("V-32", "ERROR") in ids(res) and res["ok"] is False and res["can_add"] is False
    assert ("V-31", "WARN") in ids(res)  # db1 and db2 sit on the same KVM host in this fixture
    r = client.post("/api/add-node", json={"image_path": image(tmp_path, "bp-5.2.0-ol9.6-b01.qcow2"), "servers": [new_server()]})
    assert r.status_code == 422 and r.json()["error"]["code"] == "cannot_add_node"
    assert r.json()["findings"] and len(client.get("/api/project").json()["servers"]) == 6  # nothing was added


def test_missing_release_file_is_an_error(client, app, vms, ready, tmp_path):
    deploy(client, app)
    controller(vms, app, release=None)
    res = check(client, tmp_path)
    assert ("V-32", "ERROR") in ids(res) and "record-release" in json.dumps(res["findings"], ensure_ascii=False)


def test_paired_role_cannot_be_added_v27(client, app, vms, ready, tmp_path):
    deploy(client, app)
    controller(vms, app)
    res = check(client, tmp_path, servers=[new_server("db3", template="db2")])
    assert ("V-27", "ERROR") in ids(res) and res["ok"] is False
    cfg = check(client, tmp_path, servers=[new_server("app3", template="app2")])
    assert ("V-27", "ERROR") in ids(cfg)  # app2 is a Config Server in ha6-lab
    assert ("V-27", "ERROR") not in ids(check(client, tmp_path, servers=[new_server("rtp4", template="rtp2")]))


def test_input_errors(client, app, vms, ready, tmp_path):
    deploy(client, app)
    controller(vms, app)
    body = {"image_path": image(tmp_path), "servers": [new_server("rtp1")]}  # slot already used
    assert client.post("/api/add-node/check", json=body).json()["error"]["code"] == "bad_new_server"
    body["servers"] = [new_server("zzz9", template=None)]
    assert client.post("/api/add-node/check", json=body).json()["error"]["code"] == "unknown_template"
    assert client.post("/api/add-node/check", json={"image_path": image(tmp_path, "mystery.qcow2"), "servers": [new_server()]}).json()["error"]["code"] == "bad_image_name"
    assert client.post("/api/add-node/check", json={"image_path": str(tmp_path / "none.qcow2"), "servers": [new_server()]}).status_code == 422
    assert client.post("/api/add-node/check", json={"image_path": image(tmp_path), "servers": []}).json()["error"]["code"] == "no_servers"
    client.delete("/api/session/passphrase")
    assert client.post("/api/add-node/check", json={"image_path": image(tmp_path), "servers": [new_server()]}).json()["error"]["code"] == "no_passphrase"


def test_add_node_creates_vm_waits_for_firstboot_then_joins_on_controller(client, app, vms, farm, ready, tmp_path):
    from .kvmfake import status_json

    deploy(client, app)
    all_done(vms, client)
    ctl = controller(vms, app)
    app.state.bp.join_poll_interval = 0
    new_ip = new_server()["ip"]
    newvm = vms.setdefault(new_ip, FakeVm())
    newvm.up = True
    newvm.status = status_json("done", "F90")
    r = client.post("/api/add-node", json={"image_path": image(tmp_path), "servers": [new_server()]})
    assert r.status_code == 202, r.text
    job = app.state.bp.jobs.wait(r.json()["job_id"], 30).to_dict()
    assert job["state"] == "succeeded", job
    assert ctl.calls[-1] == [
        "bp-cluster-join", "--add-node", "bp-rtp3",
        "--answer", "/etc/bp-deploy/answer.add-node.yaml", "--placement", "/etc/bp-deploy/placement.add-node.yaml",
    ]  # fmt: skip
    import yaml

    answer = yaml.safe_load(ctl.files["/etc/bp-deploy/answer.add-node.yaml"])
    assert [h["name"] for h in answer["hosts"]][-1] == "bp-rtp3" and len(answer["hosts"]) == 7
    assert PASSPHRASE not in ctl.files["/etc/bp-deploy/answer.add-node.yaml"]
    placement = yaml.safe_load(ctl.files["/etc/bp-deploy/placement.add-node.yaml"])
    assert placement["bp-db1"] == placement["bp-db2"] == "kvm-01"  # V-31 input for the controller's own check
    names = [x["hostname"] for x in client.get("/api/project").json()["servers"]]
    assert names[-1] == "bp-rtp3" and statuses(client)["rtp3"]["stage"] == "done"
    led = ledger(client)
    assert [r["name"] for r in led["resources"] if r["kind"] == "vm"].count("bp-rtp3") == 1
    # the new slot can be cleaned like any other slot
    pv = client.post("/api/deploy/cleanup/preview", json={"mode": "recreate_vm", "slot": "rtp3"})
    assert pv.status_code == 200 and {r["slot"] for r in pv.json()["resources"]} == {"rtp3"}


def test_add_node_failure_exit_code_is_reported(client, app, vms, farm, ready, tmp_path):
    from .kvmfake import status_json

    deploy(client, app)
    all_done(vms, client)
    ctl = controller(vms, app)
    ctl.join_rc = 2
    app.state.bp.join_poll_interval = 0
    nv = vms.setdefault(new_server()["ip"], FakeVm())
    nv.up, nv.status = True, status_json("done", "F90")
    r = client.post("/api/add-node", json={"image_path": image(tmp_path), "servers": [new_server()]})
    job = app.state.bp.jobs.wait(r.json()["job_id"], 30).to_dict()
    assert job["state"] == "failed" and job["error"]["exit_code"] == 2


def test_failed_firstboot_of_new_vm_stops_the_wait(client, app, vms, farm, ready, tmp_path):
    from .kvmfake import status_json

    deploy(client, app)
    all_done(vms, client)
    controller(vms, app)
    app.state.bp.join_poll_interval = 0
    nv = vms.setdefault(new_server()["ip"], FakeVm())
    nv.up = True
    nv.status = status_json("failed", "F45", error={"exit_code": 4, "message": "m", "hint": "h"}, failed_step="F45")
    r = client.post("/api/add-node", json={"image_path": image(tmp_path), "servers": [new_server()]})
    job = app.state.bp.jobs.wait(r.json()["job_id"], 30).to_dict()
    assert job["state"] == "failed" and job["error"]["code"] == "firstboot_failed"


def test_real_validator_accepts_the_grown_answer_file():
    srv = [Server(slot=s, hostname=f"bp-{s}", ip=f"10.0.6.{10 + i}", hypervisor_id="k", vcpu=4, memory_gb=16, data_disk_gb=300) for i, s in enumerate(SLOTS)]
    srv.append(Server(slot="rtp3", hostname="bp-rtp3", ip="10.0.6.30", template="rtp1", hypervisor_id="k"))
    p = Project(
        name="a", site_name="acme", topology="ha6-lab", servers=srv, image=ImageRef(path="/x/bp-5.1.0-ol9.6-b03.ova"),
        common=Common(prefix=24, gateway="10.0.6.1", dns=["10.0.6.2"], ntp=["10.0.6.1"], cluster_cidr="10.0.6.0/24", public_hostname="cc.example.com"),
        hypervisors=[HypervisorEntry(id="k", kind="kvm", address="a", port=22, username="u")],
    )  # fmt: skip
    answer = validation.build_answer(p)
    assert answer["hosts"][-1]["roles"] == ["rtp"] and answer["hosts"][-1]["name"] == "bp-rtp3"
    assert validation.run_validator(answer)["errors"] == 0


def test_screen_files_use_the_contract_paths():
    from pathlib import Path

    web = Path(__file__).resolve().parents[3] / "manager" / "web"
    js = (web / "addnode" / "addnode.js").read_text(encoding="utf-8")
    assert "/api/add-node/check" in js and "/api/add-node\"" in js and "innerHTML" not in js
    index = (web / "index.html").read_text(encoding="utf-8")
    assert "imagebuild/imagebuild.js" in index and "addnode/addnode.js" in index
