# ruff: noqa: E501, F811
"""배포 실패 시 정리 (T-23): ledger에 적힌 자원만, 목록 확인 뒤에만, 같은 이름의 남의 VM은 그대로."""

from __future__ import annotations

from .kvmfake import FakeVm
from .test_deploy import SLOTS, all_done, app, deploy, ip_of, ledger, ready, status_json, statuses, vms  # noqa: F401


def fail_db2(farm, client):
    client.post("/api/hypervisors/kvm-01/test")
    fake = farm.by_id["kvm-01"]
    fake.vms["someone-elses-ref"] = None  # a VM that exists before our deploy and has the same name as db2
    fake.existing_vm_names.add("bp-db2")
    return fake


def run_cleanup(client, app, mode, slot=None):
    pv = client.post("/api/deploy/cleanup/preview", json={"mode": mode, "slot": slot})
    assert pv.status_code == 200, pv.text
    r = client.post("/api/deploy/cleanup", json={"confirm_id": pv.json()["confirm_id"]})
    assert r.status_code == 202, r.text
    return pv.json(), app.state.bp.jobs.wait(r.json()["job_id"]).to_dict()


def test_t23_full_cleanup_deletes_only_ledger_resources(client, app, farm, ready):
    fake = fail_db2(farm, client)
    job = deploy(client, app)
    assert job["state"] == "failed"  # the 4th VM (db2) cannot be made
    before = ledger(client)
    refs = {r["ref"] for r in before["resources"] if r["ref"]}
    shown, job = run_cleanup(client, app, "all")
    assert job["state"] == "succeeded" and job["result"]["failed"] == 0
    assert {r["id"] for r in shown["resources"]} == {r["id"] for r in before["resources"] if r["state"] != "deleted"}
    deleted_refs = {ref for _k, ref in fake.deleted}
    assert deleted_refs <= refs and "someone-elses-ref" not in deleted_refs
    assert "someone-elses-ref" in fake.vms  # the VM with the same name survived
    after = ledger(client)
    assert {r["state"] for r in after["resources"]} == {"deleted"}
    # order: VMs go before their disks, the uploaded image last
    kinds = [k for k, _ in fake.deleted]
    assert kinds.index("vm") < kinds.index("disk") and kinds[-1] == "image"
    # a fresh deploy is possible again
    fake.existing_vm_names.clear()
    assert deploy(client, app)["state"] == "succeeded"


