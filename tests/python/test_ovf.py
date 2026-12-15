"""T-04: ovf.py. Sample VMware ovfEnv XML -> expected answer YAML, plus guestinfo and answer_b64 variants."""

from __future__ import annotations

import base64
import gzip

import pytest
import yaml

from bpdeploy import ovf
from bpdeploy.errors import EXIT_NO_INPUT, EXIT_VALIDATION, BpError
from bpdeploy.model import load_catalog
from bpdeploy.validate import validate_answer, validate_node_identity
from tests.python.helpers import FIXTURES, load_example

OVF_DIR = FIXTURES / "ovf"
CATALOG = load_catalog()


def _xml(name: str) -> str:
    return (OVF_DIR / f"{name}.ovfenv.xml").read_text(encoding="utf-8")


def _expected(name: str) -> dict:
    return yaml.safe_load((OVF_DIR / f"{name}.answer.yaml").read_text(encoding="utf-8"))


@pytest.mark.parametrize("name", ["ha6-lab-db1", "single-aio-full", "legacy-single"])
def test_ovfenv_to_expected_answer(name: str) -> None:
    result = ovf.convert_ovf_env(_xml(name), CATALOG)
    assert result.answer == _expected(name)
    assert result.wizard is True


@pytest.mark.parametrize("name", ["ha6-lab-db1", "single-aio-full", "legacy-single"])
def test_converted_answer_is_valid(name: str) -> None:
    result = ovf.convert_ovf_env(_xml(name), CATALOG)
    assert validate_answer(result.answer, None, CATALOG, node_name=result.node["node_name"]) == []
    assert validate_node_identity(result.node, result.answer) == []


def test_parse_ovf_env_keys_and_empty_values() -> None:
    props = ovf.parse_ovf_env(_xml("ha6-lab-db1"))
    assert props["bp.hostname"] == "bp-db1" and props["bp.slot.db2.ip"] == "10.0.6.12"
    assert "bp.opt.snmp_source" not in props  # empty value dropped
    assert props["bp.ntp"] == "10.0.6.1, 10.0.6.3"


def test_node_identity_and_topology() -> None:
    result = ovf.convert_ovf_env(_xml("ha6-lab-db1"), CATALOG)
    assert result.topology == "ha6-lab"
    assert result.node == {
        "node_name": "bp-db1",
        "hostname": "bp-db1",
        "ip": "10.0.6.11",
        "prefix": 24,
        "gateway": "10.0.6.1",
    }
    full = ovf.convert_ovf_env(_xml("single-aio-full"), CATALOG)
    assert (full.topology, full.slot) == ("single", "aio-full")
    assert ovf.convert_ovf_env(_xml("legacy-single"), CATALOG).slot == "aio"


def test_passphrase_is_returned_but_hidden_from_repr() -> None:
    result = ovf.convert_ovf_env(_xml("ha6-lab-db1"), CATALOG)
    assert result.passphrase == "correct horse battery staple" == result.passphrase_confirm
    assert "battery" not in repr(result)


def test_guestinfo_properties_give_the_same_answer() -> None:
    props = ovf.parse_ovf_env(_xml("ha6-lab-db1"))
    assert ovf.convert_properties(props, CATALOG).answer == _expected("ha6-lab-db1")


def test_slot_names_decide_the_topology_and_match_examples() -> None:
    """ha10-min wizard slots expand to the same cluster and hosts as examples/answer-ha10-min.yaml."""
    example = load_example("ha10-min")
    props = {
        "bp.hostname": "bp-h3",
        "bp.ip": "10.0.8.11",
        "bp.prefix": "24",
        "bp.gateway": "10.0.8.1",
        "bp.dns": "10.0.8.2",
        "bp.ntp": "10.0.8.1",
        "bp.cluster_cidr": "10.0.8.0/24",
        "bp.public_hostname": "cc-busan.example.com",
        "bp.bp_version": "5.x.y",
    }
    for h in example["hosts"]:
        slot = h["name"].replace("bp-", "")
        props[f"bp.slot.{slot}.hostname"] = h["name"]
        props[f"bp.slot.{slot}.ip"] = h["ip"]
    result = ovf.convert_properties(props, CATALOG)
    assert result.topology == "ha10-min"
    assert result.answer["cluster"] == example["cluster"]
    assert result.answer["hosts"] == example["hosts"]


def test_answer_b64_path() -> None:
    answer = load_example("ha6-lab")
    b64 = base64.b64encode(gzip.compress(yaml.safe_dump(answer).encode())).decode()
    result = ovf.convert_properties({"bp.node_name": "bp-db1", "bp.answer_b64": b64}, CATALOG)
    assert result.answer == answer and result.wizard is False
    assert result.node == {"node_name": "bp-db1"}


def test_node_only_properties_have_no_answer() -> None:
    result = ovf.convert_properties({"bp.node_name": "bp-db1", "bp.ip": "10.0.6.11"}, CATALOG)
    assert result.answer is None and result.node["ip"] == "10.0.6.11"


