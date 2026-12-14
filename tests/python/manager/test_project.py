import json
from pathlib import Path

import pytest

from manager import project as proj
from manager.errors import ManagerError

from .conftest import PASSPHRASE, PASSWORD


def test_create_open_roundtrip(client, project, tmp_path):
    path = Path(project["path"])
    assert path.name == "acme-seoul.bpproj" and path.exists()
    assert project["schema_version"] == 1 and project["passphrase_set"] is False
    client.put("/api/project", json={"image": {"path": r"D:\images\bp-5.1.2-ol9.6-b03.qcow2"}})
    r = client.post("/api/projects/open", json={"path": str(path)})
    assert r.status_code == 200
    assert r.json()["image"]["path"].endswith("b03.qcow2")


def test_get_project_needs_open_project(client):
    r = client.get("/api/project")
    assert r.status_code == 409 and r.json()["error"]["code"] == "no_project"


def test_duplicate_and_bad_names(client, project, tmp_path):
    body = {"name": "acme-seoul", "folder": str(tmp_path / "proj")}
    assert client.post("/api/projects", json=body).status_code == 409
    for bad in ("", "a/b", "..", "x" * 65, 'a"b'):
        r = client.post("/api/projects", json={"name": bad, "folder": str(tmp_path)})
        assert r.status_code == 400, bad


def test_open_errors(client, tmp_path):
    assert client.post("/api/projects/open", json={"path": str(tmp_path / "no.bpproj")}).status_code == 404
    bad = tmp_path / "bad.bpproj"
    bad.write_text("{not json", encoding="utf-8")
    assert client.post("/api/projects/open", json={"path": str(bad)}).status_code == 400
    assert client.post("/api/projects/open", json={"path": str(tmp_path / "x.txt")}).status_code == 400


def test_saved_file_contains_no_secrets(client, project, farm):
    """Hypervisor password and passphrase are in memory only; the .bpproj never has them."""
    client.post(
        "/api/hypervisors", json={"kind": "kvm", "address": "10.0.0.5", "username": "deploy", "password": PASSWORD}
    )
    r = client.put("/api/session/passphrase", json={"passphrase": PASSPHRASE, "confirm": PASSPHRASE})
    assert r.json()["passphrase_set"] is True
    client.put("/api/project/common", json={"gateway": "10.0.0.1", "dns": ["10.0.0.2"]})
    client.put("/api/project/options", json={"elastic": True})
    text = Path(project["path"]).read_text(encoding="utf-8")
    assert PASSWORD not in text and PASSPHRASE not in text
    data = json.loads(text)
    assert data["passphrase_set"] is False
    assert not any("password" in k for k in data["hypervisors"][0])
    # the same holds for every API response
    for path in ("/api/project", "/api/hypervisors"):
        body = client.get(path).text
        assert PASSWORD not in body and PASSPHRASE not in body
    assert client.get("/api/project").json()["passphrase_set"] is True


def test_reopen_drops_secrets(client, project):
    client.post(
        "/api/hypervisors", json={"kind": "kvm", "address": "10.0.0.5", "username": "deploy", "password": PASSWORD}
    )
    client.put("/api/session/passphrase", json={"passphrase": PASSPHRASE, "confirm": PASSPHRASE})
    r = client.post("/api/projects/open", json={"path": project["path"]})
    assert r.json()["passphrase_set"] is False
    assert client.get("/api/hypervisors").json()[0]["password_set"] is False


def test_save_refuses_secret_values_and_keys(tmp_path):
    p = proj.Project(
        name="a",
        hypervisors=[proj.HypervisorEntry(id="kvm-01", kind="kvm", address="Hv-Secret-pw-1", port=22, username="u")],
    )
    with pytest.raises(ManagerError):
        proj.save(p, tmp_path / "a.bpproj", [PASSWORD])
    assert not (tmp_path / "a.bpproj").exists()
    with pytest.raises(ManagerError):
        proj.assert_no_secrets({"hypervisors": [{"password": "x"}]}, [])
    proj.assert_no_secrets({"passphrase_set": False}, [PASSWORD])


def test_unknown_fields_in_file_are_dropped_on_save(client, project):
    path = Path(project["path"])
    data = json.loads(path.read_text(encoding="utf-8"))
    data["hypervisors"] = [
        {"id": "kvm-01", "kind": "kvm", "address": "h", "port": 22, "username": "u", "password": "leaked"}
    ]
    path.write_text(json.dumps(data), encoding="utf-8")
    client.post("/api/projects/open", json={"path": str(path)})
    client.put("/api/project", json={"name": "renamed"})
    assert "leaked" not in path.read_text(encoding="utf-8")


def test_export_answer_has_no_secrets(client, project):
    client.put("/api/session/passphrase", json={"passphrase": PASSPHRASE, "confirm": PASSPHRASE})
    r = client.get("/api/project/export/answer")
    assert r.status_code == 200 and PASSPHRASE not in r.text
    assert client.get("/api/project/export/nothing").status_code == 404


def test_create_with_explicit_site_name(client, tmp_path):
    r = client.post(
        "/api/projects", json={"name": "ACME 서울", "folder": str(tmp_path / "p1"), "site_name": "acme-seoul"}
    )
    assert r.status_code == 201
    assert r.json()["site_name"] == "acme-seoul" and "findings" not in r.json()


def test_create_bad_explicit_site_name(client, tmp_path):
    r = client.post("/api/projects", json={"name": "ok", "folder": str(tmp_path / "p2"), "site_name": "Bad_Name"})
    assert r.status_code == 400 and r.json()["error"]["code"] == "bad_site_name"


def test_create_underivable_site_name_gives_finding_and_fix(client, tmp_path):
    r = client.post("/api/projects", json={"name": "ACME 서울", "folder": str(tmp_path / "p3")})
    assert r.status_code == 201
    body = r.json()
    assert body["site_name"] == ""
    assert body["findings"][0]["id"] == "bad_site_name" and body["findings"][0]["hint"]
    r = client.put("/api/project", json={"site_name": "acme-seoul"})
    assert r.status_code == 200 and r.json()["site_name"] == "acme-seoul"
