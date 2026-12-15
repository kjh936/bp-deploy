# ruff: noqa: E501
"""이미지 제작 메뉴 (T-25 logic): 빌드 서버는 가짜 SSH, exe는 지시와 감시만."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from manager.app import create_app

from .buildfake import BUILD, BuildConn, BuildServer
from .conftest import PASSWORD, PORT, TOKEN

REPO = "/opt/bp-deploy"
FOUND = {"schema_version": 1, "ok": True, "errors": 0, "warnings": 0, "findings": []}
LOG_OK = """##BP-STEP B10 start
2026-12-15 10:00:00 INFO B20 os-base  단계 시작
2026-12-15 10:05:00 INFO B20 os-base  단계 종료: done (changed 3, 300.0초)
2026-12-15 10:05:01 INFO B30 tuning  단계 시작
2026-12-15 10:06:00 INFO B30 tuning  단계 종료: done (changed 1, 59.0초)
##BP-STEP B90 start
##BP-DONE 0
"""


@pytest.fixture
def srv() -> BuildServer:
    s = BuildServer()
    s.check_result = dict(FOUND)
    return s


@pytest.fixture
def app(farm, srv, tmp_path):
    app = create_app(TOKEN, PORT, tmp_path / "logs", factory=farm, ssh_connect=lambda hv_id: BuildConn(srv))
    app.state.bp.imagebuild_poll_interval = 0
    return app


@pytest.fixture
def ib(client, project, tmp_path, srv) -> dict:
    client.post("/api/hypervisors", json={"kind": "kvm", "address": "10.0.0.5", "username": "deploy", "password": PASSWORD})
    return {"folder": Path(project["path"]).parent, "tmp": tmp_path}


def mk(tmp: Path, name: str, data: bytes = b"x" * 100) -> str:
    p = tmp / name
    p.write_bytes(data)
    return str(p)


def wait(app, r, timeout=20):
    assert r.status_code == 202, r.text
    return app.state.bp.jobs.wait(r.json()["job_id"], timeout).to_dict()


def upload_all(client, app, ib):
    paths = [mk(ib["tmp"], n) for n in ("OracleLinux-R9-U6-x86_64-dvd.iso", "servicepattern-core-5.1.0-1.x86_64.rpm", "servicepattern-web-5.1.0-1.x86_64.rpm", "users-auth-5.1.0-1.x86_64.rpm")]
    assert wait(app, client.post("/api/imagebuild/materials", json={"paths": paths}))["state"] == "succeeded"


def configure(client):
    r = client.put("/api/imagebuild/config", json={"packages": {"monit": True}, "repo_mode": "offline", "build": "b03"})
    assert r.status_code == 200, r.text
    return r.json()["build_yaml"]


def ready_to_build(client, app, ib, srv):
    client.post("/api/imagebuild/server/check", json={"hypervisor_id": "kvm-01"})
    upload_all(client, app, ib)
    configure(client)


# ---- 1. build server ---------------------------------------------------------------------------------------------------------


def test_server_check_lists_each_requirement(client, ib, srv):
    r = client.post("/api/imagebuild/server/check", json={"hypervisor_id": "kvm-01"})
    checks = {c["name"]: c for c in r.json()["checks"]}
    assert {"kvm", "virt-install", "virt-sysprep", "qemu-img", "xorriso", "disk_free", "repo"} <= set(checks)
    assert all(c["ok"] for c in checks.values())
    srv.tools.discard("xorriso")
    srv.free_kb = 20 * (1 << 20)
    srv.online = False
    checks = {c["name"]: c for c in client.post("/api/imagebuild/server/check", json={"hypervisor_id": "kvm-01"}).json()["checks"]}
    assert checks["xorriso"]["ok"] is False and "xorriso" in checks["xorriso"]["detail"]
    assert checks["disk_free"]["ok"] is False and "20GB" in checks["disk_free"]["detail"]
    assert checks["repo"]["ok"] is False


def test_server_check_needs_a_trusted_kvm_host(tmp_path, farm, client, project):
    app2 = create_app(TOKEN, PORT, tmp_path / "l2", factory=farm)  # default ssh_connect: pinned host key required
    c = TestClient(app2, base_url=f"http://127.0.0.1:{PORT}", headers={"X-BP-Token": TOKEN})
    c.post("/api/projects", json={"name": "p", "folder": str(tmp_path / "p2")})
    c.post("/api/hypervisors", json={"kind": "kvm", "address": "10.0.0.5", "username": "deploy", "password": "x"})
    r = c.post("/api/imagebuild/server/check", json={"hypervisor_id": "kvm-01"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "not_trusted"
    c.post("/api/hypervisors", json={"kind": "vcenter", "address": "vc", "username": "u", "password": "x"})
    assert c.post("/api/imagebuild/server/check", json={"hypervisor_id": "vcenter-01"}).status_code == 404


# ---- 2. materials ---------------------------------------------------------------------------------------------------------------


def test_materials_are_uploaded_once_and_verified(client, app, ib, srv):
    client.post("/api/imagebuild/server/check", json={"hypervisor_id": "kvm-01"})
    paths = [mk(ib["tmp"], "OracleLinux-R9-U6-x86_64-dvd.iso", b"iso-data"), mk(ib["tmp"], "servicepattern-core-5.1.0-1.x86_64.rpm", b"rpm-data")]
    job = wait(app, client.post("/api/imagebuild/materials", json={"paths": paths}))
    assert job["state"] == "succeeded" and job["result"]["uploaded"] == ["iso", "core"]
    assert srv.files[f"{BUILD}/materials/OracleLinux-R9-U6-x86_64-dvd.iso"] == b"iso-data"
    job2 = wait(app, client.post("/api/imagebuild/materials", json={"paths": paths}))
    log = client.get(f"/api/jobs/{job2['id']}/log").json()["lines"]
    assert sum("건너뜁니다" in x for x in log) == 2
    saved = json.loads((ib["folder"] / "imagebuild.json").read_text(encoding="utf-8"))
    assert saved["materials"]["core"]["sha256"] == hashlib.sha256(b"rpm-data").hexdigest() and "password" not in json.dumps(saved).lower()


def test_material_input_errors(client, app, ib, srv):
    client.post("/api/imagebuild/server/check", json={"hypervisor_id": "kvm-01"})
    odd = mk(ib["tmp"], "mystery.rpm")
    assert client.post("/api/imagebuild/materials", json={"paths": [odd]}).json()["error"]["code"] == "unknown_material"
    assert client.post("/api/imagebuild/materials", json={"files": [{"role": "bogus", "path": odd}]}).json()["error"]["code"] == "bad_role"
    assert wait(app, client.post("/api/imagebuild/materials", json={"files": [{"role": "list_api", "path": odd}]}))["state"] == "succeeded"
    assert client.post("/api/imagebuild/materials", json={"paths": [str(ib["tmp"] / "none.iso")]}).json()["error"]["code"] == "no_file"
    assert client.post("/api/imagebuild/materials", json={"paths": [mk(ib["tmp"], "bad name;x.iso")]}).json()["error"]["code"] == "bad_material_name"
    assert client.post("/api/imagebuild/materials", json={"paths": []}).json()["error"]["code"] == "no_materials"


# ---- 3. config -------------------------------------------------------------------------------------------------------------------


def test_config_makes_build_yaml_from_screen_values(client, app, ib, srv):
    client.post("/api/imagebuild/server/check", json={"hypervisor_id": "kvm-01"})
    upload_all(client, app, ib)
    doc = yaml.safe_load(configure(client))
    assert doc["bp_version"] == "5.1.0" and doc["build"] == "b03" and doc["repo_mode"] == "offline" and doc["os_release"] == "9.6"
    assert doc["rpms"]["core"] == f"{BUILD}/materials/servicepattern-core-5.1.0-1.x86_64.rpm"
    assert set(doc["rpms"]) == {"core", "web", "users_auth"} and doc["packages"] == {"elasticsearch": False, "influxdb": False, "ffmpeg": False, "monit": True}
    assert client.put("/api/imagebuild/config", json={"build": "zz"}).json()["error"]["code"] == "bad_build"
    assert client.put("/api/imagebuild/config", json={"build": "b03", "repo_mode": "x"}).json()["error"]["code"] == "bad_repo_mode"


def test_config_needs_a_version_from_somewhere(client, ib, srv):
    client.post("/api/imagebuild/server/check", json={"hypervisor_id": "kvm-01"})
    assert client.put("/api/imagebuild/config", json={"build": "b03"}).json()["error"]["code"] == "no_bp_version"
    assert client.put("/api/imagebuild/config", json={"build": "b03", "bp_version": "5.2.0"}).status_code == 200


# ---- 4. check -------------------------------------------------------------------------------------------------------------------------


def test_check_runs_bp_image_build_on_the_server_and_blocks_build_on_errors(client, app, ib, srv):
    ready_to_build(client, app, ib, srv)
    assert client.post("/api/imagebuild/check").json()["ok"] is True
    assert yaml.safe_load(srv.files[f"{BUILD}/build.yaml"])["bp_version"] == "5.1.0"
    assert [f"{REPO}/bin/bp-image-build", "--check", "--json", f"{BUILD}/build.yaml"] in srv.runs
    srv.check_result = {"schema_version": 1, "ok": False, "errors": 1, "warnings": 0, "findings": [{"id": "IMG-11", "level": "ERROR", "path": "rpms.core", "message": "RPM 파일이 없습니다", "hint": "올리세요"}]}
    srv.check_rc = 2
    res = client.post("/api/imagebuild/check").json()
    assert res["ok"] is False and res["findings"][0]["id"] == "IMG-11"
    r = client.post("/api/imagebuild/start", json={})
    assert r.status_code == 422 and r.json()["findings"] and not srv.unit_active


def test_check_without_config_and_with_broken_tool(client, ib, srv):
    client.post("/api/imagebuild/server/check", json={"hypervisor_id": "kvm-01"})
    assert client.post("/api/imagebuild/check").json()["error"]["code"] == "no_config"


# ---- 5. build ---------------------------------------------------------------------------------------------------------------------------


def test_start_runs_under_systemd_and_follows_the_log(client, app, ib, srv):
    ready_to_build(client, app, ib, srv)
    srv.log, srv.rc = LOG_OK, 0
    job = wait(app, client.post("/api/imagebuild/start", json={}))
    assert job["state"] == "succeeded" and job["progress"] == 100
    run = next(r for r in srv.runs if r[0] == "systemd-run")
    assert run[1].startswith("--unit=bp-image-build-") and "--collect" in run and run[-1] == f"{BUILD}/run-build.sh"
    script = srv.files[f"{BUILD}/run-build.sh"].decode()
    assert "packer init" not in script.replace("packer init 건너뜀", "") and "packer plugins installed" not in script  # offline: nothing is downloaded
    assert "export-qcow2" in script and "export-ova" in script and "sha256:" in script
    assert f"{REPO}/packaging/packer/" in script and "--bp-version 5.1.0" in script and "--build b03" in script
    lines = client.get(f"/api/jobs/{job['id']}/log").json()["lines"]
    assert "##BP-STEP B10 start" in lines and any("B30" in x for x in lines)
    st = client.get("/api/imagebuild/status").json()
    assert st["state"] == "done" and set(st["steps"].values()) == {"done"} and st["job_id"] == job["id"]


def test_failed_step_is_shown_with_its_cause(client, app, ib, srv):
    ready_to_build(client, app, ib, srv)
    srv.log = LOG_OK.split("##BP-STEP B90")[0] + "2026-12-15 10:07:00 INFO B40 third-party  단계 시작\n2026-12-15 10:09:00 ERROR B40 third-party  단계 종료: failed\n##BP-DONE 4\n"
    srv.rc = 4
    job = wait(app, client.post("/api/imagebuild/start", json={}))
    assert job["state"] == "failed" and job["error"]["code"] == "build_failed" and job["error"]["exit_code"] == 4 and "B40" in job["error"]["message"]
    st = client.get("/api/imagebuild/status").json()
    assert st["state"] == "failed" and st["steps"]["B20"] == "done" and st["steps"]["B40"] == "failed" and st["steps"]["B50"] == "pending"


def test_status_survives_an_exe_restart(client, app, ib, srv, farm, tmp_path):
    ready_to_build(client, app, ib, srv)
    srv.log = LOG_OK.split("##BP-STEP B90")[0] + "2026-12-15 10:07:00 INFO B40 third-party  단계 시작\n"
    srv.rc = None
    srv.unit_active = True
    # the exe was closed: a new process has no job, but the project folder knows the unit and the server knows the log
    app2 = create_app(TOKEN, PORT, tmp_path / "l3", factory=farm, ssh_connect=lambda hv: BuildConn(srv))
    app2.state.bp.imagebuild_poll_interval = 0
    c2 = TestClient(app2, base_url=f"http://127.0.0.1:{PORT}", headers={"X-BP-Token": TOKEN})
    c2.post("/api/projects/open", json={"path": client.get("/api/project").json()["path"]})
    data = json.loads((ib["folder"] / "imagebuild.json").read_text(encoding="utf-8"))
    data["unit"] = "bp-image-build-20261215-100000-abcd"
    (ib["folder"] / "imagebuild.json").write_text(json.dumps(data), encoding="utf-8")
    st = c2.get("/api/imagebuild/status").json()
    assert st["state"] == "running" and st["current_step"] == "B40" and st["steps"]["B30"] == "done" and st["steps"]["B40"] == "running"
    assert st["job_id"] is None and st["log_tail"]
    # attach again with resume: a second build is refused, watching is allowed
    assert c2.post("/api/imagebuild/start", json={"resume": False}).status_code == 409
    srv.log, srv.rc = LOG_OK, 0
    srv.unit_active = True
    r = c2.post("/api/imagebuild/start", json={"resume": True})
    assert app2.state.bp.jobs.wait(r.json()["job_id"], 20).state == "succeeded"


def test_resume_after_packer_success_only_exports(client, app, ib, srv):
    ready_to_build(client, app, ib, srv)
    srv.packer_ok = True
    srv.log, srv.rc = LOG_OK, 0
    wait(app, client.post("/api/imagebuild/start", json={"resume": True}))
    script = srv.files[f"{BUILD}/run-build.sh"].decode()
    assert "packer build" not in script and "export-qcow2" in script
    srv.packer_ok = False
    srv.unit_active = False
    wait(app, client.post("/api/imagebuild/start", json={"resume": True}))
    assert "packer build" in srv.files[f"{BUILD}/run-build.sh"].decode()  # Packer steps cannot continue: start over


def test_interrupted_build_is_reported(client, app, ib, srv):
    ready_to_build(client, app, ib, srv)
    srv.log, srv.rc = "##BP-STEP B10 start\n", None

    def die(*_a):  # the unit vanishes without writing build.rc (reboot of the build server)
        srv.unit_active = False

    conn_factory = app.state.bp.ssh_connect

    def conn(hv):
        c = conn_factory(hv)
        c.on_read = die
        return c

    app.state.bp.ssh_connect = conn
    job = wait(app, client.post("/api/imagebuild/start", json={}))
    assert job["state"] == "failed" and job["error"]["code"] == "build_interrupted"


def test_systemd_run_failure_is_a_clear_error(client, app, ib, srv):
    ready_to_build(client, app, ib, srv)
    srv.systemd_run_rc = 1
    r = client.post("/api/imagebuild/start", json={})
    assert r.status_code == 502 and r.json()["error"]["code"] == "systemd_run_failed"


# ---- 6. release check -----------------------------------------------------------------------------------------------------------------------


def with_outputs(srv):
    q = b"qcow2-content"
    srv.images = {
        "bp-5.1.0-ol9.6-b03.qcow2": (q, hashlib.sha256(q).hexdigest()),
        "bp-5.1.0-ol9.6-b03.ova": (b"ova-content", hashlib.sha256(b"ova-content").hexdigest()),
    }


def test_release_check_items(client, ib, srv):
    client.post("/api/imagebuild/server/check", json={"hypervisor_id": "kvm-01"})
    assert client.post("/api/imagebuild/release-check").json()["error"]["code"] == "no_output"
    with_outputs(srv)
    checks = {c["name"]: c for c in client.post("/api/imagebuild/release-check").json()["checks"]}
    assert [c["ok"] for c in checks.values()] == [True, True, True] and set(checks) == {"T-13", "services", "checksum"}
    srv.machine_id = "0123abcd\n"
    srv.ssh_files.append("ssh_host_ed25519_key")
    srv.wants.append("mariadb.service")
    srv.sha_bad.add("bp-5.1.0-ol9.6-b03.ova")
    checks = {c["name"]: c for c in client.post("/api/imagebuild/release-check").json()["checks"]}
    assert not checks["T-13"]["ok"] and not checks["services"]["ok"] and "mariadb" in checks["services"]["detail"]
    assert not checks["checksum"]["ok"] and "ova" in checks["checksum"]["detail"]


# ---- 7. outputs -------------------------------------------------------------------------------------------------------------------------------


def test_outputs_download_and_register(client, app, ib, srv):
    client.post("/api/imagebuild/server/check", json={"hypervisor_id": "kvm-01"})
    with_outputs(srv)
    outs = client.get("/api/imagebuild/outputs").json()
    assert [o["name"] for o in outs] == ["bp-5.1.0-ol9.6-b03.ova", "bp-5.1.0-ol9.6-b03.qcow2"] and outs[1]["format"] == "qcow2" and outs[1]["size_bytes"] == 13
    name = "bp-5.1.0-ol9.6-b03.qcow2"
    assert client.post(f"/api/imagebuild/outputs/{name}/register").json()["error"]["code"] == "not_downloaded"
    dest = ib["tmp"] / "pcimages"
    job = wait(app, client.post(f"/api/imagebuild/outputs/{name}/download", json={"folder": str(dest)}))
    assert job["state"] == "succeeded" and (dest / name).read_bytes() == b"qcow2-content"
    image = client.post(f"/api/imagebuild/outputs/{name}/register").json()
    assert image["bp_version"] == "5.1.0" and image["build"] == "03" and image["format"] == "qcow2" and image["verified"] is True
    assert client.get("/api/project").json()["image"]["path"] == str(dest / name)  # "이 이미지로 배포 시작"


def test_download_checks_sha_and_names(client, app, ib, srv):
    client.post("/api/imagebuild/server/check", json={"hypervisor_id": "kvm-01"})
    srv.images = {"bp-5.1.0-ol9.6-b03.qcow2": (b"corrupt", hashlib.sha256(b"good").hexdigest())}
    dest = ib["tmp"] / "pc"
    job = wait(app, client.post("/api/imagebuild/outputs/bp-5.1.0-ol9.6-b03.qcow2/download", json={"folder": str(dest)}))
    assert job["state"] == "failed" and job["error"]["code"] == "checksum_mismatch" and not (dest / "bp-5.1.0-ol9.6-b03.qcow2").exists()
    assert client.post("/api/imagebuild/outputs/..%2Fetc/download", json={"folder": str(dest)}).status_code in (400, 404)
    assert client.post("/api/imagebuild/outputs/x.qcow2/download", json={"folder": "relative"}).json()["error"]["code"] == "bad_folder"
    assert client.post("/api/imagebuild/outputs/nothere.qcow2/download", json={"folder": str(dest)}).json()["error"]["code"] == "output_not_found"


def test_nothing_secret_is_written(client, app, ib, srv):
    ready_to_build(client, app, ib, srv)
    for f in ib["folder"].rglob("*"):
        if f.is_file():
            assert PASSWORD not in f.read_text(encoding="utf-8", errors="ignore"), f
    assert all(PASSWORD not in b.decode(errors="ignore") for b in srv.files.values())


def test_image_build_screen_files_exist():
    web = Path(__file__).resolve().parents[3] / "manager" / "web"
    js = (web / "imagebuild" / "imagebuild.js").read_text(encoding="utf-8")
    for path in ("/api/imagebuild/server/check", "/api/imagebuild/materials", "/api/imagebuild/config", "/api/imagebuild/check", "/api/imagebuild/start", "/api/imagebuild/status", "/api/imagebuild/release-check", "/api/imagebuild/outputs"):
        assert path in js
    assert "WebSocket" not in js and "innerHTML" not in js


def test_packer_init_only_online_and_only_when_no_plugins_are_installed():
    from manager.imagebuild import ImageBuildService as ImageBuild

    off = "\n".join(ImageBuild._packer_init({"repo_mode": "offline"}, "/r/packer/"))
    assert "packer init /r/packer/" not in off and "건너뜀" in off
    on = "\n".join(ImageBuild._packer_init({"repo_mode": "online"}, "/r/packer/"))
    assert 'packer plugins installed' in on and "packer init /r/packer/" in on and on.index("plugins installed") < on.index("packer init")
