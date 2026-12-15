# ruff: noqa: E501  (Korean strings and long literals)
"""Deploy, status, cluster-join, H&C confirm and cleanup preview through the HTTP API with fake hypervisors."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from manager import seediso
from manager.app import create_app
from manager.errors import ManagerError

from .conftest import PASSPHRASE, PASSWORD, PORT, TOKEN
from .kvmfake import FakeVm, FakeVmConn, status_json

SLOTS = ("app1", "app2", "db1", "db2", "rtp1", "rtp2")


@pytest.fixture
def vms() -> dict[str, FakeVm]:
    return {}


@pytest.fixture
def app(farm, vms, tmp_path):
    def connect(ip: str, key: str):
        assert key.startswith("-----BEGIN OPENSSH PRIVATE KEY-----")  # the derived deploy_ssh key
        vm = vms.setdefault(ip, FakeVm())
        if not vm.up:
            raise ManagerError(502, "hypervisor_unreachable", "연결하지 못했습니다.", "")
        return FakeVmConn(vm)

    app = create_app(TOKEN, PORT, tmp_path / "logs", factory=farm, vm_connect=connect)
    app.state.bp.status_ttl = 0
    return app


def ip_of(slot: str) -> str:
    return f"10.0.6.{10 + SLOTS.index(slot)}"


@pytest.fixture
def ready(client, project, fake_validator, tmp_path, farm) -> dict:
    """ha6-lab on one trusted fake KVM host, passphrase set, image file present."""
    image = tmp_path / "bp-5.1.0-ol9.6-b03.qcow2"
    image.write_bytes(b"golden image" * 100)
    client.post("/api/hypervisors", json={"kind": "kvm", "address": "10.0.0.5", "username": "deploy", "password": PASSWORD})
    fp = client.post("/api/hypervisors/kvm-01/test").json()["fingerprint"]
    client.post("/api/hypervisors/kvm-01/trust", json={"fingerprint": fp})
    client.put("/api/project/topology", json={"topology": "ha6-lab"})
    servers = client.get("/api/project").json()["servers"]
    for s in servers:
        s.update(hypervisor_id="kvm-01", hostname=f"bp-{s['slot']}", ip=ip_of(s["slot"]))
        s["placement"] = {"pool": "default", "network": "br0"}
    client.put("/api/project/servers", json=servers)
    client.put("/api/project", json={"image": {"path": str(image)}})
    client.put("/api/project/common", json={
        "prefix": 24, "gateway": "10.0.6.1", "dns": ["10.0.6.2"], "ntp": ["10.0.6.1"],
        "cluster_cidr": "10.0.6.0/24", "public_hostname": "cc.example.com",
    })  # fmt: skip
    client.put("/api/session/passphrase", json={"passphrase": PASSPHRASE, "confirm": PASSPHRASE})
    return {"sha": hashlib.sha256(image.read_bytes()).hexdigest(), "image": image, "folder": Path(project["path"]).parent}


def deploy(client, app) -> dict:
    r = client.post("/api/deploy")
    assert r.status_code == 202, r.text
    return app.state.bp.jobs.wait(r.json()["job_id"]).to_dict()


def ledger(client) -> dict:
    return client.get("/api/deploy/ledger").json()


def statuses(client) -> dict[str, dict]:
    return {v["slot"]: v for v in client.get("/api/deploy/status").json()["vms"]}


def all_done(vms, client):
    for slot in SLOTS:
        vms.setdefault(ip_of(slot), FakeVm()).up = True
        vms[ip_of(slot)].status = status_json("done", "F90")
    assert {v["stage"] for v in statuses(client).values()} == {"done"}


# ---- deploy ----------------------------------------------------------------------------------------------------


def test_deploy_uploads_image_once_creates_vms_and_fills_ledger(client, app, farm, ready):
    job = deploy(client, app)
    assert job["state"] == "succeeded" and job["progress"] == 100
    led = ledger(client)
    kinds = [r["kind"] for r in led["resources"]]
    assert kinds.count("image") == 1 and kinds.count("vm") == 6 and kinds.count("disk") == 12 and kinds.count("seed_iso") == 6
    assert {r["state"] for r in led["resources"]} == {"created"} and led["cluster_join_started"] is False
    assert all(r["ref"] for r in led["resources"])  # every created resource has its hypervisor ref
    fake = farm.by_id["kvm-01"]
    assert fake.images == {"default": ready["sha"]} and len(fake.powered) == 6
    assert {s["stage"] for s in statuses(client).values()} == {"power_on"}  # powered, SSH not up yet


def test_ledger_entries_exist_as_creating_before_the_vm_is_made(client, app, farm, ready):
    seen = {}

    def hook(spec):
        led = json.loads((ready["folder"] / "deploy-ledger.json").read_text(encoding="utf-8"))
        seen[spec.slot] = [(r["kind"], r["state"]) for r in led["resources"] if r.get("slot") == spec.slot]

    farm.overrides["kvm-01"] = {}
    client.post("/api/hypervisors/kvm-01/test")  # make the farm create the fake
    farm.by_id["kvm-01"].on_create = hook
    deploy(client, app)
    assert seen["db1"] == [("disk", "creating"), ("disk", "creating"), ("seed_iso", "creating"), ("vm", "creating")]


def test_image_already_on_host_is_skipped_and_not_recorded(client, app, farm, ready):
    client.post("/api/hypervisors/kvm-01/test")
    farm.by_id["kvm-01"].images["default"] = ready["sha"]
    deploy(client, app)
    assert "image" not in [r["kind"] for r in ledger(client)["resources"]]
    log = client.get(f"/api/jobs/{client.get('/api/jobs').json()[0]['id']}/log").json()["lines"]
    assert any("건너뜁니다" in line for line in log)


def test_seed_iso_carries_answer_and_nothing_secret_leaks(client, app, farm, ready):
    deploy(client, app)
    fake = farm.by_id["kvm-01"]
    spec = next(s for s in fake.vms.values() if s.hostname == "bp-db1")
    files = seediso.read_seed_iso(spec.seed_iso)
    assert files["__label__"] == b"cidata" and b"local-hostname: bp-db1" in files["meta-data"]
    assert b"bp-db2" in files["answer.yaml"] and files[seediso.PASSPHRASE_FILE].decode() == PASSPHRASE
    for path in ready["folder"].rglob("*"):
        if path.is_file():
            text = path.read_text(encoding="utf-8", errors="replace")
            assert PASSPHRASE not in text and PASSWORD not in text, path


def test_second_deploy_is_refused_while_ledger_has_live_resources(client, app, ready):
    deploy(client, app)
    r = client.post("/api/deploy")
    assert r.status_code == 409 and r.json()["error"]["code"] == "ledger_not_empty"
    assert len(ledger(client)["resources"]) == 25  # untouched


def test_create_failure_marks_only_that_vm_failed_and_keeps_traces(client, app, farm, ready):
    client.post("/api/hypervisors/kvm-01/test")
    farm.by_id["kvm-01"].fail_create_for = {"bp-db2"}
    job = deploy(client, app)
    assert job["state"] == "failed" and job["error"]["code"] == "kvm_command_failed"
    st = statuses(client)
    assert st["db2"]["stage"] == "failed" and st["db2"]["error"]["hint"]
    assert st["db1"]["stage"] == "power_on" and st["rtp1"]["stage"] == "pending"
    db2 = [(r["kind"], r["state"]) for r in ledger(client)["resources"] if r.get("slot") == "db2"]
    assert ("vm", "creating") in db2 and ("disk", "created") in db2  # traces for cleanup


def test_upload_failure_fails_the_job_and_leaves_the_image_entry_as_creating(client, app, farm, ready):
    client.post("/api/hypervisors/kvm-01/test")

    def boom(*a, **k):
        raise ManagerError(502, "hypervisor_unreachable", "연결이 끊겼습니다.", "네트워크를 확인하세요.")

    farm.by_id["kvm-01"].upload_image = boom
    job = deploy(client, app)
    assert job["state"] == "failed" and job["error"]["code"] == "hypervisor_unreachable"
    assert [(r["kind"], r["state"]) for r in ledger(client)["resources"]] == [("image", "creating")]


def test_kvm_and_vmware_cannot_be_mixed_in_one_deploy(client, ready, project):
    client.post("/api/hypervisors", json={"kind": "vcenter", "address": "vc", "username": "u", "password": "p"})
    fp = client.post("/api/hypervisors/vcenter-01/test").json()["fingerprint"]
    client.post("/api/hypervisors/vcenter-01/trust", json={"fingerprint": fp})
    servers = client.get("/api/project").json()["servers"]
    servers[0]["hypervisor_id"] = "vcenter-01"
    client.put("/api/project/servers", json=servers)
    r = client.post("/api/deploy")
    assert r.status_code == 422 and r.json()["error"]["code"] == "mixed_hypervisors"


@pytest.mark.parametrize(("change", "code"), [({"image": {"path": "/nope.qcow2"}}, "no_image"), ({"image": {"path": __file__}}, "bad_image")])
def test_image_must_exist_and_be_qcow2(client, ready, change, code):
    client.put("/api/project", json=change)
    r = client.post("/api/deploy")
    assert r.status_code == 422 and r.json()["error"]["code"] == code


# ---- status from the VMs --------------------------------------------------------------------------------------------------


def test_status_follows_bp_status_over_ssh(client, app, vms, ready):
    deploy(client, app)
    vm = vms.setdefault(ip_of("db1"), FakeVm())
    vm.up = True
    assert statuses(client)["db1"]["stage"] == "power_on"  # SSH up, bp-status prints nothing yet
    vm.status = status_json("running", "F45")
    s = statuses(client)["db1"]
    assert s["stage"] == "firstboot" and s["firstboot"]["current_step"] == "F45" and s["error"] is None
    assert vm.calls[-1] == ["bp-status", "--json"]
    vm.status = status_json("done", "F90")
    assert statuses(client)["db1"]["stage"] == "done"


def test_failed_first_boot_shows_step_error_and_next_action(client, app, vms, ready):
    deploy(client, app)
    vm = vms.setdefault(ip_of("db1"), FakeVm())
    vm.up = True
    vm.status = status_json(
        "failed", "F45", error={"exit_code": 4, "message": "3306 포트가 열리지 않았습니다.", "hint": "journalctl -u mariadb"}, failed_step="F45"
    )
    s = statuses(client)["db1"]
    assert s["stage"] == "failed" and s["error"]["step"] == "F45" and s["error"]["exit_code"] == 4
    assert s["error"]["hint"] == "journalctl -u mariadb"


def test_garbage_from_ssh_is_ignored(client, app, vms, ready):
    deploy(client, app)
    vm = vms.setdefault(ip_of("db1"), FakeVm())
    vm.up, vm.status = True, {"hello": 1}
    assert statuses(client)["db1"]["stage"] == "power_on"


def test_status_without_passphrase_still_shows_hypervisor_stage(client, app, vms, ready):
    deploy(client, app)
    client.delete("/api/session/passphrase")
    vms.setdefault(ip_of("db1"), FakeVm()).up = True
    assert statuses(client)["db1"]["stage"] == "power_on"


# ---- cluster-join and H&C ------------------------------------------------------------------------------------------------------


def wait_job(app, r):
    assert r.status_code == 202, r.text
    return app.state.bp.jobs.wait(r.json()["job_id"]).to_dict()


def test_cluster_join_refused_until_every_vm_is_done(client, app, vms, ready):
    assert client.post("/api/cluster-join", json={}).status_code == 409  # no deploy yet
    deploy(client, app)
    vms.setdefault(ip_of("db1"), FakeVm()).up = True
    r = client.post("/api/cluster-join", json={})
    assert r.status_code == 409 and r.json()["error"]["code"] == "vms_not_done"
    assert ledger(client)["cluster_join_started"] is False


def test_cluster_join_runs_on_controller_and_blocks_full_cleanup(client, app, vms, ready):
    deploy(client, app)
    all_done(vms, client)
    vms[ip_of("db1")].join_lines = ["J00 preflight", f"leak {PASSPHRASE}"]
    job = wait_job(app, client.post("/api/cluster-join", json={"from_step": "J20"}))
    assert job["state"] == "succeeded"
    assert vms[ip_of("db1")].calls[-1] == ["bp-cluster-join", "--from", "J20"]  # db1 is the controller of ha6-lab
    assert not any(c[0] == "bp-cluster-join" for ip, v in vms.items() if ip != ip_of("db1") for c in v.calls)
    assert ledger(client)["cluster_join_started"] is True
    log = client.get(f"/api/jobs/{job['id']}/log").json()
    assert log["eof"] is True and "J00 preflight" in log["lines"] and not any(PASSPHRASE in x for x in log["lines"])
    assert any("***" in x for x in log["lines"])
    r = client.post("/api/deploy/cleanup/preview", json={"mode": "all"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "cluster_join_started"


def test_bad_from_step_and_missing_passphrase(client, app, vms, ready):
    deploy(client, app)
    all_done(vms, client)
    assert client.post("/api/cluster-join", json={"from_step": "J20; rm"}).status_code == 400
    client.delete("/api/session/passphrase")
    assert client.post("/api/cluster-join", json={}).status_code == 409


def test_exit_code_7_waits_for_operator_then_hc_confirm_finishes_it(client, app, vms, ready):
    deploy(client, app)
    all_done(vms, client)
    assert client.post("/api/hc-confirm").status_code == 409  # nothing waiting yet
    vms[ip_of("db1")].join_rc = 7
    join = wait_job(app, client.post("/api/cluster-join", json={}))
    assert join["state"] == "waiting_operator" and join["error"] is None
    vms[ip_of("db1")].join_rc = 0
    hc = wait_job(app, client.post("/api/hc-confirm"))
    assert hc["state"] == "succeeded" and vms[ip_of("db1")].calls[-1] == ["bp-cluster-join", "--confirm", "hc"]
    assert client.get(f"/api/jobs/{join['id']}").json()["state"] == "succeeded"


def test_cluster_join_failure_carries_exit_code_and_next_action(client, app, vms, ready):
    deploy(client, app)
    all_done(vms, client)
    vms[ip_of("db1")].join_rc = 4
    job = wait_job(app, client.post("/api/cluster-join", json={}))
    assert job["state"] == "failed" and job["error"]["exit_code"] == 4 and job["error"]["hint"]


def test_hc_confirm_failure_keeps_waiting_job_open(client, app, vms, ready):
    deploy(client, app)
    all_done(vms, client)
    vms[ip_of("db1")].join_rc = 7
    join = wait_job(app, client.post("/api/cluster-join", json={}))
    vms[ip_of("db1")].join_rc = 6
    hc = wait_job(app, client.post("/api/hc-confirm"))
    assert hc["state"] == "failed" and hc["error"]["exit_code"] == 6
    assert client.get(f"/api/jobs/{join['id']}").json()["state"] == "waiting_operator"


def test_single_topology_uses_local_join(client, app, vms, ready):
    client.put("/api/project/topology", json={"topology": "single", "single_slot": "aio"})
    s = client.get("/api/project").json()["servers"][0]
    s.update(hypervisor_id="kvm-01", hostname="bp-aio", ip="10.0.6.50", placement={"pool": "default", "network": "br0"})
    client.put("/api/project/servers", json=[s])
    deploy(client, app)
    vm = vms.setdefault("10.0.6.50", FakeVm())
    vm.up, vm.status = True, status_json("done", "F90")
    vm.status_seq = [
        status_json("done", "F90"), status_json("running", "J20", phase="cluster-join"),
        status_json("waiting_operator", "J70", phase="cluster-join"),
    ]  # fmt: skip
    app.state.bp.join_poll_interval = 0
    job = wait_job(app, client.post("/api/cluster-join", json={}))
    assert job["state"] == "waiting_operator" and job["result"] == {"exit_code": 7}
    assert not any(c[0] == "bp-cluster-join" for c in vm.calls)  # watched, never started over SSH
    assert ledger(client)["cluster_join_started"] is True


def _single(client, app, vms):
    client.put("/api/project/topology", json={"topology": "single", "single_slot": "aio"})
    s = client.get("/api/project").json()["servers"][0]
    s.update(hypervisor_id="kvm-01", hostname="bp-aio", ip="10.0.6.50", placement={"pool": "default", "network": "br0"})
    client.put("/api/project/servers", json=[s])
    deploy(client, app)
    vm = vms.setdefault("10.0.6.50", FakeVm())
    vm.up = True
    app.state.bp.join_poll_interval = 0
    return vm


def test_single_join_phase_counts_as_firstboot_done_and_shows_join_state(client, app, vms, ready):
    vm = _single(client, app, vms)
    vm.status = status_json("running", "J40", phase="cluster-join")
    v = statuses(client)["aio"]
    assert v["stage"] == "done" and v["error"] is None and v["join"]["state"] == "running" and v["join"]["step"] == "J40"
    vm.status = status_json("failed", "J40", error={"exit_code": 4, "message": "J40 실패", "hint": "로그 확인"}, failed_step="J40", phase="cluster-join")
    v = statuses(client)["aio"]
    assert v["stage"] == "done" and v["join"]["state"] == "failed" and v["join"]["exit_code"] == 4 and v["error"] is None


def test_single_join_watch_reaches_done(client, app, vms, ready):
    vm = _single(client, app, vms)
    vm.status_seq = [status_json("done", "F90"), status_json("done", "J90", phase="cluster-join")]
    job = wait_job(app, client.post("/api/cluster-join", json={}))
    assert job["state"] == "succeeded" and not any(c[0] == "bp-cluster-join" for c in vm.calls)


def test_single_join_watch_failure_carries_exit_code(client, app, vms, ready):
    vm = _single(client, app, vms)
    vm.status_seq = [status_json("done", "F90"), status_json("done", "F90"), status_json("failed", "J40", phase="cluster-join")]
    vm.status_seq[-1]["exit_code"] = 4
    # first read is the guard (join not failed yet); the watcher then sees the failure
    job = wait_job(app, client.post("/api/cluster-join", json={}))
    assert job["state"] == "failed" and job["error"]["exit_code"] == 4


def test_single_retry_after_failed_join_runs_local_over_ssh(client, app, vms, ready):
    vm = _single(client, app, vms)
    vm.status = status_json("failed", "J40", phase="cluster-join")
    wait_job(app, client.post("/api/cluster-join", json={}))
    assert vm.calls[-1] == ["bp-cluster-join", "--local"]


def test_hc_confirm_without_job_checks_bp_status(client, app, vms, ready):
    vm = _single(client, app, vms)
    vm.status = status_json("running", "J40", phase="cluster-join")
    assert client.post("/api/hc-confirm").status_code == 409
    vm.status = status_json("waiting_operator", "J70", phase="cluster-join")
    hc = wait_job(app, client.post("/api/hc-confirm"))
    assert hc["state"] == "succeeded" and vm.calls[-1] == ["bp-cluster-join", "--local", "--confirm", "hc"]


def test_ha_join_retry_from_step_allowed_after_controller_join_failed(client, app, vms, ready):
    deploy(client, app)
    all_done(vms, client)
    vms[ip_of("db1")].status = status_json("failed", "J40", phase="cluster-join")
    assert statuses(client)["db1"]["stage"] == "done"
    job = wait_job(app, client.post("/api/cluster-join", json={"from_step": "J40"}))
    assert job["state"] == "succeeded" and vms[ip_of("db1")].calls[-1] == ["bp-cluster-join", "--from", "J40"]


# ---- ledger API and cleanup preview ----------------------------------------------------------------------------------------------


def test_cleanup_preview_lists_only_ledger_resources_and_deletes_nothing(client, app, farm, ready):
    deploy(client, app)
    farm.by_id["kvm-01"].vms.setdefault("someone-elses-vm", None)  # a VM we never made stays out of every list
    allr = client.post("/api/deploy/cleanup/preview", json={"mode": "all"}).json()
    assert len(allr["resources"]) == 25 and allr["confirm_id"].startswith("c-")
    one = client.post("/api/deploy/cleanup/preview", json={"mode": "recreate_vm", "slot": "db1"}).json()
    assert sorted(r["kind"] for r in one["resources"]) == ["disk", "disk", "seed_iso", "vm"]
    assert {r["slot"] for r in one["resources"]} == {"db1"} and all("someone" not in r["name"] for r in allr["resources"])
    assert farm.by_id["kvm-01"].deleted == []  # a preview never deletes


def test_cleanup_preview_input_errors(client, app, ready):
    assert client.post("/api/deploy/cleanup/preview", json={"mode": "all"}).status_code == 404  # no ledger
    deploy(client, app)
    assert client.post("/api/deploy/cleanup/preview", json={"mode": "x"}).status_code == 400
    assert client.post("/api/deploy/cleanup/preview", json={"mode": "recreate_vm"}).status_code == 400
    assert client.post("/api/deploy/cleanup/preview", json={"mode": "recreate_vm", "slot": "nope"}).status_code == 404


def test_cleanup_and_retry_stay_501_until_stage_3(client, ready):
    assert client.post("/api/deploy/cleanup", json={"confirm_id": "c-x"}).status_code == 501
    assert client.post("/api/deploy/vms/db1/retry").status_code == 501


def test_status_before_any_deploy_is_empty(client, ready):
    assert client.get("/api/deploy/status").json() == {"deploy_id": None, "cluster_join_started": False, "vms": []}
    assert isinstance(client, TestClient)


def test_deploy_screen_polls_every_two_seconds_without_websocket():
    web = Path(__file__).resolve().parents[3] / "manager" / "web" / "app.js"
    js = web.read_text(encoding="utf-8")
    assert "setInterval(tick, 2000)" in js and "WebSocket" not in js and "EventSource" not in js
    for path in ("/api/deploy/status", "/api/cluster-join", "/api/hc-confirm", "waiting_operator"):
        assert path in js
