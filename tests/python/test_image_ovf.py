"""OVF rendering tests (stage 1, image): packaging/bp.ovf.j2 rendered from catalog/topologies.yaml."""

from __future__ import annotations

import copy
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))

import render_ovf  # noqa: E402

NS = {
    "ovf": "http://schemas.dmtf.org/ovf/envelope/1",
    "rasd": "http://schemas.dmtf.org/wbem/wscim/1/cim-schema/2/CIM_ResourceAllocationSettingData",
}
OVF = "{" + NS["ovf"] + "}"
EXPECTED_COUNTS = {"single": 2, "ha6-lab": 6, "ha10-min": 10, "ha16-max": 16}


@pytest.fixture(scope="module")
def catalog() -> dict:
    return render_ovf.load_catalog()


def render(catalog: dict, **kw) -> str:
    args = {
        "bp_version": "5.x.y",
        "os_release": "9.6",
        "build": "b03",
        "disk_file": "bp-disk1.vmdk",
        "disk_size": 12345,
    }
    args.update(kw)
    return render_ovf.render(catalog, **args)


@pytest.fixture(scope="module")
def root(catalog: dict) -> ET.Element:
    return ET.fromstring(render(catalog).encode("utf-8"))


def test_xml_is_well_formed_and_root_is_envelope(root: ET.Element) -> None:
    assert root.tag == OVF + "Envelope"


def test_every_topology_slot_is_a_deployment_option(root: ET.Element, catalog: dict) -> None:
    ids = [c.get(OVF + "id") for c in root.findall("ovf:DeploymentOptionSection/ovf:Configuration", NS)]
    expected = [f"{t}-{s}" for t, topo in catalog["topologies"].items() for s in (topo.get("slots") or {})]
    assert ids == expected
    assert len(ids) == len(set(ids))


def test_option_counts_match_design(root: ET.Element) -> None:
    ids = [c.get(OVF + "id") for c in root.findall("ovf:DeploymentOptionSection/ovf:Configuration", NS)]
    for topology, count in EXPECTED_COUNTS.items():
        assert len([i for i in ids if i.startswith(topology + "-")]) == count


def test_exactly_one_default_option(root: ET.Element) -> None:
    defaults = [
        c for c in root.findall("ovf:DeploymentOptionSection/ovf:Configuration", NS) if c.get(OVF + "default") == "true"
    ]
    assert [d.get(OVF + "id") for d in defaults] == ["single-aio"]


def test_option_description_has_role_and_size(root: ET.Element) -> None:
    by_id = {c.get(OVF + "id"): c for c in root.findall("ovf:DeploymentOptionSection/ovf:Configuration", NS)}
    text = by_id["ha6-lab-db1"].findtext("ovf:Description", namespaces=NS)
    assert "Config DB master" in text
    assert "4 vCPU" in text and "16GB" in text and "300GB" in text


def test_no_slot_list_is_hand_written_in_the_template() -> None:
    template = (ROOT / "packaging" / "bp.ovf.j2").read_text(encoding="utf-8")
    for slot in ("db1", "rtp1", "aio-full", "ha6-lab"):
        assert slot not in template


def test_new_catalog_slot_appears_without_template_change(catalog: dict) -> None:
    changed = copy.deepcopy(catalog)
    changed["topologies"]["ha6-lab"]["slots"]["app9"] = dict(changed["topologies"]["ha6-lab"]["slots"]["app1"])
    root = ET.fromstring(render(changed).encode("utf-8"))
    ids = [c.get(OVF + "id") for c in root.findall("ovf:DeploymentOptionSection/ovf:Configuration", NS)]
    assert "ha6-lab-app9" in ids
    keys = [p.get(OVF + "key") for p in root.iter(OVF + "Property")]
    assert "bp.slot.app9.hostname" in keys and "bp.slot.app9.ip" in keys


def test_hardware_items_per_option(root: ET.Element, catalog: dict) -> None:
    hw = root.find("ovf:VirtualSystem/ovf:VirtualHardwareSection", NS)
    assert hw is not None
    assert hw.get(OVF + "transport") == "com.vmware.guestInfo"
    cpu = {}
    mem = {}
    for item in hw.findall("ovf:Item", NS):
        conf = item.get(OVF + "configuration")
        rtype = item.findtext("rasd:ResourceType", namespaces=NS)
        qty = item.findtext("rasd:VirtualQuantity", namespaces=NS)
        if conf and rtype == "3":
            cpu[conf] = int(qty)
        if conf and rtype == "4":
            mem[conf] = int(qty)
    sizes = catalog["sizes"]
    for tname, topo in catalog["topologies"].items():
        for sname, slot in (topo.get("slots") or {}).items():
            oid = f"{tname}-{sname}"
            assert cpu[oid] == sizes[slot["size"]]["vcpu"]
            assert mem[oid] == sizes[slot["size"]]["memory_gb"] * 1024


