# ruff: noqa: E501  (Korean messages count as double width)
"""Render packaging/bp.ovf.j2 from catalog/topologies.yaml (design "골든 이미지 제작", "배포 옵션 = 토폴로지 + 슬롯").

One DeploymentOption is generated per slot of every topology (option id = "<topology>-<slot>").
The slot list is never written by hand: it always comes from the catalog.
Python 3.9 compatible; PyYAML + Jinja2 only.

Usage: python3 tools/render_ovf.py --bp-version 5.x.y --os-release 9.6 --build b03 \
           --disk bp-5.x.y-ol9.6-b03-disk1.vmdk --out bp-5.x.y-ol9.6-b03.ovf
"""

from __future__ import annotations

import argparse
import os
import sys
from typing import Any

import jinja2
import yaml

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import image_naming  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_CATALOG = os.path.join(ROOT, "catalog", "topologies.yaml")
DEFAULT_TEMPLATE = os.path.join(ROOT, "packaging", "bp.ovf.j2")

# Time zone choices of bp.timezone. [추정] short list; the VM accepts any tz database name.
TIMEZONES = ["UTC", "Asia/Seoul", "Asia/Tokyo", "Asia/Shanghai", "Asia/Singapore", "Europe/London",
             "Europe/Berlin", "America/New_York", "America/Chicago", "America/Los_Angeles"]
# vSphere guest OS id. [추정] older ESXi may not know oracleLinux9_64Guest.
DEFAULT_VMW_OS_TYPE = "oracleLinux9_64Guest"
CAT_SERVER = "1. 이 서버"
CAT_COMMON = "2. 공통 네트워크·시간"
CAT_MEMBERS = "3. 클러스터 구성원"
CAT_SECURITY = "4. 보안"
CAT_OPTIONS = "5. 선택 기능"
CAT_ADVANCED = "6. 고급 (자동 배포용)"
SECRET_KEYS = ("bp.site_passphrase", "bp.site_passphrase_confirm")


def load_catalog(path: str = DEFAULT_CATALOG) -> dict[str, Any]:
    with open(path, encoding="utf-8") as fh:
        data = yaml.safe_load(fh)
    if not isinstance(data, dict) or "topologies" not in data or "sizes" not in data:
        raise ValueError(f"topologies.yaml 형식이 올바르지 않습니다: {path}")
    return data


def option_id(topology: str, slot: str) -> str:
    return f"{topology}-{slot}"


def build_options(catalog: dict[str, Any]) -> list[dict[str, Any]]:
    """One option per slot, in catalog order. `custom` has no slots and therefore no option."""
    options: list[dict[str, Any]] = []
    sizes = catalog["sizes"]
    for tname, topo in catalog["topologies"].items():
        for sname, slot in (topo.get("slots") or {}).items():
            size = sizes[slot["size"]]
            disk = size.get("disk_gb", {})
            data_gb = int(disk.get("data", 0) or 0)
            os_gb = int(disk.get("os", 50))
            parts = [f"{size['vcpu']} vCPU", f"{size['memory_gb']}GB", f"OS {os_gb}GB"]
            if data_gb:
                optional = " (선택)" if size.get("data_optional") else ""
                parts.append(f"데이터 디스크 {data_gb}GB{optional}는 배포할 때 추가")
            options.append({
                "id": option_id(tname, sname),
                "topology": tname,
                "slot": sname,
                "label": f"{tname} / {sname}",
                "description": "{}: {} ({})".format(topo.get("label", tname), slot.get("label", sname), ", ".join(parts)),
                "vcpu": int(size["vcpu"]),
                "memory_mb": int(size["memory_gb"]) * 1024,
                "os_gb": os_gb,
                "data_gb": data_gb,
            })
    return options


