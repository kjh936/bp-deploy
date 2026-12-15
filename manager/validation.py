"""Adapter to bpdeploy.validate. All validation rules stay in bpdeploy; this file only

1. turns the project into an answer-file dict (build_answer),
2. calls bpdeploy.validate (run_validator) and merges manager-only findings
   (V-26 size, V-31 physical placement, ENV-AVX), which need hypervisor data bpdeploy does not have.
"""

from __future__ import annotations

import json
from typing import Any

from . import catalogs
from .errors import ManagerError
from .project import Project, Server

Finding = dict[str, str]


def finding(fid: str, level: str, path: str, message: str, hint: str = "") -> Finding:
    return {"id": fid, "level": level, "path": path, "message": message, "hint": hint}


def _slot_map(servers: list[Server]) -> dict[str, str]:
    return {s.slot: s.hostname for s in servers}


def _translate(node: Any, mapping: dict[str, str]) -> Any:
    if isinstance(node, dict):
        return {k: _translate(v, mapping) for k, v in node.items()}
    if isinstance(node, list):
        return [_translate(v, mapping) for v in node]
    if isinstance(node, str):
        return mapping.get(node, node)
    return node


def topology_def(project: Project) -> dict[str, Any]:
    return catalogs.topologies().get("topologies", {}).get(project.topology or "", {}) or {}


def _bp_catalog() -> Any:
    from bpdeploy.model import load_catalog

    return load_catalog()


def build_answer(project: Project) -> dict[str, Any]:
    """Project -> answer.yaml dict (docs/design.md answer file schema). No secrets."""
    topo = topology_def(project)
    slots = topo.get("slots") or {}
    single = topo.get("mode") == "single" or project.topology == "single"
    c = project.common
    site: dict[str, Any] = {
        "name": project.site_name,
        "mode": "single" if single else "ha",
        "bp_version": _bp_version(project),
        "timezone": c.timezone,
        "ntp_servers": c.ntp,
        "dns_servers": c.dns,
        "cluster_cidr": c.cluster_cidr,
        "interface": "auto",
        "public_hostname": c.public_hostname,
    }
    if c.domain:
        site["domain"] = c.domain
    if c.vip:
        site["vip"] = {"address": c.vip.address, "virtual_router_id": c.vip.virtual_router_id}
    hosts = []
    for s in project.servers:
        sd = slots.get(s.template or s.slot) or {}
        spec = list(sd.get("bp_components") or []) + [f"preset:{p}" for p in sd.get("bp_presets") or []]
        try:
            from bpdeploy.model import expand_components
        except ImportError:
            raise ValidatorUnavailable() from None
        comps, _unknown = expand_components(spec, _bp_catalog())  # same semantics as bpdeploy
        hosts.append({
            "name": s.hostname, "ip": s.ip, "prefix": c.prefix, "gateway": c.gateway,
            "roles": list(sd.get("roles") or []), "bp_components": comps,
        })  # fmt: skip
    answer: dict[str, Any] = {"schema_version": 1, "site": site, "hosts": hosts}
    if not single and topo.get("cluster"):
        answer["cluster"] = _translate(topo["cluster"], _slot_map(project.servers))
    return answer


def _bp_version(project: Project) -> str:
    """Read the BP version from the image file name (bp-<ver>-ol<os>-b<build>.<ext>)."""
    if not project.image or not project.image.path:
        return ""
    name = project.image.path.replace("\\", "/").rsplit("/", 1)[-1]
    if name.startswith("bp-") and "-ol" in name:
        return name[3 : name.index("-ol")]
    return ""


class ValidatorUnavailable(ManagerError):
    def __init__(self) -> None:
        super().__init__(
            500, "validator_unavailable", "검증 모듈을 불러오지 못했습니다.", "배포 관리자를 다시 설치하세요."
        )


def run_validator(
    answer: dict[str, Any], secrets_input: dict[str, Any] | None = None, site_fingerprint: str | None = None
) -> dict[str, Any]:
    """Call bpdeploy.validate. Returns the exit-codes.md section 5 dict."""
    try:
        from bpdeploy import validate as v
    except ImportError:
        raise ValidatorUnavailable() from None
    validate_answer = getattr(v, "validate_answer", None)
    to_json = getattr(v, "findings_to_json", None)
    if validate_answer is None or to_json is None:
        raise ValidatorUnavailable()
    findings = validate_answer(answer, secrets_input=secrets_input, catalog=None)
    out = to_json(findings, site_fingerprint=site_fingerprint)
    return json.loads(out) if isinstance(out, str) else dict(out)


def compute_fingerprint(state: Any, answer: dict[str, Any]) -> str | None:
    """site_fingerprint(answer, master_key) when passphrase and site name are set, else None."""
    master = state.master_key()
    if master is None:
        return None
    from bpdeploy import derive

    return derive.site_fingerprint(answer, master)


