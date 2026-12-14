"""bpdeploy.ovf: VMware ovfEnv XML / guestinfo.bp.* properties -> answer dict.

Public API:
    parse_ovf_env(xml_text) -> dict[str, str]          oe:key / oe:value pairs of the PropertySection
    convert_properties(props, catalog=None) -> OvfResult
    convert_ovf_env(xml_text, catalog=None) -> OvfResult
    GUESTINFO_FIXED_KEYS                                keys to read with `vmtoolsd info-get guestinfo.<key>`

Two shapes of input (design "입력 전달"):
  1. bp.node_name [+ bp.ip/prefix/gateway] [+ bp.answer_b64]: answer file given as gzip + base64.
  2. Wizard keys (categories 1-5: bp.hostname, bp.ip, ..., bp.slot.<slot>.hostname/ip): the answer is
     synthesised from catalog/topologies.yaml. Topology and slot come from the single hidden property
     `bp.option.<topology>.<slot>` = "1" (D-31); without it they are inferred from the set of slot keys
     (single / aio when there are none). The site name is `bp.site_name` (D-30), else the lowercased
     public_hostname (old OVF).

The passphrase is returned in OvfResult but never shown by repr() and never written anywhere here.
"""

from __future__ import annotations

import base64
import binascii
import gzip
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import Any

import yaml

from .errors import EXIT_NO_INPUT, EXIT_VALIDATION, BpError
from .model import Catalog, load_catalog

# Fallback only when catalog/roles.yaml has no roles.vrrp.default_virtual_router_id (TODO(BP 확인), OI-27)
DEFAULT_VIRTUAL_ROUTER_ID = 51
MAX_ANSWER_BYTES = 8 * 1024 * 1024

GUESTINFO_FIXED_KEYS = (
    "bp.node_name",
    "bp.hostname",
    "bp.ip",
    "bp.prefix",
    "bp.gateway",
    "bp.answer_b64",
    "bp.site_name",
    "bp.dns",
    "bp.search_domain",
    "bp.ntp",
    "bp.timezone",
    "bp.cluster_cidr",
    "bp.public_hostname",
    "bp.vip",
    "bp.bp_version",
    "bp.site_passphrase",
    "bp.site_passphrase_confirm",
    "bp.opt.mongo_auth",
    "bp.opt.monit",
    "bp.opt.snmp_source",
)
_OPTION_KEY = re.compile(r"^bp\.option\.([^.]+)\.([^.]+)$")
_SLOT_KEY = re.compile(r"^bp\.slot\.([^.]+)\.(hostname|ip)$")
_WIZARD_REQUIRED = (
    "bp.hostname",
    "bp.ip",
    "bp.prefix",
    "bp.gateway",
    "bp.dns",
    "bp.ntp",
    "bp.cluster_cidr",
    "bp.public_hostname",
    "bp.bp_version",
)


@dataclass
class OvfResult:
    answer: dict | None  # None when the properties carry no answer (node identity only)
    node: dict  # node_name, hostname, ip, prefix, gateway (only the keys that were given)
    wizard: bool = False  # True when the answer was synthesised from wizard keys
    topology: str | None = None
    slot: str | None = None
    passphrase: str | None = field(default=None, repr=False)
    passphrase_confirm: str | None = field(default=None, repr=False)
    props: dict = field(default_factory=dict, repr=False)  # raw properties (may contain the passphrase)
    # (level, rule_id, path, message, hint) findings raised while converting; the CLI turns them into Findings
    findings: list = field(default_factory=list)


def parse_ovf_env(xml_text: str) -> dict[str, str]:
    """Parse guestinfo.ovfEnv. Empty values are dropped."""
    if "<!ENTITY" in xml_text or "<!DOCTYPE" in xml_text:
        raise BpError(
            EXIT_VALIDATION, "ovfEnv XML에 허용되지 않는 DTD 선언이 있습니다.", "VM의 OVF 속성 전달 상태를 확인하세요."
        )
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        raise BpError(
            EXIT_VALIDATION, "ovfEnv XML을 해석할 수 없습니다.", "vmtoolsd로 읽은 guestinfo.ovfEnv 내용을 확인하세요."
        ) from None
    props: dict[str, str] = {}
    for el in root.iter():
        if el.tag.rsplit("}", 1)[-1] != "Property":
            continue
        key = value = None
        for attr, val in el.attrib.items():
            local = attr.rsplit("}", 1)[-1]
            if local == "key":
                key = val
            elif local == "value":
                value = val
        if key and value is not None and value.strip() != "":
            props[key] = value.strip()
    return props


def _truthy(value: str | None) -> bool:
    return isinstance(value, str) and value.strip().lower() in ("1", "true", "yes", "on")


def _split(value: str) -> list[str]:
    return [p.strip() for p in value.split(",") if p.strip()]


def _int(props: dict, key: str) -> int:
    try:
        return int(props[key])
    except ValueError:
        raise BpError(EXIT_VALIDATION, f"{key} 값이 정수가 아닙니다.", f"{key}를 숫자로 입력하세요(예: 24).") from None


