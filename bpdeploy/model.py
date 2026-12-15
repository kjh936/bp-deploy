"""bpdeploy.model: answer file loading, catalog loading, preset and cluster expansion.

Public API (used by the deploy manager too):
    load_answer(path) -> dict
    load_secrets_input(path) -> dict
    load_catalog(root=None) -> Catalog
    build_model(answer, catalog=None) -> SiteModel   (tolerant: never raises on malformed input)
    expand_components(spec, catalog) -> (names, unknown_presets)

The model is tolerant on purpose: validate.py reports problems, so building the model from a
broken answer must not raise.
"""

from __future__ import annotations

import functools
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from .errors import EXIT_NO_INPUT, EXIT_VALIDATION, BpError

SUPPORTED_SCHEMA_VERSIONS = (1, 2)  # 2 = clusters[] (design "확장")
DEFAULT_CLUSTER_NAME = "default"
CLUSTER_NAME_RE = r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?$"
# keys of a clusters[] entry that are copied into the v1-style `cluster` section
CLUSTER_SECTION_KEYS = (
    "controller",
    "config_servers",
    "config_db",
    "reporting_db",
    "mongo",
    "redis",
    "users_auth",
    "web",
)
# keys of a clusters[] entry that override the same `site` key (cluster_cidr falls back to site.cluster_cidr)
CLUSTER_SITE_KEYS = ("public_hostname", "cluster_cidr", "vip")
PRESET_PREFIX = "preset:"
DEFAULT_MONGO_REPLSET = "rs0"
DEFAULT_REDIS_MASTER_NAME = "mymaster"
OPTION_KEYS = ("mongo_auth", "monit", "snmp_source", "influxdb", "sip_alt_port")


def repo_root() -> Path:
    """Directory that holds catalog/ (BP_DEPLOY_ROOT, else the parent of the bpdeploy package)."""
    env = os.environ.get("BP_DEPLOY_ROOT")
    if env:
        return Path(env)
    return Path(__file__).resolve().parents[1]


# --------------------------------------------------------------------------------------
# YAML loading
# --------------------------------------------------------------------------------------


def _yaml_error_text(exc: yaml.YAMLError) -> str:
    mark = getattr(exc, "problem_mark", None)
    where = f" (줄 {mark.line + 1}, 칸 {mark.column + 1})" if mark is not None else ""
    return f"YAML 구문 오류{where}"  # never echo file content: it may hold secrets


def parse_yaml_text(text: str, what: str) -> Any:
    try:
        return yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise BpError(
            EXIT_VALIDATION,
            f"{what}을(를) 읽을 수 없습니다. {_yaml_error_text(exc)}.",
            "들여쓰기와 따옴표를 확인한 뒤 다시 실행하세요.",
        ) from None


def _read_mapping(path: Any, what: str) -> dict:
    p = Path(path)
    try:
        text = p.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        raise BpError(EXIT_NO_INPUT, f"{what} 파일이 없습니다: {p}", "파일 경로를 확인하세요.") from None
    except OSError as exc:
        raise BpError(
            EXIT_NO_INPUT, f"{what} 파일을 읽지 못했습니다: {p} ({exc.__class__.__name__})", "권한과 경로를 확인하세요."
        ) from None
    data = parse_yaml_text(text, what)
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise BpError(
            EXIT_VALIDATION, f"{what}의 최상위가 매핑(키: 값)이 아닙니다.", "예시 파일(examples/)과 형식을 비교하세요."
        )
    return data


def load_answer(path: Any) -> dict:
    """Read an answer file (answer.yaml) into a dict. Raises BpError(2/3) on read or syntax errors."""
    return _read_mapping(path, "응답 파일")


def load_secrets_input(path: Any) -> dict:
    """Read secrets.input.yaml into a dict. Never echoes content in errors."""
    return _read_mapping(path, "비밀 파일")


# --------------------------------------------------------------------------------------
# Catalog
# --------------------------------------------------------------------------------------