def _prop(key: str, label: str, description: str, ptype: str = "string", *, value: str = "",
          required: bool = False, password: bool = False, qualifiers: str = "", configurable: bool = True,
          configuration: str = "") -> dict[str, Any]:
    quals = qualifiers
    if required and ptype == "string" and not quals:
        quals = "MinLen(1)"
    return {"key": key, "label": label, "description": description, "type": ptype, "value": value,
            "password": password, "qualifiers": quals, "configurable": configurable, "configuration": configuration}


def build_categories(catalog: dict[str, Any], options: list[dict[str, Any]], *, bp_version: str,
                     timezones: list[str] | None = None) -> list[dict[str, Any]]:
    tz_list = timezones or TIMEZONES
    tz_qual = "ValueMap{{{}}}".format(",".join(f'"{tz}"' for tz in tz_list))
    cat1 = [
        _prop("bp.hostname", "호스트명", "소문자 RFC1123 이름. 범주 3의 이 슬롯 호스트명과 같아야 합니다.", required=True),
        _prop("bp.ip", "관리 IPv4 주소", "범주 3의 이 슬롯 IP와 같아야 합니다.", required=True),
        _prop("bp.prefix", "넷마스크(접두어 길이)", "8~30", "uint8", value="24", qualifiers="MinValue(8) MaxValue(30)"),
        _prop("bp.gateway", "기본 게이트웨이", "관리 IPv4 주소와 같은 서브넷이어야 합니다.", required=True),
    ]
    cat2 = [
        _prop("bp.site_name", "사이트 이름", "모든 VM에 같은 값을 입력합니다. 소문자 RFC1123 이름입니다.", required=True),
        _prop("bp.dns", "DNS 서버", "IPv4 주소, 쉼표로 구분", required=True),
        _prop("bp.search_domain", "검색 도메인", "선택 사항"),
        _prop("bp.ntp", "NTP 서버", "1개 이상, 쉼표로 구분", required=True),
        _prop("bp.timezone", "시간대", "기본 UTC", value="UTC", qualifiers=tz_qual),
        _prop("bp.cluster_cidr", "클러스터 내부 대역", "CIDR (예: 10.10.0.0/24)", required=True),
        _prop("bp.public_hostname", "외부 접속 FQDN", "사용자가 접속하는 이름", required=True),
        _prop("bp.vip", "웹 VIP", "web 슬롯이 2개 이상이면 권장. 없으면 비워 두세요."),
        _prop("bp.bp_version", "BP 버전", "이 이미지의 BP 버전입니다. 응답 파일과 다르면 배포가 멈춥니다.",
              value=bp_version, configurable=False),
    ]
    # Category 3: only topologies with wizard_slot_fields are listed; a key used by several
    # topologies is shown for the union of their options.
    members: dict[str, dict[str, Any]] = {}
    for tname, topo in catalog["topologies"].items():
        if not topo.get("wizard_slot_fields"):
            continue
        ids = [o["id"] for o in options if o["topology"] == tname]
        for sname in (topo.get("slots") or {}):
            for field, label in (("hostname", "호스트명"), ("ip", "IP")):
                key = f"bp.slot.{sname}.{field}"
                if key not in members:
                    members[key] = _prop(key, f"{sname} {label}", "모든 VM에 같은 값을 입력합니다.", required=True)
                    members[key]["_ids"] = []
                members[key]["_ids"].extend(i for i in ids if i not in members[key]["_ids"])
    cat3 = []
    for prop in members.values():
        prop["configuration"] = " ".join(prop.pop("_ids"))
        cat3.append(prop)
    cat4 = [
        _prop("bp.site_passphrase", "사이트 암호문구", "12자 이상. seed ISO로 비밀 파일을 주면 비워도 됩니다. 사이트 문서에 보관하세요.",
              password=True),
        _prop("bp.site_passphrase_confirm", "사이트 암호문구 확인", "같은 값을 한 번 더 입력합니다.", password=True),
    ]
    cat5 = [
        _prop("bp.opt.mongo_auth", "Mongo 인증", "MongoDB 인증 사용", "boolean", value="false"),
        _prop("bp.opt.monit", "monit", "monit 자동 재시작 사용", "boolean", value="false"),
        _prop("bp.opt.snmp_source", "SNMP 허용 출발지", "IP 또는 CIDR. 비우면 SNMP 포트를 열지 않습니다."),
    ]
    cat6 = [
        _prop("bp.answer_b64", "응답 파일(gzip+base64)", "seed ISO가 없을 때만 사용합니다. 배포 관리자가 채웁니다."),
    ]
    # D-31: hidden marker per deployment option; vCenter passes only the chosen configuration's properties.
    for opt in options:
        cat6.append(_prop(f"bp.option.{opt['topology']}.{opt['slot']}", f"배포 옵션 {opt['label']}",
                          "선택한 배포 옵션 표시용 숨김 속성입니다. 바꾸지 마세요.", value="1", configurable=False,
                          configuration=opt["id"]))
    cats = [(CAT_SERVER, cat1), (CAT_COMMON, cat2), (CAT_MEMBERS, cat3), (CAT_SECURITY, cat4),
            (CAT_OPTIONS, cat5), (CAT_ADVANCED, cat6)]
    return [{"name": name, "properties": props} for name, props in cats if props]