def test_errors() -> None:
    with pytest.raises(BpError) as bad_b64:
        ovf.convert_properties({"bp.node_name": "x", "bp.answer_b64": "!!notbase64!!"}, CATALOG)
    assert bad_b64.value.code == EXIT_VALIDATION
    props = ovf.parse_ovf_env(_xml("ha6-lab-db1"))
    del props["bp.slot.db2.ip"]
    with pytest.raises(BpError) as missing_slot:
        ovf.convert_properties(props, CATALOG)
    assert missing_slot.value.code == EXIT_NO_INPUT and "bp.slot.db2.ip" in missing_slot.value.message
    del props["bp.slot.db2.hostname"], props["bp.option.ha6-lab.db1"]
    with pytest.raises(BpError) as unknown_topology:
        ovf.convert_properties(props, CATALOG)
    assert unknown_topology.value.code == EXIT_VALIDATION  # slot set no longer matches any topology
    props = ovf.parse_ovf_env(_xml("legacy-single"))
    del props["bp.ntp"]
    with pytest.raises(BpError) as missing:
        ovf.convert_properties(props, CATALOG)
    assert missing.value.code == EXIT_NO_INPUT and "bp.ntp" in missing.value.message
    with pytest.raises(BpError):
        ovf.parse_ovf_env('<!DOCTYPE x [<!ENTITY a "b">]><Environment/>')
    with pytest.raises(BpError):
        ovf.parse_ovf_env("<Environment><unclosed>")


def test_options_from_wizard_category_5() -> None:
    props = ovf.parse_ovf_env(_xml("legacy-single"))
    props.update({"bp.opt.mongo_auth": "true", "bp.opt.snmp_source": "10.0.0.0/24", "bp.option.single.aio-full": "1"})
    answer = ovf.convert_properties(props, CATALOG).answer
    assert answer["options"] == {"influxdb": True, "mongo_auth": True, "snmp_source": "10.0.0.0/24"}
    assert answer["hosts"][0]["roles"] == ["elastic", "elastic-sync"]


def test_site_name_from_property_or_public_hostname() -> None:
    assert ovf.convert_ovf_env(_xml("ha6-lab-db1"), CATALOG).answer["site"]["name"] == "acme-seoul"
    legacy = ovf.convert_ovf_env(_xml("legacy-single"), CATALOG).answer
    assert legacy["site"]["name"] == "cc-dev"  # first label of public_hostname


def test_option_property_decides_topology_and_slot() -> None:
    props = ovf.parse_ovf_env(_xml("ha6-lab-db1"))
    assert ovf.selected_option(props, CATALOG) == ("ha6-lab", "db1")
    # two markers: ambiguous, fall back to the slot key set
    props["bp.option.ha6-lab.app1"] = "1"
    assert ovf.selected_option(props, CATALOG) is None
    result = ovf.convert_properties(props, CATALOG)
    assert result.topology == "ha6-lab"
    assert [f[0] for f in result.findings] == ["WARN"]
    assert "bp.option.ha6-lab.app1" in result.findings[0][3] and "bp.option.ha6-lab.db1" in result.findings[0][3]
    # a marker with value 0 is ignored; bp.topology / bp.slot are no longer read
    single = ovf.parse_ovf_env(_xml("legacy-single"))
    single.update({"bp.option.single.aio-full": "0", "bp.slot": "aio-full", "bp.topology": "ha6-lab"})
    result = ovf.convert_properties(single, CATALOG)
    assert (result.topology, result.slot) == ("single", "aio")
    single["bp.option.single.aio-full"] = "1"
    single["bp.option.single.aio"] = "1"
    amb = ovf.convert_properties(single, CATALOG)
    assert [f[0] for f in amb.findings] == ["ERROR"]
    single["bp.option.single.aio-full"] = "0"
    single["bp.option.single.aio"] = "0"
    single["bp.option.single.nope"] = "1"
    with pytest.raises(BpError) as bad:
        ovf.convert_properties(single, CATALOG)
    assert bad.value.code == EXIT_VALIDATION


def test_aio_full_marker_gives_elastic_and_influxdb() -> None:
    answer = ovf.convert_ovf_env(_xml("single-aio-full"), CATALOG).answer
    assert answer["hosts"][0]["roles"] == ["elastic", "elastic-sync"]
    assert answer["options"] == {"influxdb": True}


def test_rendered_ovf_declares_exactly_the_keys_ovf_py_reads() -> None:
    """Cross test with tools/render_ovf.py (image member): consumed keys == declared keys."""
    import re
    import sys

    from tests.python.helpers import ROOT

    sys.path.insert(0, str(ROOT / "tools"))
    import render_ovf  # type: ignore[import-not-found]

    from bpdeploy.inputs import guestinfo_keys

    text = render_ovf.render(
        render_ovf.load_catalog(), bp_version="5.x.y", os_release="9.6", build="b01", disk_file="d.vmdk"
    )
    declared = set(re.findall(r'ovf:key="([^"]+)"', text))
    consumed = set(guestinfo_keys(CATALOG))
    guestinfo_only = {"bp.node_name"}  # seed-less node identity for add-node, never an OVF property
    assert declared - consumed == set(), f"declared but never read: {sorted(declared - consumed)}"
    assert consumed - declared - guestinfo_only == set(), f"read but not declared: {sorted(consumed - declared)}"
