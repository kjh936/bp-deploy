# ruff: noqa: E501, F811
"""QA round 1 (manager): D-73 slot cleanup after join, add-node resume, V-27 unification, VMware add-node,
seed ISO ref, instance UUID check, DRS rule for a recreated VM."""

from __future__ import annotations

import base64
import gzip
import json

import pytest
import yaml

from manager.errors import ManagerError
from manager.hypervisor.base import VmSpec

from .kvmfake import FakeVm, status_json
from .test_addnode import controller, image, new_server  # noqa: F401
from .test_cleanup import run_cleanup
from .test_deploy import all_done, app, deploy, ledger, ready, vms  # noqa: F401
from .test_vmware_deploy import app as vmapp  # noqa: F401
from .test_vmware_deploy import deploy as vm_deploy
from .test_vmware_deploy import prepare
from .vmwarefake import Cloud


def add_node(client, app, tmp_path, servers=None):
    r = client.post("/api/add-node", json={"image_path": image(tmp_path), "servers": servers or [new_server()]})
    assert r.status_code == 202, r.text
    return app.state.bp.jobs.wait(r.json()["job_id"], 30).to_dict()


def rtp3_resources(client):
    return [r for r in ledger(client)["resources"] if r.get("slot") == "rtp3"]


def started_cluster(client, app, vms):
    """A deployed cluster whose join has started (the normal situation for an add-node)."""
    deploy(client, app)
    all_done(vms, client)
    from manager.deploy import DeployService

    DeployService(app.state.bp).ledger().set_cluster_join_started()
    app.state.bp.join_poll_interval = 0


# ---- 4, 7: add-node resources, done flag, slot cleanup after join ---------------------------------------------------