def test_one_vmxnet3_nic_on_management_and_one_disk(root: ET.Element) -> None:
    hw = root.find("ovf:VirtualSystem/ovf:VirtualHardwareSection", NS)
    nics = [i for i in hw.findall("ovf:Item", NS) if i.findtext("rasd:ResourceType", namespaces=NS) == "10"]
    disks = [i for i in hw.findall("ovf:Item", NS) if i.findtext("rasd:ResourceType", namespaces=NS) == "17"]
    assert len(nics) == 1 and len(disks) == 1
    assert nics[0].findtext("rasd:ResourceSubType", namespaces=NS) == "VmxNet3"
    assert nics[0].findtext("rasd:Connection", namespaces=NS) == "Management"
    nets = root.findall("ovf:NetworkSection/ovf:Network", NS)
    assert [n.get(OVF + "name") for n in nets] == ["Management"]


def test_disk_reference_and_size(root: ET.Element) -> None:
    file_el = root.find("ovf:References/ovf:File", NS)
    assert file_el.get(OVF + "href") == "bp-disk1.vmdk"
    assert file_el.get(OVF + "size") == "12345"
    disk = root.find("ovf:DiskSection/ovf:Disk", NS)
    assert disk.get(OVF + "capacity") == "50"
    assert "streamOptimized" in disk.get(OVF + "format")


def properties(root: ET.Element) -> list:
    section = root.find("ovf:VirtualSystem/ovf:ProductSection", NS)
    out = []
    category = None
    for child in section:
        if child.tag == OVF + "Category":
            category = child.text
        elif child.tag == OVF + "Property":
            out.append((category, child))
    return out


def test_categories_one_to_five_present_in_order(root: ET.Element) -> None:
    section = root.find("ovf:VirtualSystem/ovf:ProductSection", NS)
    cats = [c.text for c in section.findall("ovf:Category", NS)]
    assert [c.split(".")[0] for c in cats[:5]] == ["1", "2", "3", "4", "5"]


def test_design_properties_exist_in_their_categories(root: ET.Element) -> None:
    by_key = {p.get(OVF + "key"): (cat, p) for cat, p in properties(root)}
    expected = {
        "1.": ["bp.hostname", "bp.ip", "bp.prefix", "bp.gateway"],
        "2.": [
            "bp.site_name",
            "bp.dns",
            "bp.search_domain",
            "bp.ntp",
            "bp.timezone",
            "bp.cluster_cidr",
            "bp.public_hostname",
            "bp.vip",
            "bp.bp_version",
        ],
        "4.": ["bp.site_passphrase", "bp.site_passphrase_confirm"],
        "5.": ["bp.opt.mongo_auth", "bp.opt.monit", "bp.opt.snmp_source"],
    }
    for prefix, keys in expected.items():
        for key in keys:
            assert by_key[key][0].startswith(prefix), key


def test_secret_properties_use_password_true_and_only_they_do(root: ET.Element) -> None:
    secret = {p.get(OVF + "key") for _, p in properties(root) if p.get(OVF + "password") == "true"}
    assert secret == set(render_ovf.SECRET_KEYS)
    for _, p in properties(root):
        if p.get(OVF + "key") in render_ovf.SECRET_KEYS:
            assert p.get(OVF + "value") == ""


def test_prefix_is_uint8_between_8_and_30(root: ET.Element) -> None:
    prop = next(p for _, p in properties(root) if p.get(OVF + "key") == "bp.prefix")
    assert prop.get(OVF + "type") == "uint8"
    assert prop.get(OVF + "qualifiers") == "MinValue(8) MaxValue(30)"


def test_timezone_default_utc_and_choices(root: ET.Element) -> None:
    prop = next(p for _, p in properties(root) if p.get(OVF + "key") == "bp.timezone")
    assert prop.get(OVF + "value") == "UTC"
    assert '"Asia/Seoul"' in prop.get(OVF + "qualifiers")


def test_bp_version_is_read_only_and_matches_image(root: ET.Element) -> None:
    prop = next(p for _, p in properties(root) if p.get(OVF + "key") == "bp.bp_version")
    assert prop.get(OVF + "value") == "5.x.y"
    assert prop.get(OVF + "userConfigurable") == "false"