@dataclass
class Catalog:
    root: Path
    roles_doc: dict
    presets_doc: dict
    topologies_doc: dict

    @property
    def roles(self) -> dict:
        return self.roles_doc.get("roles", {})

    @property
    def role_order(self) -> list[str]:
        return list(self.roles.keys())

    @property
    def presets(self) -> dict:
        return self.presets_doc.get("presets", {})

    @property
    def topologies(self) -> dict:
        return self.topologies_doc.get("topologies", {})

    @property
    def sizes(self) -> dict:
        return self.topologies_doc.get("sizes", {})

    @property
    def host_assignable_roles(self) -> list[str]:
        return list(self.roles_doc.get("host_assignable_roles", []))

    @property
    def data_paths(self) -> dict:
        return dict(self.roles_doc.get("data_paths", {}))

    def role_is_paired(self, role: str) -> bool:
        return bool(self.roles.get(role, {}).get("paired", False))

    def sentinel_quorum(self, mode: str) -> int:
        quorum = self.roles.get("sentinel", {}).get("quorum", {})
        return int(quorum.get(mode, 1 if mode == "single" else 2))

    def has_preset(self, name: str) -> bool:
        return name in self.presets

    def expand_preset(self, name: str, _seen: tuple[str, ...] = ()) -> list[str]:
        """Component names of a preset: included presets first, then its own list. Raises KeyError."""
        if name not in self.presets:
            raise KeyError(name)
        if name in _seen:
            return []
        preset = self.presets[name] or {}
        out: list[str] = []
        for inc in preset.get("includes", []) or []:
            for comp in self.expand_preset(inc, _seen + (name,)):
                if comp not in out:
                    out.append(comp)
        for comp in preset.get("components", []) or []:
            if comp not in out:
                out.append(comp)
        return out


def _load_catalog_cached_impl(root_str: str) -> Catalog:
    root = Path(root_str)
    cdir = root / "catalog"
    docs = {}
    for key, fname in (("roles", "roles.yaml"), ("presets", "presets.yaml"), ("topologies", "topologies.yaml")):
        fpath = cdir / fname
        try:
            with fpath.open(encoding="utf-8") as fh:
                docs[key] = yaml.safe_load(fh) or {}
        except (OSError, yaml.YAMLError) as exc:
            raise BpError(
                EXIT_NO_INPUT,
                f"카탈로그 파일을 읽지 못했습니다: {fpath} ({exc.__class__.__name__})",
                "이미지의 /opt/bp-deploy/catalog 또는 저장소의 catalog/ 경로를 확인하세요.",
            ) from None
    return Catalog(root, docs["roles"], docs["presets"], docs["topologies"])


_load_catalog_cached = functools.lru_cache(maxsize=8)(_load_catalog_cached_impl)


def load_catalog(root: Any = None) -> Catalog:
    """Load catalog/roles.yaml, presets.yaml, topologies.yaml under root (default: repo root). Read-only, cached."""
    base = Path(root) if root is not None else repo_root()
    return _load_catalog_cached(str(base.resolve()))


def expand_components(spec: Any, catalog: Catalog) -> tuple[list[str], list[str]]:
    """Expand `hosts[].bp_components` (list of names or "preset:<name>") to component names.

    Returns (names, unknown_preset_names). Non-string items are ignored (validate.py reports them).
    """
    names: list[str] = []
    unknown: list[str] = []

    def add_preset(pname: str) -> None:
        try:
            comps = catalog.expand_preset(pname)
        except KeyError:
            unknown.append(pname)
            return
        for c in comps:
            if c not in names:
                names.append(c)

    if spec is None:
        return names, unknown
    items = [spec] if isinstance(spec, str) else (spec if isinstance(spec, list) else [])
    for item in items:
        if not isinstance(item, str):
            continue
        if item.startswith(PRESET_PREFIX):
            add_preset(item[len(PRESET_PREFIX) :])
        elif item not in names:
            names.append(item)
    return names, unknown


# --------------------------------------------------------------------------------------
# Model
# --------------------------------------------------------------------------------------


@dataclass
class Host:
    name: str
    ip: str
    prefix: int | None
    gateway: str
    roles: list[str]
    bp_components: Any
    volumes: list[dict]
    index: int  # 1-based position in hosts[]