def _decode_answer(b64: str) -> dict:
    try:
        raw = gzip.decompress(base64.b64decode(b64, validate=False))
        if len(raw) > MAX_ANSWER_BYTES:
            raise ValueError("too large")
        data = yaml.safe_load(raw.decode("utf-8"))
    except (binascii.Error, OSError, EOFError, ValueError, yaml.YAMLError):
        raise BpError(
            EXIT_VALIDATION,
            "bp.answer_b64를 풀 수 없습니다(gzip + base64 형식이어야 함).",
            "bp-deploy-client가 만든 사이트 코드를 그대로 다시 붙여 넣으세요.",
        ) from None
    if not isinstance(data, dict):
        raise BpError(
            EXIT_VALIDATION, "bp.answer_b64의 내용이 응답 파일 형식이 아닙니다.", "사이트 코드를 다시 만드세요."
        )
    return data


def _slot_components(slot: dict) -> Any:
    presets = list(slot.get("bp_presets") or [])
    comps = list(slot.get("bp_components") or [])
    if len(presets) == 1 and not comps:
        return f"preset:{presets[0]}"
    return None if presets else comps  # presets plus extra components are expanded by the caller


def _components_for_slot(slot: dict, catalog: Catalog) -> Any:
    simple = _slot_components(slot)
    if simple is not None:
        return simple
    names: list[str] = []
    for preset in slot.get("bp_presets") or []:
        for comp in catalog.expand_preset(preset):
            if comp not in names:
                names.append(comp)
    for comp in slot.get("bp_components") or []:
        if comp not in names:
            names.append(comp)
    return names


def ambiguous_option_findings(props: dict, catalog: Catalog) -> list[tuple[str, str, str, str, str]]:
    """V-01 family findings when more than one `bp.option.*` marker is "1" (vCenter ignored ovf:configuration, OI-33).

    WARN for a topology that can still be inferred from the slot keys; ERROR when the topology has no slot keys
    (single), because aio and aio-full cannot be told apart.
    """
    found = sorted(k for k, v in props.items() if _OPTION_KEY.match(k) and v.strip() == "1")
    if len(found) < 2:
        return []
    names = ", ".join(found)
    slot_names = {m.group(1) for k in props if (m := _SLOT_KEY.match(k))}
    hint = "vCenter가 배포 옵션 선택을 무시했습니다. bp.option.* 속성 중 하나만 1로 두고 나머지는 0으로 지우세요."
    if not slot_names:
        return [
            (
                "ERROR",
                "V-01",
                "bp.option",
                f"배포 옵션 표식이 둘 이상 1입니다({names}). aio와 aio-full을 구분할 수 없습니다.",
                hint,
            )
        ]
    return [
        (
            "WARN",
            "V-01",
            "bp.option",
            f"배포 옵션 표식이 둘 이상 1입니다({names}). 슬롯 키 조합으로 토폴로지를 추정했습니다.",
            hint,
        )
    ]


def selected_option(props: dict, catalog: Catalog) -> tuple[str, str] | None:
    """(topology, slot) when exactly one `bp.option.<topology>.<slot>` property is "1"; else None (D-31)."""
    found = [m.groups() for k, v in props.items() if (m := _OPTION_KEY.match(k)) and v.strip() == "1"]
    if len(found) != 1:
        return None
    topology, slot = found[0]
    topo = catalog.topologies.get(topology)
    if topo is None or slot not in (topo.get("slots") or {}):
        raise BpError(
            EXIT_VALIDATION,
            f"bp.option.{topology}.{slot} 배포 옵션을 알 수 없습니다.",
            "OVF 이미지와 배포 도구의 catalog 버전이 같은지 확인하세요.",
        )
    return topology, slot


def _infer_topology(props: dict, slot_names: set[str], catalog: Catalog) -> str:
    option = selected_option(props, catalog)
    if option:
        return option[0]
    if not slot_names:
        return "single"
    for name, topo in catalog.topologies.items():
        if topo.get("mode") == "ha" and topo.get("wizard_slot_fields") and set(topo.get("slots", {})) == slot_names:
            return name
    raise BpError(
        EXIT_VALIDATION,
        "bp.slot.* 키 조합이 알려진 토폴로지와 맞지 않습니다.",
        "OVF 배포 옵션(토폴로지)을 확인하고 범주 3의 슬롯 값을 모두 입력하세요.",
    )


def _need(props: dict, keys: tuple[str, ...] | list[str]) -> None:
    missing = [k for k in keys if k not in props]
    if missing:
        raise BpError(
            EXIT_NO_INPUT,
            "필수 OVF 속성이 비어 있습니다: " + ", ".join(missing),
            "vCenter 템플릿 사용자 지정 화면에서 해당 값을 입력하세요.",
        )


