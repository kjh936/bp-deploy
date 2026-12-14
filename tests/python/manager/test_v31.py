"""V-31: redundant pair members on one physical host (design "물리 호스트 배치 검사"). Warning only."""

from manager import validation
from manager.project import HypervisorEntry, Placement, Project, Server

SLOTS = ("app1", "app2", "db1", "db2", "rtp1", "rtp2")


def hv(id_, kind):
    return HypervisorEntry(id=id_, kind=kind, address=id_, port=22 if kind == "kvm" else 443, username="u")


def project(kind_of: dict[str, tuple[str, str | None]], topology="ha6-lab", hypervisors=None) -> Project:
    """kind_of: slot -> (hypervisor id, physical host or None)."""
    servers = [
        Server(slot=s, hostname=f"bp-{s}", hypervisor_id=kind_of[s][0], placement=Placement(host=kind_of[s][1]))
        for s in SLOTS
    ]
    return Project(
        name="p", topology=topology, servers=servers,
        hypervisors=hypervisors or [hv("kvm-01", "kvm"), hv("kvm-02", "kvm")],
    )  # fmt: skip


def paths(p: Project) -> set[str]:
    return {f["path"] for f in validation.check_placement(p) if f["id"] == "V-31"}


def test_all_on_one_kvm_host_warns_for_every_pair_kind():
    p = project({s: ("kvm-01", None) for s in SLOTS})
    found = validation.check_placement(p)
    assert all(f["level"] == "WARN" for f in found)  # never an ERROR: the person may still deploy
    assert {"cluster.config_db", "cluster.reporting_db", "cluster.mongo", "cluster.redis", "cluster.web"} <= paths(p)


def test_db_pair_split_over_two_kvm_hosts_is_quiet_for_db_but_not_for_web():
    where = {s: ("kvm-01", None) for s in SLOTS}
    where.update(db2=("kvm-02", None), app2=("kvm-02", None))
    p = project(where)
    assert "cluster.config_db" not in paths(p) and "cluster.web" not in paths(p)


def test_message_names_both_servers_and_gives_a_next_step():
    p = project({s: ("kvm-01", None) for s in SLOTS})
    f = next(f for f in validation.check_placement(p) if f["path"] == "cluster.web")
    assert "bp-app1" in f["message"] and "bp-app2" in f["message"] and f["hint"]


def test_esxi_hosts_are_told_apart_by_placement_host():
    hv_list = [hv("vc-01", "vcenter")]
    same = project({s: ("vc-01", "esx1.example.com") for s in SLOTS}, hypervisors=hv_list)
    assert "cluster.config_db" in paths(same)
    where = {s: ("vc-01", "esx1.example.com") for s in SLOTS}
    where.update(db2=("vc-01", "esx2.example.com"), app2=("vc-01", "esx2.example.com"))
    assert "cluster.config_db" not in paths(project(where, hypervisors=hv_list))


def test_standalone_esxi_is_one_host():
    p = project({s: ("esx-01", None) for s in SLOTS}, hypervisors=[hv("esx-01", "esxi")])
    assert "cluster.config_db" in paths(p)


def test_vcenter_cluster_only_cannot_be_checked_and_says_so():
    p = project({s: ("vc-01", None) for s in SLOTS}, hypervisors=[hv("vc-01", "vcenter")])
    found = validation.check_placement(p)
    assert len(found) == 1 and "DRS" in found[0]["message"] and found[0]["path"] == "servers"


def test_single_is_never_checked():
    p = Project(
        name="p", topology="single",
        servers=[Server(slot="aio", hostname="bp-aio", hypervisor_id="kvm-01")],
        hypervisors=[hv("kvm-01", "kvm")],
    )  # fmt: skip
    assert validation.check_placement(p) == []


def test_review_endpoint_returns_the_warning_so_the_screen_can_show_it(client, project, fake_validator):
    from .test_validate import ha_client

    ha_client(client)
    body = client.post("/api/validate").json()
    assert any(f["id"] == "V-31" and f["level"] == "WARN" for f in body["findings"])
    assert body["ok"] is True  # a warning does not block the deploy button