@dataclass
class SiteModel:
    schema_version: int | None
    site: dict
    mode: str
    hosts: list[Host]
    cluster: dict  # effective cluster (single: synthesised), plain dicts and lists
    options: dict
    cluster_name: str = DEFAULT_CLUSTER_NAME
    cluster_names: list = field(default_factory=list)  # every cluster of the answer file (v1: ["default"])
    host_by_name: dict = field(default_factory=dict)

    def host(self, name: str) -> Host | None:
        return self.host_by_name.get(name)


def _names(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [v for v in value if isinstance(v, str)]
    return []


def _str_or_none(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _pair(value: Any, first: str, second: str) -> dict | None:
    if not isinstance(value, dict):
        return None
    return {first: _str_or_none(value.get(first)), second: _str_or_none(value.get(second))}


def effective_cluster(answer: dict, host_names: list[str], mode: str) -> dict:
    """Normalised cluster section. single mode: every role on the one host (design: 개발기 1대 올인원)."""
    if mode == "single":
        h = host_names[0] if host_names else None
        one = [h] if h else []
        return {
            "controller": h,
            "config_servers": list(one),
            "config_db": {"master": h, "slave": None},
            "reporting_db": None,
            "mongo": {"replset": DEFAULT_MONGO_REPLSET, "members": list(one), "arbiter": None},
            "redis": {"master_name": DEFAULT_REDIS_MASTER_NAME, "master": h, "replica": None, "sentinels": list(one)},
            "users_auth": list(one),
            "users_auth_explicit": False,
            "web": list(one),
        }
    raw = answer.get("cluster")
    cl = raw if isinstance(raw, dict) else {}
    config_db = _pair(cl.get("config_db"), "master", "slave") or {"master": None, "slave": None}
    reporting = _pair(cl.get("reporting_db"), "master", "slave")
    mongo_raw = cl.get("mongo") if isinstance(cl.get("mongo"), dict) else {}
    redis_raw = cl.get("redis") if isinstance(cl.get("redis"), dict) else {}
    config_servers = _names(cl.get("config_servers"))
    explicit_ua = "users_auth" in cl and cl.get("users_auth") is not None
    users_auth = _names(cl.get("users_auth")) if explicit_ua else list(config_servers)
    return {
        "controller": _str_or_none(cl.get("controller")) or config_db["master"],
        "config_servers": config_servers,
        "config_db": config_db,
        "reporting_db": reporting,
        "mongo": {
            "replset": _str_or_none(mongo_raw.get("replset")) or DEFAULT_MONGO_REPLSET,
            "members": _names(mongo_raw.get("members")),
            "arbiter": _str_or_none(mongo_raw.get("arbiter")),
        },
        "redis": {
            "master_name": _str_or_none(redis_raw.get("master_name")) or DEFAULT_REDIS_MASTER_NAME,
            "master": _str_or_none(redis_raw.get("master")),
            "replica": _str_or_none(redis_raw.get("replica")),
            "sentinels": _names(redis_raw.get("sentinels")),
        },
        "users_auth": users_auth,
        "users_auth_explicit": explicit_ua,
        "web": _names(cl.get("web")),
    }


def is_v2(answer: Any) -> bool:
    """True for a schema v2 answer (clusters[] instead of cluster)."""
    return (
        isinstance(answer, dict)
        and answer.get("schema_version") == 2
        and not isinstance(answer.get("schema_version"), bool)
    )


def answer_clusters(answer: dict) -> list[dict]:
    """The dict entries of clusters[] (schema v2). Empty for v1 or a malformed value."""
    raw = answer.get("clusters") if is_v2(answer) else None
    return [c for c in raw if isinstance(c, dict)] if isinstance(raw, list) else []


def cluster_label(cluster: dict, index: int) -> str:
    """clusters[].name, or c<N> when the name is missing (validate.py reports the missing name)."""
    name = cluster.get("name")
    return name if isinstance(name, str) and name else f"c{index + 1}"


def cluster_slice(answer: dict, cluster: dict) -> dict:
    """One clusters[] entry -> a v1-style answer (site, cluster, hosts) so every v1 rule and builder is reused.

    site.public_hostname, site.cluster_cidr and site.vip are overridden by the cluster's own values;
    cluster_cidr, public_hostname and vip fall back to the site values when the cluster has none.
    """
    site = dict(answer.get("site")) if isinstance(answer.get("site"), dict) else {}
    for key in CLUSTER_SITE_KEYS:
        if cluster.get(key) is not None:
            site[key] = cluster[key]
    out: dict[str, Any] = {
        "schema_version": 1,
        "site": site,
        "cluster": {k: cluster[k] for k in CLUSTER_SECTION_KEYS if k in cluster},
        "hosts": cluster.get("hosts") if isinstance(cluster.get("hosts"), list) else [],
    }
    if "options" in answer:
        out["options"] = answer["options"]
    return out


def cluster_slices(answer: dict) -> list[tuple[str, dict]]:
    """[(cluster name, v1-style answer)] for every cluster. v1 answers give [("default", answer)]."""
    if not is_v2(answer):
        return [(DEFAULT_CLUSTER_NAME, answer)]
    return [(cluster_label(c, i), cluster_slice(answer, c)) for i, c in enumerate(answer_clusters(answer))]


def find_node_cluster(answer: dict, node_name: str | None) -> str | None:
    """Name of the cluster that lists node_name in hosts[] (v1: "default"). None when not found."""
    if node_name is None:
        return None
    for name, sl in cluster_slices(answer):
        hosts = sl.get("hosts")
        if isinstance(hosts, list) and any(isinstance(h, dict) and h.get("name") == node_name for h in hosts):
            return name
    return None


def build_model(answer: dict, catalog: Catalog | None = None, cluster: str | None = None) -> SiteModel:
    """Answer dict -> SiteModel. Tolerant: skips malformed hosts, never raises.

    schema v2: the model describes ONE cluster (`cluster` = its name, default the first). Every VM only
    configures its own cluster; the other clusters are independent (own Config DB, Mongo, Redis).
    """
    sv = answer.get("schema_version")
    sv = sv if isinstance(sv, int) and not isinstance(sv, bool) else None
    names = [DEFAULT_CLUSTER_NAME]
    chosen = DEFAULT_CLUSTER_NAME
    if is_v2(answer):
        slices = cluster_slices(answer)
        names = [n for n, _ in slices] or [DEFAULT_CLUSTER_NAME]
        pick = next(((n, sl) for n, sl in slices if n == cluster), None) or (slices[0] if slices else None)
        if pick is not None:
            chosen, answer = pick
        else:
            answer = {"schema_version": 1, "site": answer.get("site"), "hosts": []}
    model = _build_model_v1(answer)
    model.schema_version = sv
    model.cluster_name = chosen
    model.cluster_names = names
    return model


def _build_model_v1(answer: dict) -> SiteModel:
    site = answer.get("site") if isinstance(answer.get("site"), dict) else {}
    raw_hosts = answer.get("hosts") if isinstance(answer.get("hosts"), list) else []
    hosts: list[Host] = []
    for idx, h in enumerate(raw_hosts, start=1):
        if not isinstance(h, dict) or not isinstance(h.get("name"), str):
            continue
        prefix = h.get("prefix")
        vols = h.get("volumes")
        hosts.append(
            Host(
                name=h["name"],
                ip=str(h.get("ip")) if h.get("ip") is not None else "",
                prefix=prefix if isinstance(prefix, int) and not isinstance(prefix, bool) else None,
                gateway=str(h.get("gateway")) if h.get("gateway") is not None else "",
                roles=[r for r in (h.get("roles") or []) if isinstance(r, str)]
                if isinstance(h.get("roles"), list)
                else [],
                bp_components=h.get("bp_components"),
                volumes=[v for v in vols if isinstance(v, dict)] if isinstance(vols, list) else [],
                index=idx,
            )
        )
    mode = site.get("mode") if site.get("mode") in ("single", "ha") else ("ha" if "cluster" in answer else "single")
    names = [h.name for h in hosts]
    opts_raw = answer.get("options") if isinstance(answer.get("options"), dict) else {}
    options = {k: opts_raw[k] for k in OPTION_KEYS if k in opts_raw}
    sv = answer.get("schema_version")
    model = SiteModel(
        schema_version=sv if isinstance(sv, int) and not isinstance(sv, bool) else None,
        site=site,
        mode=mode,
        hosts=hosts,
        cluster=effective_cluster(answer, names, mode),
        options=options,
    )
    model.host_by_name = {h.name: h for h in hosts}
    return model
