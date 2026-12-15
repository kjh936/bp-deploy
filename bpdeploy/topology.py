"""bpdeploy.topology: catalog topology (+ slot names, IPs) -> answer file.

Used by bp-deploy-client (new, import) and by tests. Pair relations come only from the topology's
`cluster` block (slot names -> host names); hosts carry network data and unpaired roles.

Public API:
    cluster_from_topology(topology, servers, catalog, *, prefix, gateway) -> dict
        one clusters[] entry body: {"topology", "controller", ..., "hosts": [...]} (no name, no site values)
    build_answer(topology, site, servers, catalog, *, prefix, gateway) -> dict        schema v1
    build_answer_v2(site, clusters, catalog) -> dict                                  schema v2
        clusters: [{"name", "topology", "servers", "prefix", "gateway", "public_hostname", "cluster_cidr", "vip"}]

servers: [{"slot": "h1", "name": "bp-h1", "ip": "10.0.6.31"}, ...] (every slot of the topology once).
"""

from __future__ import annotations

from typing import Any

from .errors import EXIT_VALIDATION, BpError
from .model import Catalog
from .ovf import _components_for_slot


def _translate(value: Any, mapping: dict[str, str]) -> Any:
    if isinstance(value, str):
        return mapping.get(value, value)
    if isinstance(value, list):
        return [_translate(v, mapping) for v in value]
    if isinstance(value, dict):
        return {k: _translate(v, mapping) for k, v in value.items()}
    return value


def _topology(catalog: Catalog, name: str) -> dict:
    topo = catalog.topologies.get(name)
    if not isinstance(topo, dict) or not topo.get("slots"):
        known = ", ".join(k for k, v in catalog.topologies.items() if isinstance(v, dict) and v.get("slots"))
        raise BpError(EXIT_VALIDATION, f"토폴로지 '{name}'을(를) 쓸 수 없습니다.", f"사용 가능한 토폴로지: {known}")
    return topo


def cluster_from_topology(
    topology: str, servers: list[dict], catalog: Catalog, *, prefix: int, gateway: str
) -> dict[str, Any]:
    topo = _topology(catalog, topology)
    by_slot = {s["slot"]: s for s in servers}
    missing = [slot for slot in topo["slots"] if slot not in by_slot]
    unknown = [slot for slot in by_slot if slot not in topo["slots"]]
    if missing or unknown:
        raise BpError(
            EXIT_VALIDATION,
            "토폴로지 {}의 슬롯과 입력이 맞지 않습니다. 빠진 슬롯: {}, 모르는 슬롯: {}.".format(
                topology, ", ".join(missing) or "-", ", ".join(unknown) or "-"
            ),
            "슬롯마다 호스트명과 IP를 한 번씩 입력하세요.",
        )
    hosts: list[dict] = []
    for slot_name, slot in topo["slots"].items():
        s = by_slot[slot_name]
        hosts.append(
            {
                "name": s["name"],
                "ip": s["ip"],
                "prefix": prefix,
                "gateway": gateway,
                "roles": list(slot.get("roles") or []),
                "bp_components": _components_for_slot(slot, catalog),
            }
        )
    out: dict[str, Any] = {"topology": topology}
    if topo.get("cluster"):
        mapping = {slot: by_slot[slot]["name"] for slot in topo["slots"]}
        out.update(_translate(topo["cluster"], mapping))
    out["hosts"] = hosts
    return out


def build_answer(
    topology: str, site: dict, servers: list[dict], catalog: Catalog, *, prefix: int, gateway: str
) -> dict[str, Any]:
    """schema v1 answer: the topology's cluster block goes to `cluster` (single has none)."""
    body = cluster_from_topology(topology, servers, catalog, prefix=prefix, gateway=gateway)
    body.pop("topology")
    hosts = body.pop("hosts")
    answer: dict[str, Any] = {"schema_version": 1, "site": dict(site)}
    if body:
        answer["cluster"] = body
    answer["hosts"] = hosts
    return answer


def build_answer_v2(site: dict, clusters: list[dict], catalog: Catalog) -> dict[str, Any]:
    out_clusters: list[dict] = []
    for c in clusters:
        body = cluster_from_topology(
            c["topology"], c["servers"], catalog, prefix=c["prefix"], gateway=c["gateway"]
        )
        entry: dict[str, Any] = {"name": c["name"], "topology": body.pop("topology")}
        if body.get("controller") is not None:
            entry["controller"] = body.pop("controller")
        for key in ("public_hostname", "cluster_cidr", "vip"):
            if c.get(key) is not None:
                entry[key] = c[key]
        entry.update(body)
        out_clusters.append(entry)
    return {"schema_version": 2, "site": dict(site), "clusters": out_clusters}