def test_failed_add_node_can_be_continued_and_cleaned_but_finished_one_cannot(client, app, vms, farm, ready, tmp_path):
    started_cluster(client, app, vms)
    ctl = controller(vms, app)
    ctl.join_rc = 2
    nv = vms.setdefault(new_server()["ip"], FakeVm())
    nv.up, nv.status = True, status_json("done", "F90")
    assert add_node(client, app, tmp_path)["state"] == "failed"
    res = rtp3_resources(client)
    assert res and {r["added_by"] for r in res} == {"add_node"} and not any(r.get("add_node_done") for r in res)
    assert {r["added_by"] for r in ledger(client)["resources"] if r.get("slot") != "rtp3"} == {"deploy"}
    # the original servers cannot be recreated after the join started, the failed new one can (D-73)
    r = client.post("/api/deploy/cleanup/preview", json={"mode": "recreate_vm", "slot": "rtp1"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "cluster_join_started"
    assert client.post("/api/deploy/cleanup/preview", json={"mode": "all"}).status_code == 409
    # asking again with the same server continues: the VM that exists is not made twice
    ctl.join_rc = 0
    assert add_node(client, app, tmp_path)["state"] == "succeeded"
    assert [r["name"] for r in ledger(client)["resources"] if r["kind"] == "vm"].count("bp-rtp3") == 1
    assert len(client.get("/api/project").json()["servers"]) == 7
    assert all(r.get("add_node_done") for r in rtp3_resources(client))
    r = client.post("/api/deploy/cleanup/preview", json={"mode": "recreate_vm", "slot": "rtp3"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "cluster_join_started"


def test_exit_code_7_counts_as_joined(client, app, vms, farm, ready, tmp_path):
    started_cluster(client, app, vms)
    controller(vms, app).join_rc = 7
    nv = vms.setdefault(new_server()["ip"], FakeVm())
    nv.up, nv.status = True, status_json("done", "F90")
    assert add_node(client, app, tmp_path)["state"] == "succeeded"
    assert all(r.get("add_node_done") for r in rtp3_resources(client))


def test_add_node_vm_creation_failure_is_recreated_then_continued(client, app, vms, farm, ready, tmp_path):
    started_cluster(client, app, vms)
    controller(vms, app)
    nv = vms.setdefault(new_server()["ip"], FakeVm())
    nv.up, nv.status = True, status_json("done", "F90")
    fake = farm.by_id["kvm-01"]
    fake.fail_create_for.add("bp-rtp3")
    job = add_node(client, app, tmp_path)
    assert job["state"] == "failed"
    assert {r["added_by"] for r in rtp3_resources(client)} == {"add_node"}
    again = client.post("/api/add-node", json={"image_path": image(tmp_path), "servers": [new_server()]})
    assert again.status_code == 409 and again.json()["error"]["code"] == "partial_resources"
    _shown, cleaned = run_cleanup(client, app, "recreate_vm", "rtp3")
    assert cleaned["state"] == "succeeded"
    fake.fail_create_for.clear()
    assert add_node(client, app, tmp_path)["state"] == "succeeded"
    assert all(r.get("add_node_done") for r in rtp3_resources(client) if r["state"] != "deleted")


def test_resume_needs_the_same_hostname_and_ip(client, app, vms, farm, ready, tmp_path):
    started_cluster(client, app, vms)
    ctl = controller(vms, app)
    ctl.join_rc = 2
    nv = vms.setdefault(new_server()["ip"], FakeVm())
    nv.up, nv.status = True, status_json("done", "F90")
    add_node(client, app, tmp_path)
    r = client.post("/api/add-node/check", json={"image_path": image(tmp_path), "servers": [new_server(ip="10.0.6.99")]})
    assert r.status_code == 422 and r.json()["error"]["code"] == "bad_new_server"
    # a finished server is not resumable: the same slot is simply taken
    ctl.join_rc = 0
    assert add_node(client, app, tmp_path)["state"] == "succeeded"
    r = client.post("/api/add-node/check", json={"image_path": image(tmp_path), "servers": [new_server()]})
    assert r.status_code == 422 and r.json()["error"]["code"] == "bad_new_server"


def test_vm_retry_of_a_failed_add_node_vm_is_allowed_after_join_but_not_for_old_vms(client, app, vms, farm, ready, tmp_path):
    started_cluster(client, app, vms)
    controller(vms, app)
    nv = vms.setdefault(new_server()["ip"], FakeVm())
    nv.up = True
    nv.status = status_json("failed", "F45", error={"exit_code": 4, "message": "m", "hint": "h"}, failed_step="F45")
    assert add_node(client, app, tmp_path)["state"] == "failed"
    r = client.post("/api/deploy/vms/db1/retry")
    assert r.status_code == 409 and r.json()["error"]["code"] == "cluster_join_started"
    r = client.post("/api/deploy/vms/rtp3/retry")
    assert r.status_code == 202, r.text
    assert app.state.bp.jobs.wait(r.json()["job_id"], 30).to_dict()["state"] == "succeeded"
    assert nv.calls[-1][:2] == ["bp-firstboot", "--rerun"] and nv.calls[-1][2].startswith("F45")


# ---- 5: V-27 ---------------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("template", ["app1", "db1", "db2", "app2"])
def test_any_cluster_role_slot_cannot_be_a_template(client, app, vms, ready, tmp_path, template):
    deploy(client, app)
    controller(vms, app)
    r = client.post("/api/add-node/check", json={"image_path": image(tmp_path), "servers": [new_server("x9", template=template)]})
    res = r.json()
    assert {f["id"] for f in res["findings"]} >= {"V-27"} and res["ok"] is False


def test_manager_has_no_own_paired_key_list():
    from manager import addnode

    assert not hasattr(addnode, "PAIRED_KEYS") and not hasattr(addnode, "_paired_slots")
    assert addnode._cluster_names({"web": ["a", "b"], "mongo": {"members": ["c"], "replset": "rs0"}, "controller": "d"}) >= {"a", "b", "c", "d"}


# ---- 3: VMware add-node ----------------------------------------------------------------------------------------------------


def vm_spec(**kw):
    s = {"slot": "rtp3", "hostname": "bp-rtp3", "ip": "10.0.6.40", "template": "rtp1"}
    s.update(kw)
    return s


def test_vmware_add_node_uses_the_template_option_and_answer_b64(client, app, farm, project, fake_validator, tmp_path):
    ctx = prepare(client, project, tmp_path)
    assert vm_deploy(client, app)["state"] == "succeeded"
    fake = farm.by_id[ctx["hv"]]
    from manager.addnode import AddNodeService
    from manager.project import Server

    svc = AddNodeService(app.state.bp)
    project_obj = app.state.bp.require_project()
    (srv,) = svc.new_servers(
        project_obj, [Server(slot="rtp3", hostname="bp-rtp3", ip="10.0.6.40", hypervisor_id=ctx["hv"], template="rtp1",
                             placement={"datastore": "ds1", "network": "pg-mgmt", "cluster": "c1"})]  # type: ignore[arg-type]
    )  # fmt: skip
    project_obj.servers = [*project_obj.servers, srv]
    from manager import validation

    spec = svc.deploy.build_spec(srv, validation.build_answer(project_obj), "/x.ova")
    assert spec.template == "rtp1"
    assert spec.properties["bp.node_name"] == "bp-rtp3"
    assert not any(k.startswith("bp.slot.") for k in spec.properties) and not any("rtp3" in k for k in spec.properties)
    answer = yaml.safe_load(gzip.decompress(base64.b64decode(spec.properties["bp.answer_b64"])))
    assert "bp-rtp3" in [h["name"] for h in answer["hosts"]]
    assert fake.vms  # the first deploy used the fake hypervisor, the new server only needs its spec here


def test_vmware_guestinfo_marker_uses_the_template(client, project, fake_validator, tmp_path):
    from manager import ovfprops
    from manager.project import Project, Server

    prepare(client, project, tmp_path, kind="esxi", options={"vmware_input": "guestinfo"})
    p = Project.model_validate(client.get("/api/project").json())
    srv = Server(slot="rtp3", hostname="bp-rtp3", ip="10.0.6.40", template="rtp1")
    props = ovfprops.vmware_properties(p, {"schema_version": 1, "site": {"name": "a"}, "hosts": []}, srv, "guestinfo", None)
    assert props.get("bp.option.ha6-lab.rtp1") == "1" and "bp.option.ha6-lab.rtp3" not in props


def test_vmware_hypervisor_picks_option_from_template(tmp_path):
    from .test_vmware_hypervisor import make_hv, spec

    cloud = Cloud()
    hv, _, _ = make_hv(cloud)
    s = spec(tmp_path, slot="rtp3", hostname="bp-rtp3")
    s.template = "rtp1"
    hv.create_vm(s, lambda r: None)
    cisp = next(v for k, v in cloud.calls if k == "import_spec")
    assert cisp.deploymentOption == "ha6-lab-rtp1"
    s2 = spec(tmp_path, slot="rtp3", hostname="bp-rtp3b")  # no template: the (missing) slot option is asked for
    with pytest.raises(ManagerError) as e:
        hv.create_vm(s2, lambda r: None)
    assert e.value.code == "no_deployment_option"


# ---- 8, 9: VMware seed ISO ref and instance UUID -------------------------------------------------------------------------------


def test_vmware_ledger_gets_instance_uuid_and_seed_ref_only_after_upload(client, app, farm, project, fake_validator, tmp_path):
    ctx = prepare(client, project, tmp_path, kind="esxi")
    assert vm_deploy(client, app)["state"] == "succeeded"
    led = json.loads((ctx["folder"] / "deploy-ledger.json").read_text(encoding="utf-8"))
    vms_ = [r for r in led["resources"] if r["kind"] == "vm"]
    isos = [r for r in led["resources"] if r["kind"] == "seed_iso"]
    assert len(vms_) == 6 and len(isos) == 6
    assert all(r["ref"] for r in isos) and all(r["instance_uuid"] == f"uuid-{r['ref']}" for r in vms_)


def test_planned_seed_iso_has_no_ref_until_it_exists(tmp_path):
    from .test_vmware_hypervisor import make_hv, spec

    cloud = Cloud("esxi")
    hv, _, _ = make_hv(cloud)
    plan = hv.planned_resources(spec(tmp_path, mode="seed_iso", cluster=None))
    assert plan[0].kind == "seed_iso" and plan[0].ref == ""


def test_vmware_created_vm_reports_its_instance_uuid(tmp_path):
    from .test_vmware_hypervisor import make_hv, spec

    cloud = Cloud()
    hv, _, _ = make_hv(cloud)
    created = []
    ref = hv.create_vm(spec(tmp_path), created.append)
    assert created[0].kind == "vm" and created[0].instance_uuid == f"uuid-{ref}"


def test_vmware_delete_checks_uuid_and_name_before_destroy(tmp_path):
    from .test_vmware_hypervisor import make_hv, spec

    cloud = Cloud()
    hv, _, _ = make_hv(cloud)
    ref = hv.create_vm(spec(tmp_path), lambda r: None)
    with pytest.raises(ManagerError) as e:
        hv.delete_resource("vm", ref, "uuid-of-somebody-else", "bp-db1")
    assert e.value.code == "vm_identity_mismatch" and cloud.destroyed == []
    with pytest.raises(ManagerError):
        hv.delete_resource("vm", ref, f"uuid-{ref}", "another-name")
    assert cloud.destroyed == []
    hv.delete_resource("vm", ref, f"uuid-{ref}", "bp-db1")
    assert cloud.destroyed == [ref]


def test_cleanup_passes_uuid_and_name_and_marks_mismatch_delete_failed(client, app, farm, ready):
    client.post("/api/hypervisors/kvm-01/test")
    fake = farm.by_id["kvm-01"]
    deploy(client, app)
    led = ledger(client)
    vm_entry = next(r for r in led["resources"] if r["kind"] == "vm" and r["slot"] == "db1")
    from manager.ledger import Ledger

    Ledger(app.state.bp.project_path.parent).update(vm_entry["id"], instance_uuid="uuid-x")
    real = fake.delete_resource
    seen = []

    def check(kind, ref, instance_uuid="", name=""):
        if kind == "vm" and name == "bp-db1":
            seen.append((ref, instance_uuid, name))
            raise ManagerError(409, "vm_identity_mismatch", "다른 VM입니다.", "")
        real(kind, ref, instance_uuid, name)

    fake.delete_resource = check  # type: ignore[method-assign]
    _shown, job = run_cleanup(client, app, "recreate_vm", "db1")
    assert job["state"] == "failed"
    after = {r["id"]: r for r in ledger(client)["resources"]}
    assert after[vm_entry["id"]]["state"] == "delete_failed"
    assert vm_entry["ref"] not in {ref for _k, ref in fake.deleted}
    assert seen == [(vm_entry["ref"], "uuid-x", "bp-db1")]


def test_spec_repr_hides_seed_iso():
    s = VmSpec(slot="a", hostname="h", vcpu=1, memory_gb=1, data_disk_gb=0, full_copy=False, seed_iso=b"SECRET-ISO")
    assert "SECRET-ISO" not in repr(s)


# ---- 15: DRS rule after recreate ------------------------------------------------------------------------------------------------


def test_recreated_vm_rejoins_its_drs_rule(client, app, farm, project, fake_validator, tmp_path):
    ctx = prepare(client, project, tmp_path, options={"drs_anti_affinity": True})
    client.post(f"/api/hypervisors/{ctx['hv']}/test")
    assert vm_deploy(client, app)["state"] == "succeeded"
    fake = farm.by_id[ctx["hv"]]
    before = {n: list(r) for _c, n, r in fake.rules}
    name = next(n for n in before if n.endswith("config-db"))
    led = json.loads((ctx["folder"] / "deploy-ledger.json").read_text(encoding="utf-8"))
    db2 = next(r["ref"] for r in led["resources"] if r["kind"] == "vm" and r["slot"] == "db2")
    _shown, job = run_cleanup(client, app, "recreate_vm", "db2")
    assert job["state"] == "succeeded"
    fake.rules.clear()
    assert vm_deploy(client, app)["state"] == "succeeded"  # only db2 is missing: made again
    after = {n: r for _c, n, r in fake.rules}
    assert name in after and db2 not in after[name] and len(after[name]) == 2
    rules = [r for r in ledger_of(ctx)["resources"] if r["kind"] == "drs_rule" and r["name"] == name]
    assert len(rules) == 1  # the entry is reused, not doubled


def ledger_of(ctx):
    return json.loads((ctx["folder"] / "deploy-ledger.json").read_text(encoding="utf-8"))
