# ruff: noqa: E501  (Korean messages count as double width)
"""Values the manager hands to VMware VMs instead of the vCenter wizard (design "입력 전달", "템플릿 사용자 지정 화면").

Same keys as bpdeploy/ovf.py reads: categories 1-5 (bp.hostname, bp.ip, ..., bp.slot.<slot>.hostname/ip, bp.opt.*),
bp.site_name (D-30), bp.site_passphrase(+_confirm), and for topologies without wizard slot fields (ha16-max, custom)
bp.node_name + bp.answer_b64 (gzip + base64 answer file, D-22).

The result may hold the site passphrase. It goes only to the hypervisor API; never log or save it.
"""

from __future__ import annotations

import base64
import gzip
from typing import Any

import yaml

from . import catalogs
from .errors import ManagerError
from .project import HypervisorEntry, Project, Server

MODES = ("ovf_properties", "seed_iso", "guestinfo")


def input_mode_for(project: Project, hv: HypervisorEntry) -> str:
    """Input delivery for a VM on this hypervisor. KVM always uses a seed ISO."""
    if hv.kind == "kvm":
        return "seed_iso"
    chosen = project.options.vmware_input
    if hv.kind == "esxi":
        if chosen == "ovf_properties":
            raise ManagerError(
                422, "esxi_ovf_properties", "ESXi 단독에서는 OVF 속성을 VM에 전달할 수 없습니다.",
                "8단계에서 seed ISO 또는 guestinfo를 고르세요.",
            )  # fmt: skip
        return chosen or "seed_iso"
    return chosen or "ovf_properties"


def _csv(values: list[str]) -> str:
    return ",".join(values)


def vmware_properties(project: Project, answer: dict[str, Any], server: Server, mode: str, passphrase: str | None) -> dict[str, str]:
    """Property values for one VM. mode: ovf_properties | guestinfo (a seed ISO carries the answer file instead)."""
    topo = (catalogs.topologies().get("topologies") or {}).get(project.topology or "", {}) or {}
    site = answer["site"]
    c = project.common
    # An add-node server (template set) has no wizard fields in the OVA: it gets the grown answer file instead.
    wizard = not server.template and (project.topology == "single" or bool(topo.get("wizard_slot_fields")))
    props: dict[str, str] = {}

    def put(key: str, value: Any) -> None:
        if value is None or value == "" or value == []:
            return
        props[key] = str(value)

    put("bp.site_name", site.get("name"))
    put("bp.bp_version", site.get("bp_version"))
    put("bp.timezone", site.get("timezone"))
    put("bp.cluster_cidr", site.get("cluster_cidr"))
    put("bp.public_hostname", site.get("public_hostname"))
    put("bp.search_domain", c.search_domain)
    put("bp.dns", _csv(list(site.get("dns_servers") or [])))
    put("bp.ntp", _csv(list(site.get("ntp_servers") or [])))
    if c.vip:
        put("bp.vip", c.vip.address)
    put("bp.hostname", server.hostname)
    put("bp.ip", server.ip)
    put("bp.prefix", c.prefix)
    put("bp.gateway", c.gateway)
    if wizard:
        if project.topology != "single":
            for s in project.servers:
                put(f"bp.slot.{s.slot}.hostname", s.hostname)
                put(f"bp.slot.{s.slot}.ip", s.ip)
    else:
        put("bp.node_name", server.hostname)
        raw = yaml.safe_dump(answer, sort_keys=False, allow_unicode=True).encode("utf-8")
        put("bp.answer_b64", base64.b64encode(gzip.compress(raw, mtime=0)).decode("ascii"))
    o = project.options
    put("bp.opt.mongo_auth", "true" if o.mongo_auth else "false")
    put("bp.opt.monit", "true" if o.monit else "false")
    put("bp.opt.snmp_source", o.snmp_source)
    if passphrase:
        props["bp.site_passphrase"] = passphrase
        props["bp.site_passphrase_confirm"] = passphrase
    if mode == "guestinfo":
        # the VM has no ovfEnv: bpdeploy/inputs.py finds the deployment option through this marker (D-31)
        topology = project.topology or ""
        slot = server.template or server.slot  # deployment options exist only for catalog slots
        if topology:
            props[f"bp.option.{topology}.{slot}"] = "1"
    return props
