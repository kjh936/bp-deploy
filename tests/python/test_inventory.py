"""T-02: golden tests for inventory.yml (per node), group_vars/all.yml and host_vars/<node>.yml.

Regenerate the golden files after an intended change with:  BP_UPDATE_GOLDEN=1 pytest tests/python/test_inventory.py
"""

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest
import yaml

from bpdeploy import derive
from bpdeploy.inventory import build_files, secrets_document, write_inventory
from bpdeploy.model import build_model, load_catalog
from bpdeploy.roles import compute_node_roles
from tests.python.helpers import load_example

GOLDEN = Path(__file__).resolve().parent / "golden"
CATALOG = load_catalog()
FINGERPRINT = "3fa91c0d"  # fixed so that the golden files do not depend on Scrypt
EXAMPLES = ["single", "ha6-lab", "ha10-min"]
CONTRACT_GROUPS = [
    "bp_self",
    "config_db_master",
    "config_db_slave",
    "reporting_db_master",
    "reporting_db_slave",
    "mongo_members",
    "mongo_arbiter",
    "redis_master",
    "redis_replica",
    "sentinels",
    "config_servers",
    "users_auth",
    "web",
    "rtp",
    "screen",
    "elastic",
    "cluster_default",
]


def _names(answer: dict) -> list[str]:
    return [h["name"] for h in answer["hosts"]]


def _render(example: str) -> dict[str, str]:
    """Golden file name (relative to golden/<example>) -> text, for every node."""
    answer = load_example(example)
    out: dict[str, str] = {}
    for node in _names(answer):
        files = build_files(answer, node, CATALOG, fingerprint=FINGERPRINT)
        out[f"inventory.{node}.yml"] = files["inventory.yml"]
        out["group_vars/all.yml"] = files["group_vars/all.yml"]
        out[f"host_vars/{node}.yml"] = files[f"host_vars/{node}.yml"]
    return out


@pytest.mark.parametrize("example", EXAMPLES)
def test_golden(example: str) -> None:
    rendered = _render(example)
    base = GOLDEN / example
    if os.environ.get("BP_UPDATE_GOLDEN"):
        for rel, text in rendered.items():
            target = base / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8", newline="\n")
    for rel, text in rendered.items():
        expected = (base / rel).read_text(encoding="utf-8")
        assert text == expected, f"{example}/{rel} differs from the golden file"
    existing = {str(p.relative_to(base)) for p in base.rglob("*") if p.is_file()}
    assert existing == set(rendered), f"stale golden files: {sorted(existing - set(rendered))}"


@pytest.mark.parametrize("example", EXAMPLES)
def test_inventory_groups_always_defined(example: str) -> None:
    answer = load_example(example)
    node = _names(answer)[0]
    inv = yaml.safe_load(build_files(answer, node, CATALOG, fingerprint=FINGERPRINT)["inventory.yml"])
    children = inv["all"]["children"]
    assert list(children) == CONTRACT_GROUPS
    assert list(children["bp_self"]["hosts"]) == [node]
    assert children["bp_self"]["hosts"][node] == {"ansible_connection": "local"}
    assert list(inv["all"]["hosts"]) == _names(answer)


def test_single_group_membership() -> None:
    answer = load_example("single")
    inv = yaml.safe_load(build_files(answer, "bp-aio", CATALOG, fingerprint=FINGERPRINT)["inventory.yml"])
    ch = inv["all"]["children"]
    full = {
        "bp_self",
        "config_db_master",
        "mongo_members",
        "redis_master",
        "sentinels",
        "config_servers",
        "users_auth",
        "web",
        "rtp",
        "screen",
        "cluster_default",
    }
    for name, group in ch.items():
        assert bool(group["hosts"]) == (name in full), name


def test_single_group_vars_follow_contract() -> None:
    answer = load_example("single")
    gv = yaml.safe_load(build_files(answer, "bp-aio", CATALOG, fingerprint=FINGERPRINT)["group_vars/all.yml"])
    assert gv["bp_config_db"] == {"master": "bp-aio", "slave": None}
    assert gv["bp_reporting_db"] is None
    assert gv["bp_mongo"] == {"replset": "rs0", "members": ["bp-aio"], "arbiter": None}
    assert gv["bp_redis"]["replica"] is None and gv["bp_redis"]["sentinels"] == ["bp-aio"]
    assert gv["bp_sentinel_quorum"] == 1 and gv["bp_vip"] is None
    assert gv["bp_cluster_name"] == "default" and gv["bp_force"] == []


