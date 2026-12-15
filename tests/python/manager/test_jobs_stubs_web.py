import re
import time
from pathlib import Path

import pytest

from manager import jobs
from manager.api.stubs import STUBS
from manager.errors import ManagerError

from .conftest import PASSWORD


def test_job_lifecycle_log_redaction_and_persistence(app, client, project):
    state = app.state.bp
    state.hv_passwords["kvm-01"] = PASSWORD

    def work(ctx):
        ctx.progress(40, "bp-db1: F45 mariadb")
        ctx.log(f"login with {PASSWORD}")
        return {"done": True}

    job = state.jobs.submit("deploy", work)
    state.jobs.wait(job.id)
    d = client.get(f"/api/jobs/{job.id}").json()
    assert d["state"] == "succeeded" and d["progress"] == 100 and d["result"] == {"done": True}
    log = client.get(f"/api/jobs/{job.id}/log?offset=0").json()
    assert log["eof"] is True and log["lines"] == ["login with ***"] and log["offset"] == 1
    assert client.get(f"/api/jobs/{job.id}/log?offset=1").json()["lines"] == []
    saved = Path(project["path"]).parent / "jobs" / f"{job.id}.json"
    assert saved.exists() and PASSWORD not in saved.read_text(encoding="utf-8")
    assert PASSWORD not in (saved.with_suffix(".log")).read_text(encoding="utf-8")
    assert [j["id"] for j in client.get("/api/jobs?project=current").json()] == [job.id]


def test_job_failure_has_error_and_no_internal_detail(app, client, project):
    state = app.state.bp

    def boom(ctx):
        raise ManagerError(502, "hypervisor_unreachable", "연결하지 못했습니다.", "방화벽을 확인하세요.")

    def crash(ctx):
        raise RuntimeError(f"secret {PASSWORD}")

    a = state.jobs.wait(state.jobs.submit("image_upload", boom).id)
    assert a.state == "failed" and a.error["code"] == "hypervisor_unreachable"
    b = state.jobs.wait(state.jobs.submit("deploy", crash).id)
    assert b.state == "failed" and PASSWORD not in str(b.error)


def test_same_kind_running_is_409_and_cancel_rules(app, client, project):
    state = app.state.bp
    release = []

    def slow(ctx):
        while not release and not ctx.cancelled:
            time.sleep(0.01)

    up = state.jobs.submit("image_upload", slow)
    with pytest.raises(ManagerError) as e:
        state.jobs.submit("image_upload", slow)
    assert e.value.status == 409
    assert client.post("/api/app/shutdown").status_code == 409
    assert client.post(f"/api/jobs/{up.id}/cancel").status_code == 202
    assert state.jobs.wait(up.id).state == "cancelled"
    dep = state.jobs.submit("deploy", slow)
    assert client.post(f"/api/jobs/{dep.id}/cancel").status_code == 409
    release.append(1)
    state.jobs.wait(dep.id)
    assert client.get("/api/jobs/job-nope").status_code == 404


def test_interrupted_job_is_reported_after_restart(client, project, tmp_path):
    d = Path(project["path"]).parent / "jobs"
    d.mkdir()
    (d / "job-20261214-130401-a1b2.json").write_text(
        '{"id":"job-20261214-130401-a1b2","kind":"deploy","state":"running","progress":42,"step":"x",'
        '"started":null,"finished":null,"error":null,"result":null}',
        encoding="utf-8",
    )
    listed = client.get("/api/jobs").json()
    assert listed[0]["state"] == "failed" and listed[0]["error"]["code"] == "interrupted"


def test_shutdown_ok_when_idle(app, client):
    called = []
    app.state.on_shutdown = lambda: called.append(1)
    assert client.post("/api/app/shutdown").status_code == 202 and called


def test_job_kinds_match_contract():
    assert "imagebuild_run" in jobs.KINDS and len(jobs.KINDS) == 10


@pytest.mark.parametrize(("method", "path", "label"), STUBS)
def test_stub_returns_501_in_contract_format(client, project, method, path, label):
    url = "/api" + re.sub(r"\{[^}]+\}", "x", path)
    r = client.request(method, url)
    assert r.status_code == 501, url
    assert r.json()["error"]["code"] == "not_implemented"
    assert label in r.json()["error"]["message"]


def test_deploy_status_without_ledger_and_ledger_404(client, project):
    assert client.get("/api/deploy/status").json() == {"deploy_id": None, "cluster_join_started": False, "vms": []}
    assert client.get("/api/deploy/ledger").status_code == 404


def test_deploy_status_reads_ledger(client, project):
    ledger = {
        "schema_version": 1,
        "deploy_id": "d1",
        "cluster_join_started": True,
        "resources": [{"kind": "vm", "slot": "db1", "name": "bp-db1"}, {"kind": "disk", "name": "x"}],
    }
    import json

    (Path(project["path"]).parent / "deploy-ledger.json").write_text(json.dumps(ledger), encoding="utf-8")
    s = client.get("/api/deploy/status").json()
    assert s["cluster_join_started"] is True and [v["slot"] for v in s["vms"]] == ["db1"]
    assert client.get("/api/deploy/ledger").json()["deploy_id"] == "d1"


# ---- static screen ------------------------------------------------------------------------------

WEB = Path(__file__).resolve().parents[3] / "manager" / "web"


def test_web_has_twelve_korean_steps_and_no_external_resources():
    js = (WEB / "app.js").read_text(encoding="utf-8")
    steps = re.search(r"const STEPS = \[(.*?)\];", js, re.S).group(1)
    assert len(re.findall(r'"[^"]+"', steps)) == 12
    for name in (
        "프로젝트",
        "하이퍼바이저",
        "이미지",
        "토폴로지",
        "서버별 설정",
        "보안",
        "검토",
        "배포 진행",
        "클러스터 구성",
        "H&C 등록",
    ):
        assert name in steps
    for f in ("index.html", "app.js", "style.css"):
        text = (WEB / f).read_text(encoding="utf-8")
        assert not re.search(r"https?://", text), f  # closed network: nothing from the internet
    assert "innerHTML" not in js  # server data goes in with textContent only
    assert "localStorage" not in js  # secrets and token never persist
    assert "sessionStorage" in js and "X-BP-Token" in js


def test_index_served(client):
    r = client.get("/")
    assert r.status_code == 200 and "배포 관리자" in r.text and r.headers["cache-control"] == "no-store"