def _synthesize_answer(props: dict, catalog: Catalog) -> tuple[dict, str, str | None]:
    _need(props, _WIZARD_REQUIRED)
    slots_in: dict[str, dict[str, str]] = {}
    for key, value in props.items():
        m = _SLOT_KEY.match(key)
        if m:
            slots_in.setdefault(m.group(1), {})[m.group(2)] = value
    topology = _infer_topology(props, set(slots_in), catalog)
    topo = catalog.topologies[topology]
    prefix = _int(props, "bp.prefix")
    gateway = props["bp.gateway"]
    public_hostname = props["bp.public_hostname"]
    site: dict[str, Any] = {
        "name": props.get("bp.site_name") or public_hostname.split(".")[0].lower(),
        "mode": topo["mode"],
        "bp_version": props["bp.bp_version"],
        "timezone": props.get("bp.timezone") or "UTC",
        "ntp_servers": _split(props["bp.ntp"]),
        "dns_servers": _split(props["bp.dns"]),
        "cluster_cidr": props["bp.cluster_cidr"],
        "interface": "auto",
        "public_hostname": public_hostname,
    }
    if props.get("bp.search_domain"):
        site["search_domain"] = props["bp.search_domain"]
    if props.get("bp.vip"):
        vrid = catalog.roles.get("vrrp", {}).get("default_virtual_router_id", DEFAULT_VIRTUAL_ROUTER_ID)
        site["vip"] = {"address": props["bp.vip"], "virtual_router_id": vrid}
    answer: dict[str, Any] = {"schema_version": 1, "site": site}
    options: dict[str, Any] = {}
    slot_used: str | None = None
    hosts: list[dict] = []

    if topo["mode"] == "single":
        option = selected_option(props, catalog)
        slot_used = option[1] if option else "aio"
        slot = topo["slots"][slot_used]
        hosts.append(
            {
                "name": props["bp.hostname"],
                "ip": props["bp.ip"],
                "prefix": prefix,
                "gateway": gateway,
                "roles": list(slot.get("roles") or []),
                "bp_components": _components_for_slot(slot, catalog),
            }
        )
        options.update(slot.get("options") or {})
    else:
        slot_to_host: dict[str, str] = {}
        for slot_name, slot in topo["slots"].items():
            vals = slots_in.get(slot_name, {})
            _need(
                {f"bp.slot.{slot_name}.{k}": v for k, v in vals.items()},
                [f"bp.slot.{slot_name}.hostname", f"bp.slot.{slot_name}.ip"],
            )
            slot_to_host[slot_name] = vals["hostname"]
            hosts.append(
                {
                    "name": vals["hostname"],
                    "ip": vals["ip"],
                    "prefix": prefix,
                    "gateway": gateway,
                    "roles": list(slot.get("roles") or []),
                    "bp_components": _components_for_slot(slot, catalog),
                }
            )

        def mapped(value: Any) -> Any:
            if isinstance(value, str):
                return slot_to_host.get(value, value)
            if isinstance(value, list):
                return [mapped(v) for v in value]
            if isinstance(value, dict):
                return {k: mapped(v) for k, v in value.items()}
            return value

        answer["cluster"] = mapped(topo["cluster"])
    answer["hosts"] = hosts
    if "bp.opt.mongo_auth" in props:
        options["mongo_auth"] = _truthy(props["bp.opt.mongo_auth"])
    if "bp.opt.monit" in props:
        options["monit"] = _truthy(props["bp.opt.monit"])
    if props.get("bp.opt.snmp_source"):
        options["snmp_source"] = props["bp.opt.snmp_source"]
    if options:
        answer["options"] = options
    return answer, topology, slot_used


def convert_properties(props: dict[str, str], catalog: Catalog | None = None) -> OvfResult:
    """Properties (from ovfEnv or guestinfo.bp.*) -> answer + node identity + passphrase."""
    cat = catalog if catalog is not None else load_catalog()
    props = {k: v for k, v in props.items() if isinstance(v, str) and v.strip() != ""}
    node: dict[str, Any] = {}
    name = props.get("bp.node_name") or props.get("bp.hostname")
    if name:
        node["node_name"] = name
    if props.get("bp.hostname"):
        node["hostname"] = props["bp.hostname"]
    if props.get("bp.ip"):
        node["ip"] = props["bp.ip"]
    if props.get("bp.prefix"):
        node["prefix"] = _int(props, "bp.prefix")
    if props.get("bp.gateway"):
        node["gateway"] = props["bp.gateway"]
    result = OvfResult(
        answer=None,
        node=node,
        passphrase=props.get("bp.site_passphrase"),
        passphrase_confirm=props.get("bp.site_passphrase_confirm"),
        props=props,
    )
    if props.get("bp.answer_b64"):
        result.answer = _decode_answer(props["bp.answer_b64"])
    elif props.get("bp.hostname"):
        result.answer, result.topology, result.slot = _synthesize_answer(props, cat)
        result.findings = ambiguous_option_findings(props, cat)
        result.wizard = True
    return result


def convert_ovf_env(xml_text: str, catalog: Catalog | None = None) -> OvfResult:
    return convert_properties(parse_ovf_env(xml_text), catalog)