def test_ha_group_vars_follow_contract() -> None:
    answer = load_example("ha6-lab")
    gv = yaml.safe_load(
        build_files(answer, "bp-db1", CATALOG, fingerprint=FINGERPRINT, force=["F80"])["group_vars/all.yml"]
    )
    assert gv["bp_sentinel_quorum"] == 2 and gv["bp_force"] == ["F80"]
    assert gv["bp_controller"] == "bp-db1" and gv["bp_site_fingerprint"] == FINGERPRINT
    assert gv["bp_options"] == {
        "mongo_auth": False,
        "monit": False,
        "snmp_source": None,
        "influxdb": False,
        "sip_alt_port": False,
    }
    assert gv["bp_mongo"]["members"] == ["bp-db2", "bp-db1"]  # order kept: first member runs rs.initiate


def test_host_vars_ha6_lab() -> None:
    answer = load_example("ha6-lab")
    files = build_files(answer, "bp-db1", CATALOG, fingerprint=FINGERPRINT)
    hv = {n: yaml.safe_load(files[f"host_vars/{n}.yml"]) for n in _names(answer)}
    assert hv["bp-db1"]["bp_positions"] == {
        "config-db": "master",
        "reporting-db": "master",
        "mongo": "member",
        "redis": "master",
    }
    assert hv["bp-db1"]["bp_run_dbcreate"] is True and hv["bp-db2"]["bp_run_dbcreate"] is False
    assert hv["bp-db1"]["mariadb_server_id"] == 13 and hv["bp-db2"]["mariadb_server_id"] == 14
    assert hv["bp-app1"]["mariadb_server_id"] is None
    assert hv["bp-app1"]["mongo_priority"] == 0 and hv["bp-db1"]["mongo_priority"] == 1
    assert hv["bp-app1"]["vrrp_priority"] == 150 and hv["bp-app2"]["vrrp_priority"] == 100
    assert hv["bp-db1"]["vrrp_priority"] is None
    assert hv["bp-rtp1"]["bp_roles"] == ["base", "rtp"] and hv["bp-rtp1"]["bp_data_roles"] == ["audio"]
    assert hv["bp-rtp1"]["bp_components"] == ["RTP Processor"]
    assert hv["bp-app1"]["bp_data_roles"] == []  # the arbiter holds no data


def test_roles_follow_catalog_order() -> None:
    answer = load_example("ha10-min")
    roles = compute_node_roles(build_model(answer, CATALOG), CATALOG)
    assert roles["bp-h6"].roles == ["base", "mongo", "sentinel", "config-server", "web", "vrrp", "users-auth"]
    assert roles["bp-h6"].positions == {"mongo": "arbiter"}
    assert roles["bp-h10"].roles == ["base", "elastic", "elastic-sync"]
    assert roles["bp-h9"].data_roles == ["screens"]


def test_no_secret_keys_in_generated_vars() -> None:
    answer = load_example("ha6-lab")
    files = build_files(answer, "bp-db1", CATALOG, fingerprint=FINGERPRINT)
    text = "\n".join(files.values())
    for word in ("password", "bp_secrets", "enc_key", "private_key_pem", "keyfile"):
        assert word not in text


def test_write_inventory_permissions_and_secrets_document(tmp_path: Path) -> None:
    answer = load_example("ha6-lab")
    files = build_files(answer, "bp-db1", CATALOG, fingerprint=FINGERPRINT)
    secrets = derive.derive_secrets(
        derive.derive_master_key("pass-phrase-for-tests", "acme-seoul", n=2**10), "acme-seoul"
    )
    out = tmp_path / "etc"
    write_inventory(out, files, secrets_document(secrets))
    mode = stat.S_IMODE((out / "ansible-secrets.yml").stat().st_mode)
    assert mode == 0o600
    assert stat.S_IMODE((out / "inventory.yml").stat().st_mode) == 0o644
    doc = yaml.safe_load((out / "ansible-secrets.yml").read_text())
    assert list(doc) == ["bp_secrets"]
    assert list(doc["bp_secrets"]) == [
        "mariadb",
        "mongo",
        "redis",
        "users_auth",
        "tls",
        "keepalived",
        "deploy_ssh",
        "elastic",
    ]
    (out / "host_vars" / "bp-gone.yml").write_text("x: 1\n")
    write_inventory(out, files, None)
    assert not (out / "host_vars" / "bp-gone.yml").exists()
