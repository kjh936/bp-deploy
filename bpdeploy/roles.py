"""bpdeploy.roles: per-node infrastructure roles, positions and data roles.

Role names are the keys of catalog/roles.yaml (hyphenated, e.g. config-db). Pair relations come only
from the effective cluster section (model.py); hosts[].roles carries unpaired roles only.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .model import Catalog, SiteModel

# Roles whose position is written to host_vars bp_positions (contract inventory.md section 4).
POSITIONED_ROLES = ("config-db", "reporting-db", "mongo", "redis")


@dataclass
class NodeRoles:
    roles: list[str] = field(default_factory=list)  # catalog order, always starts with "base"
    positions: dict = field(default_factory=dict)  # e.g. {"config-db": "master", "mongo": "member"}
    data_roles: list[str] = field(default_factory=list)  # names from catalog data_paths (mysql, mongo, audio, screens)


def compute_node_roles(model: SiteModel, catalog: Catalog) -> dict[str, NodeRoles]:
    """Return {host name: NodeRoles}. References to unknown hosts are ignored (validate.py reports them)."""
    cl = model.cluster
    assigned: dict[str, dict] = {h.name: {"roles": {"base"}, "positions": {}} for h in model.hosts}

    def give(name: str | None, role: str, position: str | None = None) -> None:
        if name is None or name not in assigned:
            return
        assigned[name]["roles"].add(role)
        if position and role in POSITIONED_ROLES:
            assigned[name]["positions"][role] = position

    give(cl["config_db"]["master"], "config-db", "master")
    give(cl["config_db"]["slave"], "config-db", "slave")
    if cl["reporting_db"]:
        give(cl["reporting_db"]["master"], "reporting-db", "master")
        give(cl["reporting_db"]["slave"], "reporting-db", "slave")
    for name in cl["mongo"]["members"]:
        give(name, "mongo", "member")
    give(cl["mongo"]["arbiter"], "mongo", "arbiter")
    give(cl["redis"]["master"], "redis", "master")
    give(cl["redis"]["replica"], "redis", "replica")
    for name in cl["redis"]["sentinels"]:
        give(name, "sentinel")
    for name in cl["config_servers"]:
        give(name, "config-server")
    for name in cl["web"]:
        give(name, "web")
        if model.mode == "ha" and isinstance(model.site.get("vip"), dict):
            give(name, "vrrp")
    for name in cl["users_auth"]:
        give(name, "users-auth")
    for h in model.hosts:
        for role in h.roles:
            if role in catalog.host_assignable_roles:
                give(h.name, role)
        if model.mode == "single":
            # D-32: single mode is the all-in-one dev host; RTP and screen recording always run on it.
            give(h.name, "rtp")
            give(h.name, "screen")

    # data path name for each role (from catalog data_path), e.g. config-db -> mysql
    path_to_name = {path: name for name, path in catalog.data_paths.items()}
    order = catalog.role_order
    out: dict[str, NodeRoles] = {}
    for h in model.hosts:
        info = assigned[h.name]
        roles = sorted(info["roles"], key=lambda r: order.index(r) if r in order else len(order))
        positions = {r: info["positions"][r] for r in roles if r in info["positions"]}
        data_roles: list[str] = []
        for r in roles:
            dpath = catalog.roles.get(r, {}).get("data_path")
            if not dpath or dpath not in path_to_name:
                continue
            if r == "mongo" and positions.get("mongo") == "arbiter":
                continue  # arbiter holds no data
            name = path_to_name[dpath]
            if name not in data_roles:
                data_roles.append(name)
        out[h.name] = NodeRoles(roles=roles, positions=positions, data_roles=data_roles)
    return out


def role_union(node_roles: dict[str, NodeRoles]) -> set[str]:
    """All roles that appear on at least one host."""
    union: set[str] = set()
    for nr in node_roles.values():
        union.update(nr.roles)
    return union