def test_booleans_default_false(root: ET.Element) -> None:
    for key in ("bp.opt.mongo_auth", "bp.opt.monit"):
        prop = next(p for _, p in properties(root) if p.get(OVF + "key") == key)
        assert prop.get(OVF + "type") == "boolean" and prop.get(OVF + "value") == "false"


def test_category3_only_for_wizard_topologies(root: ET.Element, catalog: dict) -> None:
    keys = {p.get(OVF + "key"): p for cat, p in properties(root) if cat.startswith("3.")}
    expected = set()
    for topo in catalog["topologies"].values():
        if topo.get("wizard_slot_fields"):
            for slot in topo["slots"]:
                expected |= {f"bp.slot.{slot}.hostname", f"bp.slot.{slot}.ip"}
    assert set(keys) == expected
    assert not any(k.startswith("bp.slot.aio") for k in keys)  # single has no category 3
    assert not any(k.startswith("bp.slot.h11") for k in keys)  # ha16-max has no category 3
    conf = keys["bp.slot.db1.hostname"].get(OVF + "configuration").split()
    assert conf == [f"ha6-lab-{s}" for s in catalog["topologies"]["ha6-lab"]["slots"]]


def test_keys_are_unique(root: ET.Element) -> None:
    keys = [p.get(OVF + "key") for _, p in properties(root)]
    assert len(keys) == len(set(keys))


def test_naming_and_product_version(root: ET.Element) -> None:
    system = root.find("ovf:VirtualSystem", NS)
    assert system.findtext("ovf:Name", namespaces=NS) == "bp-5.x.y-ol9.6-b03"
    assert system.findtext("ovf:ProductSection/ovf:Version", namespaces=NS) == "5.x.y"


def test_special_characters_are_escaped(catalog: dict) -> None:
    changed = copy.deepcopy(catalog)
    changed["topologies"]["single"]["slots"]["aio"]["label"] = 'a <b> & "c"'
    root = ET.fromstring(render(changed).encode("utf-8"))
    desc = root.find("ovf:DeploymentOptionSection/ovf:Configuration/ovf:Description", NS).text
    assert 'a <b> & "c"' in desc


def test_cli_writes_file_with_disk_size(tmp_path: Path) -> None:
    disk = tmp_path / "d.vmdk"
    disk.write_bytes(b"x" * 10)
    out = tmp_path / "x.ovf"
    rc = render_ovf.main(
        ["--bp-version", "5.x.y", "--os-release", "9.6", "--build", "3", "--disk", "d.vmdk", "--out", str(out)]
    )
    assert rc == 0
    assert b"\r" not in out.read_bytes()
    root = ET.fromstring(out.read_bytes())
    assert root.find("ovf:References/ovf:File", NS).get(OVF + "size") == "10"
    assert root.find("ovf:VirtualSystem/ovf:Name", NS).text == "bp-5.x.y-ol9.6-b03"


def test_bad_version_is_rejected(catalog: dict) -> None:
    with pytest.raises(ValueError):
        render(catalog, build="x")


def test_site_name_is_required_string_in_category_2(root: ET.Element) -> None:
    cat, prop = next((c, p) for c, p in properties(root) if p.get(OVF + "key") == "bp.site_name")
    assert cat.startswith("2.")
    assert prop.get(OVF + "type") == "string"
    assert prop.get(OVF + "qualifiers") == "MinLen(1)"
    assert prop.get(OVF + "userConfigurable") == "true"
    assert prop.find("ovf:Label", NS).text == "사이트 이름"
    assert "소문자 RFC1123" in prop.find("ovf:Description", NS).text


def test_each_option_has_one_hidden_marker_bound_to_its_configuration(root: ET.Element, catalog: dict) -> None:
    markers = [p for _, p in properties(root) if (p.get(OVF + "key") or "").startswith("bp.option.")]
    expected = {
        f"bp.option.{t}.{s}": f"{t}-{s}" for t, topo in catalog["topologies"].items() for s in (topo.get("slots") or {})
    }
    assert sorted(p.get(OVF + "key") for p in markers) == sorted(expected)
    for prop in markers:
        key = prop.get(OVF + "key")
        assert prop.get(OVF + "type") == "string"
        assert prop.get(OVF + "value") == "1"
        assert prop.get(OVF + "userConfigurable") == "false"
        assert prop.get(OVF + "configuration") == expected[key]
        assert " " not in prop.get(OVF + "configuration")