def merge(result: dict[str, Any], extra: list[Finding]) -> dict[str, Any]:
    merged = dict(result)
    merged["findings"] = list(result.get("findings", [])) + extra
    merged["errors"] = sum(1 for f in merged["findings"] if f["level"] == "ERROR")
    merged["warnings"] = sum(1 for f in merged["findings"] if f["level"] == "WARN")
    merged["ok"] = merged["errors"] == 0
    merged.setdefault("schema_version", 1)
    return merged


# ---- manager-only checks -------------------------------------------------------------------


def check_sizes(project: Project) -> list[Finding]:
    """V-26: vCPU, memory or data disk smaller than the slot's catalog size."""
    topo = topology_def(project)
    sizes = catalogs.topologies().get("sizes") or {}
    out: list[Finding] = []
    for i, s in enumerate(project.servers):
        size = sizes.get(((topo.get("slots") or {}).get(s.template or s.slot) or {}).get("size", ""))
        if not size:
            continue
        need_disk = (size.get("disk_gb") or {}).get("data", 0)
        for key, have, need, label in (
            ("vcpu", s.vcpu, size.get("vcpu", 0), "vCPU"),
            ("memory_gb", s.memory_gb, size.get("memory_gb", 0), "메모리(GB)"),
            ("data_disk_gb", s.data_disk_gb, need_disk, "데이터 디스크(GB)"),
        ):
            if have < need:
                out.append(finding(
                    "V-26", "WARN", f"servers[{i}].{key}",
                    f"{s.hostname or s.slot}의 {label}가 권장 최소치({need})보다 작습니다({have}).",
                    "운영에서는 최소치 이상으로 늘리세요.",
                ))  # fmt: skip
    return out


def _physical_host(project: Project, s: Server) -> tuple[str, ...] | None:
    entry = next((h for h in project.hypervisors if h.id == s.hypervisor_id), None)
    if entry is None:
        return None
    if entry.kind == "kvm":
        return (entry.id,)
    if s.placement.host:
        return (entry.id, s.placement.host)
    if entry.kind == "esxi":
        return (entry.id,)
    return None  # vCenter with only a cluster: DRS decides


def pair_groups(cluster: dict[str, Any]) -> list[tuple[str, list[str]]]:
    groups: list[tuple[str, list[str]]] = []

    def pair(path: str, *vals: Any) -> None:
        names: list[str] = []
        for v in vals:
            names.extend(v if isinstance(v, list) else [v])
        groups.append((path, [n for n in names if n]))

    for key in ("config_db", "reporting_db"):
        d = cluster.get(key) or {}
        pair(f"cluster.{key}", d.get("master"), d.get("slave"))
    m = cluster.get("mongo") or {}
    pair("cluster.mongo", m.get("members") or [], m.get("arbiter"))
    r = cluster.get("redis") or {}
    pair("cluster.redis", r.get("master"), r.get("replica"))
    pair("cluster.redis.sentinels", r.get("sentinels") or [])
    pair("cluster.web", cluster.get("web") or [])
    return groups


def check_placement(project: Project) -> list[Finding]:
    """V-31: redundant pair members on the same physical host (warning only)."""
    topo = topology_def(project)
    cluster = topo.get("cluster")
    if not cluster or topo.get("mode") == "single":
        return []
    by_slot = {s.slot: s for s in project.servers}
    out: list[Finding] = []
    unknown = False
    for path, slots in pair_groups(cluster):
        seen: dict[tuple[str, ...], str] = {}
        for slot in slots:
            s = by_slot.get(slot)
            if s is None:
                continue
            key = _physical_host(project, s)
            if key is None:
                unknown = True
                continue
            if key in seen and seen[key] != slot:
                a, b = by_slot[seen[key]], s
                out.append(finding(
                    "V-31", "WARN", path,
                    f"이중화 짝 {a.hostname or a.slot}와 {b.hostname or b.slot}가 같은 물리 호스트에 놓입니다.",
                    "호스트 하나가 죽으면 짝이 함께 죽습니다. 다른 호스트에 배치하는 것을 권장합니다.",
                ))  # fmt: skip
            seen.setdefault(key, slot)
    if unknown:
        out.append(finding(
            "V-31", "WARN", "servers",
            "vCenter에서 클러스터만 지정한 VM은 DRS가 호스트를 정하므로 짝의 배치를 검사할 수 없습니다.",
            "호스트를 직접 고르거나 DRS anti-affinity 옵션을 켜세요.",
        ))  # fmt: skip
    return out


def manager_findings(project: Project) -> list[Finding]:
    return check_sizes(project) + check_placement(project)
