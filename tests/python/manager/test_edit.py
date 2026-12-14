from .conftest import PASSPHRASE


def hv(client, kind="kvm", address="10.0.0.5"):
    return client.post(
        "/api/hypervisors", json={"kind": kind, "address": address, "username": "u", "password": "pw"}
    ).json()["id"]


def test_topology_creates_slots_with_catalog_sizes(client, project):
    r = client.put("/api/project/topology", json={"topology": "ha6-lab"})
    assert r.status_code == 200
    servers = r.json()["servers"]
    assert [s["slot"] for s in servers] == ["app1", "app2", "db1", "db2", "rtp1", "rtp2"]
    assert servers[0]["vcpu"] > 0 and servers[0]["memory_gb"] > 0


def test_topology_keeps_existing_slot_input(client, project):
    client.put("/api/project/topology", json={"topology": "ha6-lab"})
    servers = client.get("/api/project").json()["servers"]
    servers[0]["hostname"] = "bp-app1"
    client.put("/api/project/servers", json=servers)
    r = client.put("/api/project/topology", json={"topology": "ha6-lab"})
    assert r.json()["servers"][0]["hostname"] == "bp-app1"


def test_single_slot_and_bad_values(client, project):
    r = client.put("/api/project/topology", json={"topology": "single", "single_slot": "aio-full"})
    assert [s["slot"] for s in r.json()["servers"]] == ["aio-full"]
    assert client.put("/api/project/topology", json={"topology": "single"}).json()["servers"][0]["slot"] == "aio"
    assert client.put("/api/project/topology", json={"topology": "single", "single_slot": "x"}).status_code == 400
    assert client.put("/api/project/topology", json={"topology": "nope"}).status_code == 400


def test_v31_same_kvm_host_warns(client, project):
    h1 = hv(client)
    client.put("/api/project/topology", json={"topology": "ha6-lab"})
    servers = client.get("/api/project").json()["servers"]
    for s in servers:
        s["hypervisor_id"] = h1
    r = client.put("/api/project/servers", json=servers)
    ids = [(f["id"], f["path"]) for f in r.json()["findings"]]
    assert ("V-31", "cluster.config_db") in ids and ("V-31", "cluster.redis") in ids
    assert all(f["level"] == "WARN" for f in r.json()["findings"] if f["id"] == "V-31")


def test_v31_spread_hosts_no_warning(client, project):
    h1, h2, h3 = hv(client, address="10.0.0.5"), hv(client, address="10.0.0.6"), hv(client, address="10.0.0.7")
    client.put("/api/project/topology", json={"topology": "ha6-lab"})
    servers = client.get("/api/project").json()["servers"]
    # db1/db2 apart, app1/app2 apart, but sentinels app1/db1/db2 and mongo arbiter need three hosts
    where = {"app1": h1, "app2": h2, "db1": h2, "db2": h3, "rtp1": h1, "rtp2": h2}
    for s in servers:
        s["hypervisor_id"] = where[s["slot"]]
    r = client.put("/api/project/servers", json=servers)
    assert [f for f in r.json()["findings"] if f["id"] == "V-31"] == []


def test_v31_vcenter_cluster_only_gives_notice(client, project):
    h = hv(client, kind="vcenter")
    client.put("/api/project/topology", json={"topology": "ha6-lab"})
    servers = client.get("/api/project").json()["servers"]
    for s in servers:
        s["hypervisor_id"] = h
    findings = client.put("/api/project/servers", json=servers).json()["findings"]
    assert any(f["id"] == "V-31" and "DRS" in f["message"] for f in findings)


def test_v26_small_spec_warns(client, project):
    client.put("/api/project/topology", json={"topology": "single"})
    servers = client.get("/api/project").json()["servers"]
    servers[0]["vcpu"] = 1
    findings = client.put("/api/project/servers", json=servers).json()["findings"]
    assert any(f["id"] == "V-26" and f["path"] == "servers[0].vcpu" for f in findings)


def test_servers_reject_unknown_hypervisor_and_duplicate_slot(client, project):
    s = {"slot": "a", "hypervisor_id": "kvm-99"}
    assert client.put("/api/project/servers", json=[s]).status_code == 400
    assert client.put("/api/project/servers", json=[{"slot": "a"}, {"slot": "a"}]).status_code == 400


def test_passphrase_rules(client, project):
    r = client.put("/api/session/passphrase", json={"passphrase": "short", "confirm": "short"})
    assert r.status_code == 422 and r.json()["findings"][0]["id"] == "V-24"
    r = client.put("/api/session/passphrase", json={"passphrase": PASSPHRASE, "confirm": PASSPHRASE + "x"})
    assert r.status_code == 422
    assert PASSPHRASE not in r.text
    assert client.get("/api/project").json()["passphrase_set"] is False
    assert (
        client.put("/api/session/passphrase", json={"passphrase": PASSPHRASE, "confirm": PASSPHRASE}).status_code == 200
    )
    assert client.get("/api/project").json()["passphrase_set"] is True
    assert client.delete("/api/session/passphrase").status_code == 204
    assert client.get("/api/project").json()["passphrase_set"] is False


def test_vmware_input_defaults_and_esxi_rule(client, project):
    assert client.get("/api/project").json()["options"]["vmware_input"] == "seed_iso"
    hv(client, kind="vcenter")
    assert client.get("/api/project").json()["options"]["vmware_input"] == "ovf_properties"
    hv(client, kind="esxi", address="10.0.0.9")
    r = client.put("/api/project/options", json={"vmware_input": "ovf_properties"})
    assert r.status_code == 422
    r = client.put("/api/project/options", json={"vmware_input": "guestinfo", "elastic": True})
    assert r.status_code == 200 and r.json()["options"]["vmware_input"] == "guestinfo"
    assert client.put("/api/project/options", json={"vmware_input": "bogus"}).status_code == 400


def test_common_roundtrip(client, project):
    body = {
        "prefix": 24,
        "gateway": "10.0.6.1",
        "dns": ["10.0.6.2"],
        "ntp": ["10.0.6.1"],
        "timezone": "UTC",
        "cluster_cidr": "10.0.6.0/24",
        "vip": {"address": "10.0.6.100", "virtual_router_id": 51},
        "public_hostname": "cc.example.com",
    }
    r = client.put("/api/project/common", json=body)
    assert r.status_code == 200 and r.json()["common"]["vip"]["address"] == "10.0.6.100"


def test_catalog_endpoint(client):
    c = client.get("/api/catalog").json()
    assert "ha6-lab" in c["topologies"]["topologies"] and "presets" in c["presets"]
