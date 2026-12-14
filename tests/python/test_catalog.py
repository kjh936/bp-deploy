"""Stage 0 consistency tests for catalog/*.yaml and examples/*.yaml.

These apply the design's pair rules (V-07, V-09~V-13) to the built-in topologies so a catalog
edit cannot ship a topology that the validator would reject.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
CATALOG = ROOT / "catalog"
EXAMPLES = ROOT / "examples"

EXPECTED_TOPOLOGIES = {"single", "ha6-lab", "ha10-min", "ha16-max", "custom"}
EXPECTED_PRESETS = {"rtp", "sip-app", "web-app", "app", "screen", "all"}


def load(path: Path) -> Any:
    with path.open(encoding="utf-8") as fh:
        return yaml.safe_load(fh)


@pytest.fixture(scope="module")
def roles() -> dict:
    return load(CATALOG / "roles.yaml")


@pytest.fixture(scope="module")
def presets() -> dict:
    return load(CATALOG / "presets.yaml")


@pytest.fixture(scope="module")
def topologies() -> dict:
    return load(CATALOG / "topologies.yaml")


def ha_topologies(topologies: dict) -> list:
    return [(name, t) for name, t in topologies["topologies"].items() if t["mode"] == "ha"]


def test_schema_versions(roles: dict, presets: dict, topologies: dict) -> None:
    for doc in (roles, presets, topologies):
        assert doc["schema_version"] == 1


def test_expected_names(presets: dict, topologies: dict) -> None:
    assert set(topologies["topologies"]) == EXPECTED_TOPOLOGIES
    assert set(presets["presets"]) == EXPECTED_PRESETS
    assert set(topologies["topologies"]["single"]["slots"]) == {"aio", "aio-full"}


def test_preset_includes_exist(presets: dict) -> None:
    for name, preset in presets["presets"].items():
        for inc in preset.get("includes", []):
            assert inc in presets["presets"], f"{name} includes unknown preset {inc}"


def test_firewall_components_exist(roles: dict, presets: dict) -> None:
    known = {c for p in presets["presets"].values() for c in p["components"]}
    for component in roles["firewall"]["by_component"]:
        assert component in known


def test_slots_reference_known_items(roles: dict, presets: dict, topologies: dict) -> None:
    assignable = set(roles["host_assignable_roles"])
    assert assignable <= set(roles["roles"])
    for tname, topo in topologies["topologies"].items():
        for sname, slot in topo["slots"].items():
            where = f"{tname}/{sname}"
            assert slot["size"] in topologies["sizes"], where
            assert set(slot["roles"]) <= assignable, where
            assert set(slot["bp_presets"]) <= set(presets["presets"]), where
            assert slot["label"], where


@pytest.mark.parametrize("name", ["ha6-lab", "ha10-min", "ha16-max"])
def test_ha_cluster_rules(topologies: dict, name: str) -> None:
    topo = topologies["topologies"][name]
    slots = set(topo["slots"])
    c = topo["cluster"]

    refs = [c["controller"], *c["config_servers"], *c["users_auth"], *c["web"]]
    for pair in ("config_db", "reporting_db"):
        refs += [c[pair]["master"], c[pair]["slave"]]
        assert c[pair]["master"] != c[pair]["slave"]  # V-07, V-08
    refs += [*c["mongo"]["members"], c["mongo"]["arbiter"]]
    refs += [c["redis"]["master"], c["redis"]["replica"], *c["redis"]["sentinels"]]
    assert set(refs) <= slots  # V-06

    masters = {c["config_db"]["master"], c["reporting_db"]["master"]}
    slaves = {c["config_db"]["slave"], c["reporting_db"]["slave"]}
    assert not masters & slaves  # V-09

    votes = len(c["mongo"]["members"]) + 1
    assert votes >= 3 and votes % 2 == 1  # V-10
    assert c["mongo"]["arbiter"] not in c["mongo"]["members"]

    assert c["redis"]["master"] != c["redis"]["replica"]  # V-11
    assert len(set(c["redis"]["sentinels"])) == 3

    assert len(c["config_servers"]) % 2 == 1  # V-12
    assert c["config_servers"][0] in c["users_auth"]  # V-13
    assert c["controller"] == c["config_db"]["master"]


def test_ha16_max_has_16_slots(topologies: dict) -> None:
    assert len(topologies["topologies"]["ha16-max"]["slots"]) == 16
    assert len(topologies["topologies"]["ha10-min"]["slots"]) == 10
    assert len(topologies["topologies"]["ha6-lab"]["slots"]) == 6


@pytest.mark.parametrize("name", ["ha6-lab", "ha10-min"])
def test_example_matches_topology(topologies: dict, name: str) -> None:
    answer = load(EXAMPLES / f"answer-{name}.yaml")
    topo = topologies["topologies"][name]

    def host(slot: str) -> str:
        return f"bp-{slot}"

    tc = topo["cluster"]
    ac = answer["cluster"]
    assert ac["controller"] == host(tc["controller"])
    assert ac["config_servers"] == [host(s) for s in tc["config_servers"]]
    assert ac["config_db"] == {k: host(v) for k, v in tc["config_db"].items()}
    assert ac["reporting_db"] == {k: host(v) for k, v in tc["reporting_db"].items()}
    assert ac["mongo"]["arbiter"] == host(tc["mongo"]["arbiter"])
    assert ac["redis"]["master"] == host(tc["redis"]["master"])
    assert ac["users_auth"] == [host(s) for s in tc["users_auth"]]
    assert ac["web"] == [host(s) for s in tc["web"]]
    assert ac["mongo"]["members"] == [host(s) for s in tc["mongo"]["members"]]
    assert ac["redis"]["sentinels"] == [host(s) for s in tc["redis"]["sentinels"]]
    assert {h["name"] for h in answer["hosts"]} == {host(s) for s in topo["slots"]}
    for h in answer["hosts"]:
        slot = topo["slots"][h["name"][len("bp-") :]]
        assert h["roles"] == slot["roles"], h["name"]


def test_example_single_has_no_cluster() -> None:
    answer = load(EXAMPLES / "answer-single.yaml")
    assert answer["site"]["mode"] == "single"
    assert "cluster" not in answer
    assert len(answer["hosts"]) == 1


def test_secrets_example_has_no_values() -> None:
    secrets = load(EXAMPLES / "secrets.input.example.yaml")
    expected = {"mariadb", "mongo", "redis", "users_auth", "tls", "keepalived", "deploy_ssh", "elastic"}
    assert set(secrets) == expected
    plain_ok = {"user", "username", "admin_username", "auth_enabled"}
    for section, values in secrets.items():
        for key, value in values.items():
            if key not in plain_ok:
                assert value == "", f"{section}.{key} must stay empty in the example"
