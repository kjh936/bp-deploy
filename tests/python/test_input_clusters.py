"""T-17 and schema v2 (clusters[]): model slices, validation across clusters, inventory, per-cluster secrets."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from bpdeploy import derive
from bpdeploy import validate as v
from bpdeploy.cli import prepare_main, validate_main
from bpdeploy.inventory import build_files
from bpdeploy.model import (
    build_model,
    cluster_slices,
    find_node_cluster,
    is_v2,
    load_catalog,
)
from bpdeploy.roles import compute_node_roles
from tests.python.helpers import apply_patch, load_example
from tests.python.test_inputs_cli import no_system, write_seed

CATALOG = load_catalog()
PASSPHRASE = "correct horse battery staple"


def ids(findings: list[v.Finding]) -> set[str]:
    return {f.rule_id for f in findings}


def test_example_is_schema_v2_with_two_clusters() -> None:
    answer = load_example("2clusters")
    assert is_v2(answer) and [n for n, _ in cluster_slices(answer)] == ["c1", "c2"]
    assert v.validate_answer(answer, None, CATALOG) == []


def test_v1_answers_are_one_cluster_named_default() -> None:
    answer = load_example("ha6-lab")
    assert [n for n, _ in cluster_slices(answer)] == ["default"]
    assert find_node_cluster(answer, "bp-db1") == "default" and find_node_cluster(answer, "nope") is None
    assert build_model(answer, CATALOG).cluster_names == ["default"]


def test_model_describes_one_cluster_at_a_time() -> None:
    answer = load_example("2clusters")
    m1, m2 = build_model(answer, CATALOG, "c1"), build_model(answer, CATALOG, "c2")
    assert (m1.cluster_name, m2.cluster_name) == ("c1", "c2") and m1.cluster_names == ["c1", "c2"]
    assert m1.schema_version == 2
    assert {h.name for h in m1.hosts}.isdisjoint({h.name for h in m2.hosts})
    assert m1.cluster["controller"] == "c1-db1" and m2.cluster["controller"] == "c2-db1"
    assert m2.site["public_hostname"] == "cc2.example.com" and m2.site["vip"]["virtual_router_id"] == 52
    assert build_model(answer, CATALOG).cluster_name == "c1"  # default = first cluster


def test_cluster_cidr_falls_back_to_site() -> None:
    answer = load_example("2clusters")
    answer["site"]["cluster_cidr"] = "10.0.6.0/24"
    del answer["clusters"][0]["cluster_cidr"]
    assert build_model(answer, CATALOG, "c1").site["cluster_cidr"] == "10.0.6.0/24"
    assert v.validate_answer(answer, None, CATALOG) == []


def test_paths_point_into_clusters() -> None:
    unknown = apply_patch(load_example("2clusters"), {"clusters[1].colour": "red"})  # unknown key: WARN only
    assert [(f.rule_id, f.level) for f in v.validate_answer(unknown, None, CATALOG)] == [("V-01", "WARN")]
    bad = apply_patch(
        load_example("2clusters"), {"clusters[1].hosts[2].ip": "10.0.9.9", "clusters[1].config_db.slave": "c2-db1"}
    )
    paths = {(f.rule_id, f.path) for f in v.validate_answer(bad, None, CATALOG)}
    assert ("V-04", "clusters[1].hosts[2].ip") in paths
    assert ("V-07", "clusters[1].config_db.slave") in paths
    assert not [p for p in paths if p[1].startswith("clusters[0]")]


def test_v2_shape_errors() -> None:
    answer = load_example("2clusters")
    assert ids(v.validate_answer({**answer, "clusters": []}, None, CATALOG)) == {"V-01"}
    assert "V-01" in ids(v.validate_answer({**answer, "hosts": []}, None, CATALOG))
    assert "V-01" in ids(v.validate_answer(apply_patch(answer, {"site.mode": "single"}), None, CATALOG))
    assert "V-01" in ids(v.validate_answer(apply_patch(answer, {"clusters[0].name": "C_1"}), None, CATALOG))
    assert "V-01" in ids(v.validate_answer(apply_patch(answer, {"clusters[0]": "x"}), None, CATALOG))


def test_v05_node_must_be_in_some_cluster() -> None:
    answer = load_example("2clusters")
    assert not v.validate_answer(answer, None, CATALOG, node_name="c2-rtp1")
    assert ids(v.validate_answer(answer, None, CATALOG, node_name="nope")) == {"V-05"}


def test_v28_applies_per_cluster_in_v2() -> None:
    answer = apply_patch(load_example("2clusters"), {"clusters[0].hosts[4].roles": ["rtp"]})
    answer["clusters"][0]["hosts"] += [
        {"name": f"c1-x{i}", "ip": f"10.0.6.{60 + i}", "prefix": 24, "gateway": "10.0.6.1", "roles": ["rtp"]}
        for i in range(6)
    ]
    got = [f for f in v.validate_answer(answer, None, CATALOG) if f.rule_id == "V-28"]
    assert got and all(f.path == "clusters[0].hosts" and f.level == "WARN" for f in got)


def test_v29_v30_independent_findings() -> None:
    base = load_example("2clusters")
    both = apply_patch(base, {"clusters[1].vip.virtual_router_id": 51, "clusters[1].hosts[0].ip": "10.0.6.11"})
    got = {(f.rule_id, f.path) for f in v.validate_answer(both, None, CATALOG) if f.rule_id.startswith("V-29")}
    assert ("V-29", "clusters[1].vip.virtual_router_id") in got and ("V-29", "clusters[1].hosts[0].ip") in got
    same_host = apply_patch(base, {"clusters[1].hosts[0].name": "c1-app1", "clusters[1].hosts[0].ip": "10.0.6.11"})
    assert "V-30" in ids(v.validate_answer(same_host, None, CATALOG))
    assert "V-29" not in ids(v.validate_answer(same_host, None, CATALOG))


def test_v29_vip_equal_to_other_cluster_host() -> None:
    answer = apply_patch(load_example("2clusters"), {"clusters[1].vip.address": "10.0.6.11"})
    assert "V-29" in ids(v.validate_answer(answer, None, CATALOG))


def test_secrets_rules_run_once_for_all_clusters() -> None:
    answer = load_example("2clusters")
    findings = v.validate_answer(answer, {}, CATALOG)  # empty secrets file -> same keys missing in both clusters
    paths = [f.path for f in findings if f.rule_id == "V-17"]
    assert paths and len(paths) == len(set(paths))


# ---------------------------------------------------------------- inventory and secrets (T-17)


def test_inventory_is_scoped_to_the_node_cluster() -> None:
    answer = load_example("2clusters")
    files = build_files(answer, "c2-db1", CATALOG, fingerprint="3fa91c0d")
    inv = yaml.safe_load(files["inventory.yml"])["all"]
    assert set(inv["children"]["cluster_c2"]["hosts"]) == {h["name"] for h in answer["clusters"][1]["hosts"]}
    assert "cluster_c1" not in inv["children"]
    assert list(inv["children"]["bp_self"]["hosts"]) == ["c2-db1"]
    assert list(inv["children"]["config_db_master"]["hosts"]) == ["c2-db1"]
    gv = yaml.safe_load(files["group_vars/all.yml"])
    assert gv["bp_schema_version"] == 2 and gv["bp_cluster_name"] == "c2"
    assert gv["bp_public_hostname"] == "cc2.example.com" and gv["bp_cluster_cidr"] == "10.0.7.0/24"
    assert gv["bp_vip"] == {"address": "10.0.7.100", "virtual_router_id": 52}
    assert {h["name"] for h in gv["bp_hosts"]} == {h["name"] for h in answer["clusters"][1]["hosts"]}
    assert gv["bp_controller"] == "c2-db1" and gv["bp_mongo"]["arbiter"] == "c2-app1"
    assert not [k for k in files if k.startswith("host_vars/c1-")]
    assert yaml.safe_load(files["host_vars/c2-db1.yml"])["bp_run_dbcreate"] is True


def test_vrrp_and_server_ids_follow_the_own_cluster() -> None:
    answer = load_example("2clusters")
    roles = compute_node_roles(build_model(answer, CATALOG, "c2"), CATALOG)
    assert "vrrp" in roles["c2-app1"].roles and "vrrp" in roles["c2-app2"].roles
    files = build_files(answer, "c2-app2", CATALOG, fingerprint="3fa91c0d")
    assert yaml.safe_load(files["host_vars/c2-app2.yml"])["vrrp_priority"] == 100


def test_t17_cluster_secrets_differ_and_v1_is_unchanged() -> None:
    master = derive.derive_master_key(PASSPHRASE, "acme-seoul", n=2**10)
    c1 = derive.derive_secrets(master, "acme-seoul", cluster="c1")
    c2 = derive.derive_secrets(master, "acme-seoul", cluster="c2")
    v1 = derive.derive_secrets(master, "acme-seoul")
    for section, key in (
        ("mariadb", "root_password"),
        ("mariadb", "super_password"),
        ("mongo", "password"),
        ("mongo", "keyfile_b64"),
        ("redis", "password"),
        ("users_auth", "enc_key"),
        ("keepalived", "auth_pass"),
    ):
        assert len({c1[section][key], c2[section][key], v1[section][key]}) == 3, (section, key)
    assert c1["deploy_ssh"]["public_key"] != c2["deploy_ssh"]["public_key"]
    assert derive.derive_secrets(master, "acme-seoul", cluster="c1") == c1  # deterministic


def seed_with_passphrase(tmp_path: Path, node: str, answer: dict) -> Path:
    seed = write_seed(tmp_path / f"seed-{node}", answer=answer, meta_hostname=node)
    (seed / "site-passphrase").write_text(PASSPHRASE + "\n")
    return seed


def test_prepare_derives_cluster_secrets_and_same_fingerprint(tmp_path: Path) -> None:
    answer = load_example("2clusters")
    out = {}
    for node in ("c1-db1", "c2-db1"):
        etc = tmp_path / node
        seed = seed_with_passphrase(tmp_path, node, answer)
        assert prepare_main(["--seed-dir", str(seed), "--etc-dir", str(etc), "--retries", "1"], runner=no_system) == 0
        out[node] = (
            yaml.safe_load((etc / "ansible-secrets.yml").read_text())["bp_secrets"],
            yaml.safe_load((etc / "group_vars" / "all.yml").read_text()),
        )
        assert (etc / "ansible-secrets.yml").stat().st_mode & 0o777 == 0o600
    (s1, g1), (s2, g2) = out["c1-db1"], out["c2-db1"]
    assert g1["bp_site_fingerprint"] == g2["bp_site_fingerprint"]  # one site, one answer file
    assert (g1["bp_cluster_name"], g2["bp_cluster_name"]) == ("c1", "c2")
    master = derive.derive_master_key(PASSPHRASE, "acme-seoul")
    assert s1["mariadb"]["super_password"] == derive.derive_value(master, "acme-seoul", "mariadb.super", cluster="c1")
    assert s2["mariadb"]["super_password"] == derive.derive_value(master, "acme-seoul", "mariadb.super", cluster="c2")
    assert s1["mariadb"]["super_password"] != s2["mariadb"]["super_password"]
    assert s1["deploy_ssh"]["private_key"] != s2["deploy_ssh"]["private_key"]


def test_prepare_v2_unknown_node_is_v05(tmp_path: Path) -> None:
    seed = seed_with_passphrase(tmp_path, "ghost", load_example("2clusters"))
    argv = ["--seed-dir", str(seed), "--etc-dir", str(tmp_path / "etc"), "--retries", "1"]
    assert prepare_main(argv, runner=no_system) == 2


def test_bp_validate_accepts_both_examples(capsys: pytest.CaptureFixture) -> None:
    root = Path(__file__).resolve().parents[2] / "examples"
    assert validate_main([str(root / "answer-2clusters.yaml"), str(root / "answer-ha16-max.yaml")]) == 0
    assert "오류 0건" in capsys.readouterr().out


def test_ha16_max_matches_the_catalog_topology() -> None:
    answer = load_example("ha16-max")
    topo = CATALOG.topologies["ha16-max"]
    assert len(answer["hosts"]) == len(topo["slots"]) == 16
    model = build_model(answer, CATALOG)
    roles = compute_node_roles(model, CATALOG)
    assert [n for n, nr in roles.items() if "rtp" in nr.roles] == [h["name"] for h in answer["hosts"][:6]]
    assert model.cluster["config_servers"] == ["bp-h7", "bp-h9", "bp-h10"]
    assert model.cluster["redis"]["sentinels"] == ["bp-h14", "bp-h15", "bp-h16"]
    assert v.validate_answer(answer, None, CATALOG) == []