def build_context(catalog: dict[str, Any], *, bp_version: str, os_release: str, build: str, disk_file: str,
                  disk_size: int | None = None, vmw_os_type: str = DEFAULT_VMW_OS_TYPE,
                  timezones: list[str] | None = None) -> dict[str, Any]:
    name = image_naming.make_image_name(bp_version, os_release, build)
    options = build_options(catalog)
    if not options:
        raise ValueError("catalog에 슬롯이 하나도 없습니다")
    default = options[0]
    os_gbs = sorted({o["os_gb"] for o in options})
    return {
        "image_name": name.base,
        "bp_version": name.bp_version,
        "os_release": name.os_release,
        "build": name.build,
        "disk_file": disk_file,
        "disk_size": disk_size,
        "disk_gb": os_gbs[-1],
        "vmw_os_type": vmw_os_type,
        "options": options,
        "default_option": default,
        "categories": build_categories(catalog, options, bp_version=name.bp_version, timezones=timezones),
    }


def render(catalog: dict[str, Any], template_path: str = DEFAULT_TEMPLATE, **kwargs: Any) -> str:
    context = build_context(catalog, **kwargs)
    with open(template_path, encoding="utf-8") as fh:
        source = fh.read()
    env = jinja2.Environment(autoescape=True, undefined=jinja2.StrictUndefined, trim_blocks=True,
                             lstrip_blocks=True, keep_trailing_newline=True)
    return env.from_string(source).render(**context)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="catalog/topologies.yaml로 OVF 디스크립터를 만듭니다.")
    image_naming.add_name_arguments(parser)
    parser.add_argument("--disk", required=True, help="OVF가 참조할 vmdk 파일 이름")
    parser.add_argument("--out", required=True, help="출력 .ovf 경로")
    parser.add_argument("--catalog", default=DEFAULT_CATALOG)
    parser.add_argument("--template", default=DEFAULT_TEMPLATE)
    args = parser.parse_args(argv)
    disk_path = os.path.join(os.path.dirname(os.path.abspath(args.out)), args.disk)
    disk_size = os.path.getsize(disk_path) if os.path.isfile(disk_path) else None
    try:
        text = render(load_catalog(args.catalog), args.template, bp_version=args.bp_version,
                      os_release=args.os_release, build=args.build, disk_file=args.disk, disk_size=disk_size)
        with open(args.out, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
    except (ValueError, KeyError, TypeError, OSError, yaml.YAMLError, jinja2.TemplateError) as exc:
        sys.stderr.write(f"OVF를 만들지 못했습니다: {exc}\n다음 할 일: 인자, catalog/topologies.yaml, 출력 경로를 확인하세요.\n")
        return 4
    return 0


if __name__ == "__main__":
    sys.exit(main())