def test_nothing_is_deleted_without_a_shown_and_confirmed_list(client, app, farm, ready):
    fake = fail_db2(farm, client)
    deploy(client, app)
    r = client.post("/api/deploy/cleanup", json={"confirm_id": "c-made-up"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "confirm_required"
    assert fake.deleted == []
    pv = client.post("/api/deploy/cleanup/preview", json={"mode": "all"}).json()
    assert fake.deleted == []  # previews never delete
    first = client.post("/api/deploy/cleanup", json={"confirm_id": pv["confirm_id"]})
    app.state.bp.jobs.wait(first.json()["job_id"])
    again = client.post("/api/deploy/cleanup", json={"confirm_id": pv["confirm_id"]})
    assert again.status_code == 409  # one confirmation, one cleanup


def test_recreate_vm_removes_one_slot_and_deploy_makes_only_it(client, app, farm, ready):
    fake = fail_db2(farm, client)
    assert deploy(client, app)["state"] == "failed"
    n_vms = lambda: [r for r in ledger(client)["resources"] if r["kind"] == "vm" and r["state"] != "deleted"]  # noqa: E731
    assert len(n_vms()) == 4  # app1, app2, db1 and the half-made db2
    shown, job = run_cleanup(client, app, "recreate_vm", "db2")
    assert job["state"] == "succeeded" and {r["slot"] for r in shown["resources"]} == {"db2"}
    assert len(n_vms()) == 3  # the others stay
    fake.existing_vm_names.clear()
    powered_before = set(fake.powered)
    assert deploy(client, app)["state"] == "succeeded"  # resumes: only the slots without resources
    assert len(n_vms()) == 6 and len(fake.powered - powered_before) == 3  # db2, rtp1, rtp2 (the 4th failed, the rest never ran)
    assert statuses(client)["db2"]["stage"] == "power_on"


def test_full_cleanup_is_blocked_after_cluster_join_started(client, app, farm, vms, ready):
    deploy(client, app)
    all_done(vms, client)
    pv = client.post("/api/deploy/cleanup/preview", json={"mode": "all"}).json()  # allowed before the join
    app.state.bp.jobs.wait(client.post("/api/cluster-join", json={}).json()["job_id"])
    r = client.post("/api/deploy/cleanup", json={"confirm_id": pv["confirm_id"]})
    assert r.status_code == 409 and r.json()["error"]["code"] == "cluster_join_started"
    assert farm.by_id["kvm-01"].deleted == []
    # D-73: a slot of the original deploy cannot be recreated either
    r = client.post("/api/deploy/cleanup/preview", json={"mode": "recreate_vm", "slot": "rtp2"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "cluster_join_started"


def test_entries_without_ref_are_closed_but_never_deleted_by_name(client, app, farm, ready):
    import json

    fail_db2(farm, client)
    deploy(client, app)
    path = ready["folder"] / "deploy-ledger.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    ghost = next(r for r in data["resources"] if r["kind"] == "vm" and r["slot"] == "db2")
    assert ghost["ref"] == "" and ghost["state"] == "creating"
    _shown, job = run_cleanup(client, app, "all")
    assert job["state"] == "succeeded"
    log = client.get(f"/api/jobs/{job['id']}/log").json()["lines"]
    assert any("bp-db2" in x and "건드리지 않고" in x for x in log)
    assert ("vm", "bp-db2") not in farm.by_id["kvm-01"].deleted


def test_delete_failure_keeps_the_entry_and_reports(client, app, farm, ready):
    from manager.errors import ManagerError

    fake = fail_db2(farm, client)
    deploy(client, app)
    real = fake.delete_resource

    def flaky(kind, ref, *rest):
        if kind == "seed_iso" and ref.endswith("seed-bp-app1.iso"):
            raise ManagerError(502, "kvm_command_failed", "파일 삭제에 실패했습니다.", "")
        real(kind, ref, *rest)

    fake.delete_resource = flaky  # type: ignore[method-assign]
    _shown, job = run_cleanup(client, app, "all")
    assert job["state"] == "failed" and job["error"]["code"] == "cleanup_incomplete"
    states = [r["state"] for r in ledger(client)["resources"] if r["name"] == "seed-bp-app1.iso"]
    assert states == ["delete_failed"]
    again = client.post("/api/deploy/cleanup/preview", json={"mode": "all"}).json()
    assert [r["name"] for r in again["resources"]] == ["seed-bp-app1.iso"]  # only what is left


def test_cleanup_refused_while_a_deploy_job_runs(client, app, farm, ready):
    import threading

    deploy(client, app)
    pv = client.post("/api/deploy/cleanup/preview", json={"mode": "all"}).json()
    gate = threading.Event()
    app.state.bp.jobs.submit("deploy", lambda ctx: gate.wait(5), exclusive=False)
    r = client.post("/api/deploy/cleanup", json={"confirm_id": pv["confirm_id"]})
    gate.set()
    assert r.status_code == 409 and r.json()["error"]["code"] == "job_running"


# ---- 이어서 하기 (retry) --------------------------------------------------------------------------------------------------------


def test_retry_resumes_a_vm_that_was_never_started(client, app, farm, ready):
    fake = fail_db2(farm, client)
    fake.fail_create_for.add("bp-rtp1")
    deploy(client, app)
    # db2 failed with traces: continue is refused, "다시 만들기" is the way
    r = client.post("/api/deploy/vms/db2/retry")
    assert r.status_code == 409 and r.json()["error"]["code"] == "partial_resources"
    # rtp1 never ran (job stopped at db2): no traces, so retry creates it
    fake.existing_vm_names.clear()
    fake.fail_create_for.clear()
    r = client.post("/api/deploy/vms/rtp1/retry")
    assert r.status_code == 202
    assert app.state.bp.jobs.wait(r.json()["job_id"]).state == "succeeded"
    assert statuses(client)["rtp1"]["stage"] == "power_on"


def test_retry_reruns_failed_firstboot_step_onwards(client, app, vms, ready):
    deploy(client, app)
    vm = vms.setdefault(ip_of("db1"), FakeVm())
    vm.up = True
    vm.status = status_json("failed", "F45", error={"exit_code": 4, "message": "m", "hint": "h"}, failed_step="F80")
    r = client.post("/api/deploy/vms/db1/retry")
    assert r.status_code == 202
    job = app.state.bp.jobs.wait(r.json()["job_id"])
    assert job.state == "succeeded"
    assert vm.calls[-1] == ["bp-firstboot", "--rerun", "F80,F90"]  # F80 is the irreversible dbCreate step: never --force
    vm.join_rc = 8
    r = client.post("/api/deploy/vms/db1/retry")
    job = app.state.bp.jobs.wait(r.json()["job_id"])
    assert job.state == "failed" and job.error["exit_code"] == 8 and "--force" in job.error["hint"]


def test_retry_input_errors(client, app, vms, ready):
    assert client.post("/api/deploy/vms/db1/retry").status_code == 404  # no deploy yet
    deploy(client, app)
    assert client.post("/api/deploy/vms/nope/retry").status_code == 404
    vms.setdefault(ip_of("db1"), FakeVm()).up = True
    vms[ip_of("db1")].status = status_json("running", "F45")
    r = client.post("/api/deploy/vms/db1/retry")
    assert r.status_code == 409 and r.json()["error"]["code"] == "nothing_to_retry"
    all_done(vms, client)
    app.state.bp.jobs.wait(client.post("/api/cluster-join", json={}).json()["job_id"])
    assert client.post("/api/deploy/vms/db1/retry").json()["error"]["code"] == "cluster_join_started"
    assert SLOTS  # imported for ip_of


def test_deploy_screen_asks_before_deleting():
    from pathlib import Path

    js = (Path(__file__).resolve().parents[3] / "manager" / "web" / "app.js").read_text(encoding="utf-8")
    for needle in ("/api/deploy/cleanup/preview", "/api/deploy/cleanup\"", "삭제 확인", "/retry", "이번 배포 전체 정리"):
        assert needle in js
    # the delete call sits inside the confirm button handler, after the list is shown
    assert js.index("삭제할 목록") < js.index('"/api/deploy/cleanup", { confirm_id')


# ---- seed ISO 분리·삭제 (OI-47, D-43) ---------------------------------------------------------------------------------------


def joined(client, app, vms):
    all_done(vms, client)
    app.state.bp.jobs.wait(client.post("/api/cluster-join", json={}).json()["job_id"])


def test_seed_iso_cleanup_ejects_and_deletes_only_the_isos(client, app, farm, vms, ready):
    fake = farm.by_id.get("kvm-01")
    deploy(client, app)
    fake = farm.by_id["kvm-01"]
    r = client.post("/api/deploy/cleanup/preview", json={"mode": "seed_iso"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "join_not_done"  # first-boot may still need it
    joined(client, app, vms)
    shown, job = run_cleanup(client, app, "seed_iso")
    assert {r["kind"] for r in shown["resources"]} == {"seed_iso"} and len(shown["resources"]) == 6
    assert job["state"] == "succeeded"
    assert {k for k, _ in fake.deleted} == {"seed_iso"} and len(fake.detached) == 6
    assert all(iso.endswith(".iso") for _vm, iso in fake.detached)
    states = {(r["kind"], r["state"]) for r in ledger(client)["resources"]}
    assert ("vm", "created") in states and ("seed_iso", "deleted") in states and ("disk", "created") in states
    assert client.post("/api/deploy/cleanup/preview", json={"mode": "seed_iso"}).status_code == 404  # nothing left
    # the full cleanup stays blocked after the join
    assert client.post("/api/deploy/cleanup/preview", json={"mode": "all"}).status_code == 409


def test_kvm_detach_ejects_the_cdrom_that_holds_the_iso():
    from manager.hypervisor.base import HypervisorConfig
    from manager.hypervisor.kvm import KvmHypervisor

    from .kvmfake import POOL, FakeKvmConn, FakeKvmHost
    from .test_kvm import PASSWORD, spec

    host = FakeKvmHost()
    hv = KvmHypervisor(HypervisorConfig("kvm-01", "kvm", "10.0.0.5", 22, "deploy", "SHA256:hostkeyfp"), PASSWORD, ssh_factory=lambda c, p, e: FakeKvmConn(host), probe=lambda a, p: host.fingerprint)
    ref = hv.create_vm(spec(), lambda r: None)
    hv.detach_seed_iso(ref, f"{POOL}/seed-bp-db1.iso")
    assert any("--eject" in c and "--config" in c and "sda" in c for c in host.ejected)
    hv.detach_seed_iso("no-such-vm", f"{POOL}/seed-bp-db1.iso")  # gone VM: nothing to do
