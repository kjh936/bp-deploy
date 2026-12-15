from .conftest import PASSWORD

KVM = {"kind": "kvm", "address": "10.0.0.5", "port": 22, "username": "deploy", "password": PASSWORD}


def add(client, body=KVM):
    r = client.post("/api/hypervisors", json=body)
    assert r.status_code == 201, r.text
    return r.json()


def test_add_hides_password(client, project):
    hv = add(client)
    assert hv["id"] == "kvm-01" and hv["password_set"] is True and hv["trusted"] is False
    assert PASSWORD not in client.get("/api/hypervisors").text
    assert add(client)["id"] == "kvm-02"


def test_defaults_and_validation(client, project):
    assert add(client, {**KVM, "port": None, "kind": "vcenter"})["port"] == 443
    assert client.post("/api/hypervisors", json={**KVM, "kind": "xen"}).status_code == 400
    assert client.post("/api/hypervisors", json={**KVM, "port": 70000}).status_code == 400
    assert client.post("/api/hypervisors", json={**KVM, "address": " "}).status_code == 400


def test_needs_project(client):
    assert client.get("/api/hypervisors").status_code == 409


def test_test_then_trust(client, project, farm):
    hv = add(client)
    r = client.post(f"/api/hypervisors/{hv['id']}/test")
    body = r.json()
    assert r.status_code == 200 and body["ok"] and body["trusted"] is False
    assert body["fingerprint_kind"] == "ssh" and body["info"] is None  # D-33: no login before trust
    assert farm.by_id["kvm-01"].credential_uses == 0 and farm.by_id["kvm-01"].probes == 1
    assert client.get("/api/hypervisors/kvm-01/inventory").status_code == 409  # not trusted yet
    t = client.post("/api/hypervisors/kvm-01/trust", json={"fingerprint": body["fingerprint"]})
    assert t.status_code == 200 and t.json()["trusted"] is True
    again = client.post("/api/hypervisors/kvm-01/test").json()
    assert again["trusted"] is True and again["info"]["cpu_avx"] is True
    assert farm.by_id["kvm-01"].credential_uses == 1 and farm.passwords["kvm-01"] == PASSWORD
    inv = client.get("/api/hypervisors/kvm-01/inventory").json()
    assert inv["datastores"][0]["name"] == "datastore1"


def test_trust_needs_seen_fingerprint(client, project):
    add(client)
    assert client.post("/api/hypervisors/kvm-01/trust", json={"fingerprint": "SHA256:made-up"}).status_code == 409
    client.post("/api/hypervisors/kvm-01/test")
    assert client.post("/api/hypervisors/kvm-01/trust", json={"fingerprint": "SHA256:made-up"}).status_code == 409


def test_changed_fingerprint_is_untrusted(client, project, farm):
    add(client)
    fp = client.post("/api/hypervisors/kvm-01/test").json()["fingerprint"]
    client.post("/api/hypervisors/kvm-01/trust", json={"fingerprint": fp})
    farm.by_id["kvm-01"].fingerprint = "SHA256:other"
    assert client.post("/api/hypervisors/kvm-01/test").json()["trusted"] is False


def test_address_change_resets_trust(client, project):
    add(client)
    fp = client.post("/api/hypervisors/kvm-01/test").json()["fingerprint"]
    client.post("/api/hypervisors/kvm-01/trust", json={"fingerprint": fp})
    r = client.put("/api/hypervisors/kvm-01", json={**KVM, "address": "10.0.0.6", "password": None})
    assert r.json()["trusted"] is False and r.json()["password_set"] is True


def test_unreachable(client, project, farm):
    farm.overrides["kvm-01"] = {"reachable": False}
    add(client)
    r = client.post("/api/hypervisors/kvm-01/test")
    assert r.status_code == 502
    e = r.json()["error"]
    assert e["code"] == "hypervisor_unreachable" and "10.0.0.5:22" in e["message"] and e["hint"]


def test_vmware_hypervisors_not_yet_available(tmp_path):
    from fastapi.testclient import TestClient

    from manager.app import create_app

    from .conftest import PORT, TOKEN

    c = TestClient(
        create_app(TOKEN, PORT, tmp_path / "l"), base_url=f"http://127.0.0.1:{PORT}", headers={"X-BP-Token": TOKEN}
    )
    c.post("/api/projects", json={"name": "p", "folder": str(tmp_path / "p")})
    c.post("/api/hypervisors", json={**KVM, "kind": "vcenter", "port": 443})
    assert c.post("/api/hypervisors/vcenter-01/test").status_code == 501


def test_delete_and_in_use(client, project):
    add(client)
    client.put("/api/project/topology", json={"topology": "single"})
    srv = client.get("/api/project").json()["servers"]
    srv[0]["hypervisor_id"] = "kvm-01"
    client.put("/api/project/servers", json=srv)
    assert client.delete("/api/hypervisors/kvm-01").status_code == 409
    srv[0]["hypervisor_id"] = None
    client.put("/api/project/servers", json=srv)
    assert client.delete("/api/hypervisors/kvm-01").status_code == 204
    assert client.delete("/api/hypervisors/kvm-01").status_code == 404
