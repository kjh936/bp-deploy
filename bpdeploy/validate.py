"""bpdeploy.validate: validation rules V-01..V-26 (design.md "검증 규칙") and ENV-AVX.

Public API:
    validate_answer(answer, secrets_input=None, catalog=None, *, node_name=None,
                    installed_bp_version=None, passphrase_mode=False) -> list[Finding]
    findings_to_json(findings, site_fingerprint=None) -> dict      (exit-codes.md section 5)
    format_findings(findings) -> list[str]                         (human readable lines)
    has_errors(findings) -> bool
    validate_passphrase(passphrase, confirm) -> list[Finding]       V-24
    validate_node_network(node, answer) -> list[Finding]            V-04 (node identity vs hosts[])
    validate_node_identity(node, answer) -> list[Finding]           V-25 (wizard input)
    validate_resources(actual, size_key, catalog=None) -> list[Finding]   V-26
    validate_fingerprints(fingerprints, answers=None) -> list[Finding]    V-23 (J00)
    check_avx(cpuinfo_text) -> list[Finding]                        ENV-AVX

Stage 3 (design "확장"):
    validate_answer handles schema v1 and v2 (clusters[]); a v2 answer is checked cluster by cluster
    (every v1 rule on a v1-style slice, paths rewritten to clusters[i].*) plus V-28..V-30 across clusters.
    validate_add_node(answer, targets, catalog=None, *, current, controller, pending) -> list[Finding]   V-27
    validate_placement(answer, placement, catalog=None) -> list[Finding]  V-31 (placement = {host: physical host})
    V-32 lives in bpdeploy/release.py (needs cluster-release.json).

All rules run to the end and findings are returned together.
Findings never contain secret values: only key names.
"""

from __future__ import annotations

import copy
import dataclasses
import ipaddress
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from .derive import empty_secrets
from .model import (
    CLUSTER_NAME_RE,
    CLUSTER_SECTION_KEYS,
    CLUSTER_SITE_KEYS,
    PRESET_PREFIX,
    SUPPORTED_SCHEMA_VERSIONS,
    Catalog,
    build_model,
    cluster_slice,
    cluster_slices,
    expand_components,
    find_node_cluster,
    is_v2,
    load_catalog,
)
from .roles import compute_node_roles, role_union

ERROR = "ERROR"
WARN = "WARN"

IMPLEMENTED_RULES = tuple(f"V-{n:02d}" for n in range(1, 33))
SKIPPED_RULES: tuple[str, ...] = ()
# V-28: largest cluster verified by the guide ("솔루션 확장": RTP 6 + DB 2 + other 8 = 16 hosts)
MAX_CLUSTER_HOSTS = 16
MAX_CLUSTER_RTP = 6

HOSTNAME_RE = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")
_LABEL_RE = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?$")
_TZ_RE = re.compile(r"^[A-Za-z0-9_+\-]+(/[A-Za-z0-9_+\-]+)*$")
_PRIVATE_KEY_RE = re.compile(r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----")
_CERT_RE = re.compile(r"-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----", re.S)

# V-18 scope: single-line secret values written into cfg files. PEM, keyfile_b64 and SSH keys are excluded.
PLAIN_SECRET_KEYS = (
    ("mariadb", "root_password"),
    ("mariadb", "super_password"),
    ("mariadb", "readerwriter_password"),
    ("mariadb", "replicator_password"),
    ("mongo", "user"),
    ("mongo", "password"),
    ("redis", "username"),
    ("redis", "password"),
    ("redis", "admin_username"),
    ("redis", "admin_password"),
    ("users_auth", "enc_key"),
    ("keepalived", "auth_pass"),
    ("elastic", "elastic_sync_password"),
)
ENC_KEY_MAX = 81
# lowercase RFC 1123 label; same rule as manager/project.py SITE_NAME_RE (copied, not imported)
SITE_NAME_RE = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")


@dataclass(frozen=True)
class Finding:
    rule_id: str
    level: str
    path: str
    message: str
    hint: str
    node: str | None = None

    @property
    def id(self) -> str:
        return self.rule_id

    @property
    def field(self) -> str:
        return self.path

    def to_dict(self) -> dict:
        return {"id": self.rule_id, "level": self.level, "path": self.path, "message": self.message, "hint": self.hint}


class _Ctx:
    def __init__(self) -> None:
        self.findings: list[Finding] = []

    def error(self, rule: str, path: str, message: str, hint: str, node: str | None = None) -> None:
        self.findings.append(Finding(rule, ERROR, path, message, hint, node))

    def warn(self, rule: str, path: str, message: str, hint: str, node: str | None = None) -> None:
        self.findings.append(Finding(rule, WARN, path, message, hint, node))


# --------------------------------------------------------------------------------------
# Small helpers
# --------------------------------------------------------------------------------------


def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _ipv4(v: Any) -> ipaddress.IPv4Address | None:
    if not isinstance(v, str):
        return None
    try:
        return ipaddress.IPv4Address(v)
    except ValueError:
        return None


def _is_hostname_or_ip(v: Any) -> bool:
    if not isinstance(v, str) or not v:
        return False
    try:
        ipaddress.ip_address(v)
        return True
    except ValueError:
        pass
    return len(v) <= 253 and all(_LABEL_RE.match(lab) for lab in v.split("."))


def _is_fqdn(v: Any) -> bool:
    if not isinstance(v, str) or len(v) > 253:
        return False
    labels = v.split(".")
    return len(labels) >= 2 and all(_LABEL_RE.match(lab) for lab in labels)


def _is_tz(v: Any) -> bool:
    if not isinstance(v, str) or not _TZ_RE.match(v):
        return False
    try:
        import zoneinfo

        available = zoneinfo.available_timezones()
    except Exception:  # noqa: BLE001 - no tz database on this machine (e.g. Windows without tzdata)
        return True
    return v in available or not available


def _network(v: Any) -> ipaddress.IPv4Network | None:
    if not isinstance(v, str):
        return None
    try:
        return ipaddress.IPv4Network(v, strict=False)
    except ValueError:
        return None


def _host_net(h: dict) -> ipaddress.IPv4Network | None:
    ip = _ipv4(h.get("ip"))
    prefix = h.get("prefix")
    if ip is None or not _is_int(prefix) or not 0 <= prefix <= 32:
        return None
    return ipaddress.IPv4Interface(f"{ip}/{prefix}").network


# --------------------------------------------------------------------------------------
# Answer file rules
# --------------------------------------------------------------------------------------


def validate_answer(
    answer: Any,
    secrets_input: dict | None = None,
    catalog: Catalog | None = None,
    *,
    node_name: str | None = None,
    installed_bp_version: str | None = None,
    passphrase_mode: bool = False,
) -> list[Finding]:
    """Run V-01..V-22 on an answer dict (and secrets input when given).

    node_name: the VM's node identity (enables V-05).
    installed_bp_version: output of `rpm -q servicepattern-core` (enables V-21).
    passphrase_mode: secrets will be derived from a site passphrase (V-17 exempts derivable keys).
    Secrets rules (V-17..V-20) run only when secrets_input is given or passphrase_mode is true.
    """
    cat = catalog if catalog is not None else load_catalog()
    ctx = _Ctx()
    if not isinstance(answer, dict):
        ctx.error("V-01", "$", "응답 파일 최상위가 매핑이 아닙니다.", "examples/ 의 예시 파일 형식을 따르세요.")
        return ctx.findings

    if not _v01_version(ctx, answer):
        return ctx.findings

    if is_v2(answer):
        return _validate_v2(answer, secrets_input, cat, node_name, installed_bp_version, passphrase_mode)

    model = build_model(answer, cat)
    _v01_shape(ctx, answer, cat)
    _v02(ctx, answer)
    _v03(ctx, answer)
    _v04(ctx, answer)
    if node_name is not None:
        _v05(ctx, answer, node_name)
    if model.mode == "ha" and isinstance(answer.get("cluster"), dict):
        _cluster_rules(ctx, answer, model, cat)
    _v22(ctx, answer, cat)
    _v28(ctx, model, cat)
    if installed_bp_version is not None:
        _v21(ctx, answer, installed_bp_version)
    if secrets_input is not None or passphrase_mode:
        _secrets_rules(ctx, answer, model, cat, secrets_input if secrets_input is not None else {}, passphrase_mode)
    return ctx.findings


def _v01_version(ctx: _Ctx, answer: dict) -> bool:
    sv = answer.get("schema_version")
    if not _is_int(sv) or sv not in SUPPORTED_SCHEMA_VERSIONS:
        shown = sv if _is_int(sv) else "없음"
        ctx.error(
            "V-01",
            "schema_version",
            "schema_version({})을 이 도구가 지원하지 않습니다. 지원: {}.".format(
                shown, ", ".join(str(v) for v in SUPPORTED_SCHEMA_VERSIONS)
            ),
            "응답 파일 첫 줄을 'schema_version: 1' 또는 2(clusters[])로 쓰거나 도구를 새 버전으로 바꾸세요.",
        )
        return False
    return True


def _v01_shape(ctx: _Ctx, answer: dict, cat: Catalog) -> None:
    """Required fields and formats from the design field table. Reported as V-01 (schema)."""
    hint_example = "examples/ 의 예시 파일과 비교해 고치세요."
    site = answer.get("site")
    if not isinstance(site, dict):
        ctx.error("V-01", "site", "site 섹션이 없습니다.", hint_example)
        site = {}
    mode = site.get("mode")
    if mode not in ("single", "ha"):
        ctx.error(
            "V-01", "site.mode", "site.mode는 single 또는 ha여야 합니다.", "site.mode를 single 또는 ha로 적으세요."
        )
    for key in ("name", "bp_version"):
        v = site.get(key)
        if not (isinstance(v, (str, int, float)) and not isinstance(v, bool) and str(v).strip()):
            ctx.error(
                "V-01",
                f"site.{key}",
                f"site.{key}가 비어 있거나 문자열이 아닙니다.",
                '값을 문자열로 적으세요(예: "5.x.y").',
            )
    name = site.get("name")
    if isinstance(name, str) and name.strip() and not SITE_NAME_RE.match(name):
        ctx.error(
            "V-01",
            "site.name",
            f"site.name '{name}'이(가) 사이트 이름 규칙(소문자 RFC 1123 레이블)에 맞지 않습니다.",
            "소문자 영문, 숫자, 하이픈만 쓰고 영숫자로 시작하고 끝나며 63자 이하로 적으세요(예: lab-seoul).",
        )
    if not _is_tz(site.get("timezone")):
        ctx.error("V-01", "site.timezone", "site.timezone이 올바른 시간대 이름이 아닙니다.", "예: UTC, Asia/Seoul")
    ntp = site.get("ntp_servers")
    if not isinstance(ntp, list) or not ntp or not all(_is_hostname_or_ip(v) for v in ntp):
        ctx.error(
            "V-01",
            "site.ntp_servers",
            "site.ntp_servers에 IP 또는 호스트명이 1개 이상 필요합니다.",
            "NTP는 필수 전제입니다. 서버를 1개 이상 적으세요.",
        )
    dns = site.get("dns_servers")
    if dns is not None and (not isinstance(dns, list) or not all(_ipv4(v) for v in dns)):
        ctx.error("V-01", "site.dns_servers", "site.dns_servers는 IPv4 목록이어야 합니다.", "예: [10.0.6.2]")
    if _network(site.get("cluster_cidr")) is None:
        ctx.error("V-01", "site.cluster_cidr", "site.cluster_cidr이 CIDR 형식이 아닙니다.", "예: 10.0.6.0/24")
    if not _is_fqdn(site.get("public_hostname")):
        ctx.error("V-01", "site.public_hostname", "site.public_hostname이 FQDN이 아닙니다.", "예: cc.example.com")
    vip = site.get("vip")
    if vip is not None:
        if not isinstance(vip, dict) or _ipv4(vip.get("address")) is None:
            ctx.error("V-01", "site.vip.address", "site.vip.address가 IPv4가 아닙니다.", "예: address: 10.0.6.100")
        elif not _is_int(vip.get("virtual_router_id")) or not 1 <= vip["virtual_router_id"] <= 255:
            ctx.error(
                "V-01",
                "site.vip.virtual_router_id",
                "virtual_router_id는 1~255 정수여야 합니다.",
                "예: virtual_router_id: 51",
            )
    hosts = answer.get("hosts")
    if not isinstance(hosts, list) or not hosts:
        ctx.error("V-01", "hosts", "hosts 목록이 없거나 비어 있습니다.", "서버를 1대 이상 적으세요.")
        hosts = []
    assignable = cat.host_assignable_roles
    for i, h in enumerate(hosts):
        base = f"hosts[{i}]"
        if not isinstance(h, dict):
            ctx.error("V-01", base, "hosts 항목이 매핑이 아닙니다.", hint_example)
            continue
        if _ipv4(h.get("ip")) is None:
            ctx.error("V-01", base + ".ip", "IPv4 주소가 아닙니다.", "예: 10.0.6.21")
        if not _is_int(h.get("prefix")) or not 8 <= h["prefix"] <= 30:
            ctx.error("V-01", base + ".prefix", "prefix는 8~30 정수여야 합니다.", "예: 24")
        if _ipv4(h.get("gateway")) is None:
            ctx.error("V-01", base + ".gateway", "gateway가 IPv4 주소가 아닙니다.", "예: 10.0.6.1")
        roles = h.get("roles", [])
        if roles is None:
            roles = []
        if not isinstance(roles, list):
            ctx.error("V-01", base + ".roles", "roles는 목록이어야 합니다.", "예: roles: [rtp]")
        else:
            for r in roles:
                if r not in assignable:
                    paired = cat.role_is_paired(r) if isinstance(r, str) else False
                    why = "짝이 있는 역할은 cluster 섹션에만 적습니다." if paired else "알 수 없는 역할입니다."
                    ctx.error(
                        "V-01",
                        base + ".roles",
                        f"역할 '{r}'을(를) hosts에 적을 수 없습니다. {why}",
                        "hosts[].roles에는 {} 중에서만 고르세요.".format(", ".join(assignable)),
                    )
        comps = h.get("bp_components")
        if comps is not None and not (
            isinstance(comps, str) or (isinstance(comps, list) and all(isinstance(c, str) for c in comps))
        ):
            ctx.error(
                "V-01",
                base + ".bp_components",
                "bp_components는 컴포넌트 이름 목록 또는 preset:<이름>이어야 합니다.",
                "예: preset:app",
            )
        if isinstance(comps, str) and not comps.startswith(PRESET_PREFIX):
            ctx.error(
                "V-01",
                base + ".bp_components",
                "문자열 형식은 preset:<이름>만 허용됩니다.",
                "목록 [..]으로 쓰거나 preset:<이름>으로 쓰세요.",
            )
        _volumes_shape(ctx, base, h.get("volumes"), cat)
    if mode == "ha" and not isinstance(answer.get("cluster"), dict):
        ctx.error(
            "V-01",
            "cluster",
            "ha 모드에는 cluster 섹션이 필요합니다.",
            "cluster 섹션에 짝 관계를 적으세요(examples/answer-ha6-lab.yaml 참고).",
        )
    if mode == "ha" and isinstance(answer.get("cluster"), dict):
        web = answer["cluster"].get("web")
        if not isinstance(web, list) or not web:
            ctx.error(
                "V-01",
                "cluster.web",
                "cluster.web에 호스트가 1대 이상 필요합니다.",
                "nginx와 웹 서버 3종을 둘 호스트를 적으세요.",
            )
    opts = answer.get("options")
    if opts is not None and not isinstance(opts, dict):
        ctx.error("V-01", "options", "options는 매핑이어야 합니다.", "예: options: {monit: true}")


def _volumes_shape(ctx: _Ctx, base: str, vols: Any, cat: Catalog) -> None:
    if vols is None:
        return
    if not isinstance(vols, list):
        ctx.error(
            "V-01", base + ".volumes", "volumes는 목록이어야 합니다.", "예: volumes: [{path: data, size_gb: 300}]"
        )
        return
    allowed = ["data", *cat.data_paths.keys()]
    for j, v in enumerate(vols):
        p = f"{base}.volumes[{j}]"
        if not isinstance(v, dict) or v.get("path") not in allowed:
            ctx.error(
                "V-01",
                p + ".path",
                "volumes[].path는 {} 중 하나여야 합니다.".format(", ".join(allowed)),
                "경로 이름을 고치세요.",
            )
            continue
        has_dev = isinstance(v.get("device"), str) and v["device"].startswith("/dev/")
        has_size = _is_int(v.get("size_gb")) and v["size_gb"] > 0
        if has_dev == has_size:
            ctx.error(
                "V-01",
                p,
                "volumes 항목은 device(/dev/...) 또는 size_gb 중 하나만 있어야 합니다.",
                "예: {path: data, device: /dev/sdb}",
            )


def _v02(ctx: _Ctx, answer: dict) -> None:
    site = answer.get("site") if isinstance(answer.get("site"), dict) else {}
    hosts = answer.get("hosts") if isinstance(answer.get("hosts"), list) else []
    mode = site.get("mode")
    if mode == "single" and len(hosts) != 1:
        ctx.error(
            "V-02",
            "hosts",
            f"single 모드는 서버가 정확히 1대여야 하는데 {len(hosts)}대입니다.",
            "hosts를 1개로 줄이거나 site.mode를 ha로 바꾸세요.",
        )
    elif mode == "ha" and len(hosts) < 2:
        ctx.error(
            "V-02",
            "hosts",
            f"ha 모드는 서버가 2대 이상이어야 하는데 {len(hosts)}대입니다.",
            "서버를 추가하거나 site.mode를 single로 바꾸세요.",
        )


def _v03(ctx: _Ctx, answer: dict) -> None:
    hosts = answer.get("hosts") if isinstance(answer.get("hosts"), list) else []
    seen: dict[str, int] = {}
    for i, h in enumerate(hosts):
        if not isinstance(h, dict):
            continue
        name = h.get("name")
        path = f"hosts[{i}].name"
        if not isinstance(name, str) or not HOSTNAME_RE.match(name):
            ctx.error(
                "V-03",
                path,
                "호스트명 '%s'이(가) 소문자 RFC1123 형식(63자 이하)이 아닙니다."
                % (name if isinstance(name, str) else "?"),
                "소문자, 숫자, 하이픈만 쓰고 처음과 끝은 영숫자로 하세요.",
            )
            continue
        if name in seen:
            ctx.error(
                "V-03",
                path,
                f"호스트명 '{name}'이(가) hosts[{seen[name]}]와 중복됩니다.",
                "서버마다 다른 이름을 쓰세요.",
            )
        else:
            seen[name] = i


def _v04(ctx: _Ctx, answer: dict) -> None:
    site = answer.get("site") if isinstance(answer.get("site"), dict) else {}
    hosts = answer.get("hosts") if isinstance(answer.get("hosts"), list) else []
    cidr = _network(site.get("cluster_cidr"))
    seen: dict[str, int] = {}
    for i, h in enumerate(hosts):
        if not isinstance(h, dict):
            continue
        ip = _ipv4(h.get("ip"))
        if ip is None:
            continue
        base = f"hosts[{i}]"
        key = str(ip)
        if key in seen:
            ctx.error(
                "V-04",
                base + ".ip",
                f"IP {key}이(가) hosts[{seen[key]}]와 중복됩니다.",
                "서버마다 다른 IP를 쓰세요.",
            )
        else:
            seen[key] = i
        if cidr is not None and ip not in cidr:
            ctx.error(
                "V-04",
                base + ".ip",
                f"IP {ip}이(가) site.cluster_cidr({cidr}) 밖에 있습니다.",
                "cluster_cidr을 넓히거나 IP를 대역 안으로 옮기세요.",
            )
        gw = _ipv4(h.get("gateway"))
        net = _host_net(h)
        if gw is not None and net is not None and gw not in net:
            ctx.error(
                "V-04",
                base + ".gateway",
                f"gateway {gw}이(가) 서버 IP {ip}/{h['prefix']}와 같은 서브넷이 아닙니다.",
                "같은 서브넷의 게이트웨이로 고치세요.",
            )
    vip = site.get("vip")
    if isinstance(vip, dict):
        vip_ip = _ipv4(vip.get("address"))
        if vip_ip is not None:
            if str(vip_ip) in seen:
                ctx.error(
                    "V-04",
                    "site.vip.address",
                    f"VIP {vip_ip}이(가) hosts[{seen[str(vip_ip)]}]의 IP와 같습니다.",
                    "VIP는 서버 IP와 다른 주소여야 합니다.",
                )
            if cidr is not None and vip_ip not in cidr:
                ctx.error(
                    "V-04",
                    "site.vip.address",
                    f"VIP {vip_ip}이(가) site.cluster_cidr({cidr}) 밖에 있습니다.",
                    "VIP를 클러스터 대역 안의 주소로 바꾸세요.",
                )


def _v05(ctx: _Ctx, answer: dict, node_name: str) -> None:
    hosts = answer.get("hosts") if isinstance(answer.get("hosts"), list) else []
    names = [h.get("name") for h in hosts if isinstance(h, dict)]
    if node_name not in names:
        ctx.error(
            "V-05",
            "node_name",
            f"이 VM의 node_name '{node_name}'이(가) 응답 파일 hosts에 없습니다.",
            "VM의 노드 식별값(meta-data local-hostname 또는 OVF bp.node_name)을 hosts[].name 중 하나로 맞추세요.",
        )


def _refs(cl: dict) -> list[tuple[str, Any]]:
    """(path, referenced name) for every host reference in the cluster section."""
    out: list[tuple[str, Any]] = []

    def one(path: str, v: Any) -> None:
        if v is not None:
            out.append((path, v))

    def many(path: str, v: Any) -> None:
        if isinstance(v, list):
            for i, x in enumerate(v):
                out.append((f"{path}[{i}]", x))

    one("cluster.controller", cl.get("controller"))
    many("cluster.config_servers", cl.get("config_servers"))
    for sec in ("config_db", "reporting_db"):
        d = cl.get(sec)
        if isinstance(d, dict):
            one(f"cluster.{sec}.master", d.get("master"))
            one(f"cluster.{sec}.slave", d.get("slave"))
    mongo = cl.get("mongo")
    if isinstance(mongo, dict):
        many("cluster.mongo.members", mongo.get("members"))
        one("cluster.mongo.arbiter", mongo.get("arbiter"))
    redis = cl.get("redis")
    if isinstance(redis, dict):
        one("cluster.redis.master", redis.get("master"))
        one("cluster.redis.replica", redis.get("replica"))
        many("cluster.redis.sentinels", redis.get("sentinels"))
    many("cluster.users_auth", cl.get("users_auth"))
    many("cluster.web", cl.get("web"))
    return out


def _pair_rule(ctx: _Ctx, rule: str, cl: dict, section: str, label: str) -> None:
    d = cl.get(section)
    base = f"cluster.{section}"
    if not isinstance(d, dict):
        ctx.error(
            rule,
            base,
            f"{label}의 master와 slave를 모두 지정해야 합니다.",
            f"{base}에 master와 slave 호스트를 적으세요.",
        )
        return
    master, slave = d.get("master"), d.get("slave")
    if not master:
        ctx.error(rule, base + ".master", f"{label} master가 없습니다.", "master 호스트를 적으세요.")
    if not slave:
        ctx.error(rule, base + ".slave", f"{label} slave가 없습니다.", "slave 호스트를 적으세요.")
    if master and slave and master == slave:
        ctx.error(
            rule,
            base + ".slave",
            f"{label} master와 slave가 같은 호스트({master})입니다.",
            "slave를 다른 호스트로 바꾸세요.",
        )


def _cluster_rules(ctx: _Ctx, answer: dict, model: Any, cat: Catalog) -> None:
    cl = answer["cluster"]
    hosts = answer.get("hosts") if isinstance(answer.get("hosts"), list) else []
    names = {h.get("name") for h in hosts if isinstance(h, dict)}

    # V-06
    for path, ref in _refs(cl):
        if not isinstance(ref, str) or ref not in names:
            shown = ref if isinstance(ref, str) else "?"
            ctx.error(
                "V-06",
                path,
                f"cluster가 참조한 '{shown}'이(가) hosts에 없습니다.",
                "hosts[].name에 있는 이름으로 고치세요.",
            )

    # V-07, V-08
    _pair_rule(ctx, "V-07", cl, "config_db", "Config DB")
    if cl.get("reporting_db") is not None:
        _pair_rule(ctx, "V-08", cl, "reporting_db", "Reporting DB")

    # V-09
    cdb, rdb = cl.get("config_db"), cl.get("reporting_db")
    if isinstance(cdb, dict) and isinstance(rdb, dict):
        for a_pos, b_pos in (("master", "slave"), ("slave", "master")):
            host = cdb.get(a_pos)
            if host and host == rdb.get(b_pos):
                ctx.error(
                    "V-09",
                    f"cluster.reporting_db.{b_pos}",
                    f"{host}이(가) Config DB {a_pos}이면서 Reporting DB {b_pos}입니다. "
                    "MariaDB 인스턴스가 하나라 read_only가 충돌합니다.",
                    "Reporting DB의 master/slave 위치를 Config DB와 같은 방향으로 맞추세요.",
                )

    # V-10
    mongo = cl.get("mongo")
    if not isinstance(mongo, dict):
        ctx.error("V-10", "cluster.mongo", "cluster.mongo 섹션이 없습니다.", "replset, members, arbiter를 적으세요.")
    else:
        members = mongo.get("members") if isinstance(mongo.get("members"), list) else []
        arbiter = mongo.get("arbiter")
        voters = len(members) + (1 if arbiter else 0)
        if len(set(members)) != len(members):
            ctx.error(
                "V-10",
                "cluster.mongo.members",
                "mongo members에 같은 호스트가 중복되어 있습니다.",
                "멤버마다 다른 호스트를 쓰세요.",
            )
        if arbiter and arbiter in members:
            ctx.error(
                "V-10",
                "cluster.mongo.arbiter",
                f"arbiter({arbiter})가 members에도 있습니다.",
                "arbiter는 members에 넣지 마세요.",
            )
        if voters < 3 or voters % 2 == 0:
            ctx.error(
                "V-10",
                "cluster.mongo",
                f"Mongo 투표 멤버가 {voters}개입니다(members + arbiter). 3 이상 홀수여야 합니다.",
                "members 2대 + arbiter 1대처럼 홀수로 맞추세요.",
            )

    # V-11
    redis = cl.get("redis")
    if not isinstance(redis, dict):
        ctx.error(
            "V-11",
            "cluster.redis",
            "cluster.redis 섹션이 없습니다.",
            "master_name, master, replica, sentinels를 적으세요.",
        )
    else:
        master, replica = redis.get("master"), redis.get("replica")
        if not master or not replica:
            ctx.error(
                "V-11",
                "cluster.redis",
                "Redis master와 replica를 모두 지정해야 합니다.",
                "master와 replica를 서로 다른 호스트로 적으세요.",
            )
        elif master == replica:
            ctx.error(
                "V-11",
                "cluster.redis.replica",
                f"Redis master와 replica가 같은 호스트({master})입니다.",
                "replica를 다른 호스트로 바꾸세요.",
            )
        sents = redis.get("sentinels") if isinstance(redis.get("sentinels"), list) else []
        if len(sents) != 3 or len(set(sents)) != 3:
            ctx.error(
                "V-11",
                "cluster.redis.sentinels",
                f"Sentinel은 서로 다른 호스트 3대여야 합니다(현재 {len(sents)}개, 서로 다른 {len(set(sents))}개).",
                "Sentinel 호스트를 3대로 맞추세요.",
            )

    # V-12
    servers = cl.get("config_servers") if isinstance(cl.get("config_servers"), list) else []
    if len(servers) % 2 == 0:
        ctx.error(
            "V-12",
            "cluster.config_servers",
            f"config_servers가 {len(servers)}대입니다. 홀수여야 합니다.",
            "Config Server를 1, 3, 5대 중 하나로 맞추세요.",
        )
    elif len(set(servers)) != len(servers):
        ctx.error(
            "V-12",
            "cluster.config_servers",
            "config_servers에 같은 호스트가 중복되어 있습니다.",
            "서버마다 한 번씩만 적으세요.",
        )

    # V-13, V-14
    ua = model.cluster["users_auth"]
    if servers and servers[0] not in ua:
        ctx.error(
            "V-13",
            "cluster.users_auth",
            f"users_auth에 첫 번째 Config Server({servers[0]})가 없습니다.",
            "users_auth에 config_servers[0]을 넣거나 users_auth를 생략하세요.",
        )
    if model.cluster["users_auth_explicit"]:
        missing = [s for s in servers if s not in ua]
        if missing:
            ctx.warn(
                "V-14",
                "cluster.users_auth",
                "users_auth가 Config Server {}을(를) 포함하지 않습니다.".format(", ".join(missing)),
                "Users Auth RPM은 모든 config 서비스 호스트에 설치하는 것이 가이드입니다.",
            )

    # V-15
    comps_by_host = {h.get("name"): h.get("bp_components") for h in hosts if isinstance(h, dict)}
    roles = compute_node_roles(model, cat)
    for name, nr in roles.items():
        if "rtp" not in nr.roles:
            continue
        others = [r for r in nr.roles if r not in ("base", "rtp")]
        comp_names, _ = expand_components(comps_by_host.get(name), cat)
        extra = [c for c in comp_names if c != "RTP Processor"]
        if others or extra:
            what = ", ".join(others + extra)
            ctx.warn(
                "V-15",
                f"hosts.{name}",
                f"RTP 호스트 {name}에 다른 역할·컴포넌트({what})가 있습니다.",
                "가이드는 RTP 호스트에 다른 활성 컴포넌트를 두지 않도록 권장합니다.",
                node=name,
            )

    # V-16
    web = cl.get("web") if isinstance(cl.get("web"), list) else []
    site = answer.get("site") if isinstance(answer.get("site"), dict) else {}
    if len(web) == 1:
        ctx.warn("V-16", "cluster.web", "ha인데 web이 1대입니다.", "웹 서버를 2대 이상 두면 이중화됩니다.")
    elif len(web) >= 2 and not isinstance(site.get("vip"), dict):
        ctx.warn(
            "V-16",
            "site.vip",
            f"web이 {len(web)}대인데 VIP가 없습니다.",
            "site.vip를 지정하면 웹 접속이 이중화됩니다.",
        )


# --------------------------------------------------------------------------------------
# Stage 3: schema v2 (clusters[]), V-27..V-31
# --------------------------------------------------------------------------------------


def _v28(ctx: _Ctx, model: Any, cat: Catalog) -> None:
    """V-28 (WARN): more than 16 hosts or more than 6 RTP hosts in one cluster (largest verified size)."""
    count = len(model.hosts)
    if count > MAX_CLUSTER_HOSTS:
        ctx.warn(
            "V-28",
            "hosts",
            f"클러스터 하나에 서버가 {count}대입니다. 가이드가 검증한 최대 규모는 {MAX_CLUSTER_HOSTS}대입니다.",
            "클러스터를 나누세요(schema_version 2의 clusters[]). 테넌트 배치는 가이드의 export/import 절차를 따릅니다.",
        )
    rtp = [name for name, nr in compute_node_roles(model, cat).items() if "rtp" in nr.roles]
    if len(rtp) > MAX_CLUSTER_RTP:
        ctx.warn(
            "V-28",
            "hosts",
            f"클러스터 하나에 RTP 서버가 {len(rtp)}대입니다. 가이드가 검증한 최대 규모는 {MAX_CLUSTER_RTP}대입니다.",
            "RTP가 더 필요하면 클러스터를 나누는 것을 검토하세요.",
        )


def _map_v2_path(path: str, index: int, cluster: dict) -> str:
    """Path of a finding on a cluster slice -> the same field in the v2 answer file."""
    base = f"clusters[{index}]"
    if path == "cluster" or path.startswith("cluster."):
        return base + path[len("cluster") :]
    if path == "hosts" or path.startswith(("hosts[", "hosts.")):
        return base + "." + path
    for key in CLUSTER_SITE_KEYS:
        site_path = f"site.{key}"
        if (path == site_path or path.startswith((site_path + ".", site_path + "["))) and cluster.get(key) is not None:
            return base + "." + key + path[len(site_path) :]
    return path


def _unique(findings: list[Finding]) -> list[Finding]:
    seen: set[tuple[str, str, str, str]] = set()
    out: list[Finding] = []
    for f in findings:
        key = (f.rule_id, f.level, f.path, f.message)
        if key not in seen:
            seen.add(key)
            out.append(f)
    return out


def _validate_v2(
    answer: dict,
    secrets_input: dict | None,
    cat: Catalog,
    node_name: str | None,
    installed_bp_version: str | None,
    passphrase_mode: bool,
) -> list[Finding]:
    ctx = _Ctx()
    raw = answer.get("clusters")
    if not isinstance(raw, list) or not raw:
        ctx.error(
            "V-01",
            "clusters",
            "schema_version 2에는 clusters 목록(클러스터 1개 이상)이 필요합니다.",
            "clusters[]에 name, controller, hosts 등을 적으세요(examples/answer-2clusters.yaml 참고).",
        )
        return ctx.findings
    if "cluster" in answer or "hosts" in answer:
        what = "cluster" if "cluster" in answer else "hosts"
        ctx.error(
            "V-01",
            what,
            f"schema_version 2에서는 최상위 {what}를 쓰지 않습니다. 각 clusters[] 항목 안에 적습니다.",
            "짝 관계와 hosts를 clusters[] 항목 안으로 옮기세요.",
        )
    site = answer.get("site") if isinstance(answer.get("site"), dict) else {}
    if site.get("mode") != "ha":
        ctx.error(
            "V-01",
            "site.mode",
            "schema_version 2(clusters[])는 site.mode가 ha여야 합니다.",
            "single은 schema_version 1을 쓰세요.",
        )

    entries: list[tuple[int, dict]] = []
    names: dict[str, int] = {}
    for i, c in enumerate(raw):
        if not isinstance(c, dict):
            ctx.error("V-01", f"clusters[{i}]", "clusters 항목이 매핑이 아닙니다.", "examples/ 의 예시와 비교하세요.")
            continue
        entries.append((i, c))
        name = c.get("name")
        if not isinstance(name, str) or not re.match(CLUSTER_NAME_RE, name) or len(name) > 63:
            ctx.error(
                "V-01",
                f"clusters[{i}].name",
                "클러스터 이름이 소문자 영숫자·하이픈(63자 이하)이 아닙니다.",
                "예: name: c1",
            )
        elif name in names:
            ctx.error(
                "V-29",
                f"clusters[{i}].name",
                f"클러스터 이름 '{name}'이(가) clusters[{names[name]}]와 중복됩니다.",
                "클러스터마다 다른 이름을 쓰세요.",
            )
        else:
            names[name] = i
        extra = [k for k in c if k not in {"name", "topology", "hosts", *CLUSTER_SECTION_KEYS, *CLUSTER_SITE_KEYS}]
        if extra:
            ctx.warn(
                "V-01",
                f"clusters[{i}]",
                "알 수 없는 키가 있습니다(무시됨): {}".format(", ".join(str(k) for k in extra)),
                "철자를 확인하세요.",
            )

    found: list[Finding] = list(ctx.findings)
    slices: list[tuple[int, dict, dict]] = []
    for i, c in entries:
        sl = cluster_slice(answer, c)
        slices.append((i, c, sl))
        sub = validate_answer(
            sl,
            secrets_input,
            cat,
            installed_bp_version=installed_bp_version,
            passphrase_mode=passphrase_mode,
        )
        for f in sub:
            found.append(dataclasses.replace(f, path=_map_v2_path(f.path, i, c)))
    if node_name is not None and not any(
        isinstance(h, dict) and h.get("name") == node_name for _, _, sl in slices for h in sl["hosts"]
    ):
        v05 = _Ctx()
        _v05(v05, {"hosts": [h for _, _, sl in slices for h in sl["hosts"]]}, node_name)
        found += v05.findings
    cross = _Ctx()
    _v29_v30(cross, slices)
    found += cross.findings
    return _unique(found)


def _v29_v30(ctx: _Ctx, slices: list[tuple[int, dict, dict]]) -> None:
    """V-29: names, IPs, VIPs and virtual_router_ids shared by two clusters. V-30: one host in two clusters."""
    owner_name: dict[str, tuple[int, str]] = {}  # host name -> (cluster index, ip)
    owner_ip: dict[str, tuple[int, str]] = {}  # ip -> (cluster index, host name)
    owner_vip: dict[str, int] = {}
    owner_vrid: dict[int, int] = {}
    for i, _c, sl in slices:
        for j, h in enumerate(sl["hosts"]):
            if not isinstance(h, dict):
                continue
            name, ip = h.get("name"), h.get("ip")
            base = f"clusters[{i}].hosts[{j}]"
            if isinstance(name, str) and name in owner_name and owner_name[name][0] != i:
                other, other_ip = owner_name[name]
                if str(ip) == other_ip:
                    ctx.error(
                        "V-30",
                        base + ".name",
                        f"호스트 {name}({ip})이(가) clusters[{other}]와 clusters[{i}] 두 클러스터에 속해 있습니다.",
                        "서버는 클러스터 하나에만 적으세요. 클러스터마다 서버를 따로 배포합니다.",
                    )
                else:
                    ctx.error(
                        "V-29",
                        base + ".name",
                        f"호스트명 {name}이(가) clusters[{other}]에도 있습니다(IP가 다름).",
                        "클러스터 사이에도 호스트명은 겹치면 안 됩니다. 클러스터 이름을 붙이세요(예: c2-db1).",
                    )
            elif isinstance(name, str):
                owner_name.setdefault(name, (i, str(ip)))
            if isinstance(ip, str) and ip in owner_ip and owner_ip[ip][0] != i:
                other, other_name = owner_ip[ip]
                if other_name != name:  # same name and IP is already V-30
                    ctx.error(
                        "V-29",
                        base + ".ip",
                        f"IP {ip}이(가) clusters[{other}]의 {other_name}과(와) 중복됩니다.",
                        "클러스터마다 서로 다른 IP를 쓰세요.",
                    )
            elif isinstance(ip, str):
                owner_ip.setdefault(ip, (i, str(name)))
        vip = sl["site"].get("vip")
        if isinstance(vip, dict):
            addr, vrid = vip.get("address"), vip.get("virtual_router_id")
            if isinstance(addr, str) and addr in owner_vip and owner_vip[addr] != i:
                ctx.error(
                    "V-29",
                    f"clusters[{i}].vip.address",
                    f"VIP {addr}이(가) clusters[{owner_vip[addr]}]와 같습니다.",
                    "클러스터마다 다른 VIP를 쓰세요.",
                )
            elif isinstance(addr, str):
                owner_vip.setdefault(addr, i)
            if _is_int(vrid) and vrid in owner_vrid and owner_vrid[vrid] != i:
                ctx.error(
                    "V-29",
                    f"clusters[{i}].vip.virtual_router_id",
                    f"virtual_router_id {vrid}이(가) clusters[{owner_vrid[vrid]}]와 같습니다.",
                    "같은 네트워크의 VRRP 그룹과 충돌합니다. 클러스터마다 다른 값(1~255)을 쓰세요.",
                )
            elif _is_int(vrid):
                owner_vrid.setdefault(vrid, i)
    # a VIP equal to another cluster's host address
    for i, _c, sl in slices:
        vip = sl["site"].get("vip")
        addr = vip.get("address") if isinstance(vip, dict) else None
        if isinstance(addr, str) and addr in owner_ip and owner_ip[addr][0] != i:
            ctx.error(
                "V-29",
                f"clusters[{i}].vip.address",
                f"VIP {addr}이(가) clusters[{owner_ip[addr][0]}]의 {owner_ip[addr][1]} IP와 같습니다.",
                "VIP는 어떤 서버 IP와도 달라야 합니다.",
            )
    # cluster sections that reference a host of another cluster
    all_names = {n: idx for n, (idx, _ip) in owner_name.items()}
    for i, c, sl in slices:
        own = {h.get("name") for h in sl["hosts"] if isinstance(h, dict)}
        for path, ref in _refs(sl["cluster"]):
            if isinstance(ref, str) and ref not in own and all_names.get(ref, i) != i:
                ctx.error(
                    "V-30",
                    _map_v2_path(path, i, c),
                    f"'{ref}'은(는) clusters[{all_names[ref]}]의 서버인데 clusters[{i}]가 참조합니다.",
                    "클러스터는 자기 hosts의 서버만 참조할 수 있습니다. 클러스터마다 DB, Mongo, Redis가 따로 있습니다.",
                )


def _strip_hosts(answer: dict, names: set[str]) -> dict:
    """Deep copy of an answer without the hosts[] entries called `names` (schema v1 and v2)."""
    out = copy.deepcopy(answer)
    holders = [out] + [c for c in (out.get("clusters") or []) if isinstance(c, dict)]
    for holder in holders:
        hosts = holder.get("hosts")
        if isinstance(hosts, list):
            holder["hosts"] = [h for h in hosts if not (isinstance(h, dict) and h.get("name") in names)]
    return out


def _host_names(answer: dict) -> set[str]:
    holders = [answer] + [c for c in (answer.get("clusters") or []) if isinstance(c, dict)]
    return {
        h["name"]
        for holder in holders
        for h in (holder.get("hosts") if isinstance(holder.get("hosts"), list) else [])
        if isinstance(h, dict) and isinstance(h.get("name"), str)
    }


def validate_add_node(
    answer: Any,
    targets: list[str],
    catalog: Catalog | None = None,
    *,
    current: Any = None,
    controller: str | None = None,
    pending: Sequence[str] = (),
) -> list[Finding]:
    """V-27 (ERROR) for --add-node (design 증설, D-72, D-75).

    * a target may only hold `base` plus the catalog host_assignable_roles (rtp, screen, elastic, ...);
      paired roles, web, vrrp and users-auth cannot be added while running.
    * with `current` (the controller's /etc/bp-deploy/answer.yaml): the target must be a NEW host (not in
      current, unless `pending` lists it: a retry of an unfinished add-node), in the controller's cluster
      (schema v2), and (answer minus targets) must equal (current minus targets): nothing else may change.
    Unknown target names are reported as V-05.
    """
    cat = catalog if catalog is not None else load_catalog()
    ctx = _Ctx()
    if not isinstance(answer, dict):
        return ctx.findings
    allowed = {"base", *cat.host_assignable_roles}
    for name in targets:
        cluster = find_node_cluster(answer, name)
        if cluster is None:
            ctx.error(
                "V-05",
                "add_node",
                f"증설 대상 '{name}'이(가) 응답 파일 hosts에 없습니다.",
                "응답 파일 hosts[]에 새 서버를 먼저 추가하고 bp-validate로 검증하세요.",
                node=name,
            )
            continue
        model = build_model(answer, cat, cluster)
        blocked = [r for r in compute_node_roles(model, cat)[name].roles if r not in allowed]
        if blocked:
            ctx.error(
                "V-27",
                f"hosts.{name}",
                "증설 대상 {}에 증설할 수 없는 역할({})이 있습니다.".format(name, ", ".join(blocked)),
                "DB, Mongo, Redis, Sentinel, Config Server, 웹(VRRP), 인증은 운영 중 증설할 수 없습니다. "
                "RTP처럼 짝이 없는 서버({})만 --add-node로 추가하세요.".format(", ".join(cat.host_assignable_roles)),
                node=name,
            )
        if isinstance(current, dict) and controller:
            home = find_node_cluster(current, controller)
            if home is not None and home != cluster:
                ctx.error(
                    "V-27",
                    f"hosts.{name}",
                    f"증설 대상 {name}은(는) 클러스터 '{cluster}'에 있지만 이 컨트롤러는 클러스터 '{home}'의 것입니다.",
                    "증설은 컨트롤러가 속한 클러스터의 컨트롤러에서만 실행하세요.",
                    node=name,
                )
    if isinstance(current, dict):
        existing = _host_names(current)
        for name in targets:
            if name in existing and name not in pending:
                ctx.error(
                    "V-27",
                    f"hosts.{name}",
                    f"증설 대상 {name}은(는) 이미 현재 응답 파일(answer.yaml)에 있는 서버입니다.",
                    "증설은 새 서버만 됩니다. 기존 응답 파일에 새 호스트만 추가한 파일을 --answer로 주세요.",
                    node=name,
                )
        if _strip_hosts(answer, set(targets)) != _strip_hosts(current, set(targets)):
            ctx.error(
                "V-27",
                "answer",
                "새 응답 파일이 현재 응답 파일에서 대상 호스트 추가 말고도 바뀌었습니다.",
                "증설 중에는 새 hosts[] 항목 외의 값을 바꿀 수 없습니다. 기존 answer.yaml에 새 서버만 추가하세요.",
            )
    return ctx.findings


def _pair_groups(cl: dict) -> list[tuple[str, list[str]]]:
    """Redundant pair groups of an effective cluster: (path, host names). Same groups as the manager check."""
    groups: list[tuple[str, list[str]]] = []

    def pair(path: str, *vals: Any) -> None:
        out: list[str] = []
        for v in vals:
            out.extend(v if isinstance(v, list) else [v])
        groups.append((path, [n for n in out if isinstance(n, str) and n]))

    for key in ("config_db", "reporting_db"):
        d = cl.get(key) or {}
        pair(f"cluster.{key}", d.get("master"), d.get("slave"))
    mongo = cl.get("mongo") or {}
    pair("cluster.mongo", mongo.get("members") or [], mongo.get("arbiter"))
    redis = cl.get("redis") or {}
    pair("cluster.redis", redis.get("master"), redis.get("replica"))
    pair("cluster.redis.sentinels", redis.get("sentinels") or [])
    pair("cluster.web", cl.get("web") or [])
    return groups


def validate_placement(answer: Any, placement: Any, catalog: Catalog | None = None) -> list[Finding]:
    """V-31 (WARN): redundant pair members on the same physical host.

    placement: {host name: physical host id} (ESXi or KVM host); hosts missing from it are not checked.
    The answer file stays free of placement data (it is hashed into the site fingerprint).
    single mode is never checked.
    """
    cat = catalog if catalog is not None else load_catalog()
    ctx = _Ctx()
    if not isinstance(answer, dict) or not isinstance(placement, dict) or not placement:
        return ctx.findings
    if isinstance(placement.get("placement"), dict):
        placement = placement["placement"]  # also accept a file with a top-level `placement:` key
    where = {str(k): str(v) for k, v in placement.items() if v not in (None, "")}
    for index, (_name, sl) in enumerate(cluster_slices(answer)):
        model = build_model(sl, cat)
        if model.mode == "single":
            continue
        prefix = f"clusters[{index}]." if is_v2(answer) else ""
        for path, members in _pair_groups(model.cluster):
            by_host: dict[str, list[str]] = {}
            for m in dict.fromkeys(members):
                if m in where:
                    by_host.setdefault(where[m], []).append(m)
            for phys, same in by_host.items():
                if len(same) > 1:
                    ctx.warn(
                        "V-31",
                        prefix + path,
                        "이중화 짝 {}이(가) 같은 물리 호스트({})에 놓입니다.".format(", ".join(same), phys),
                        "호스트 하나가 죽으면 짝이 함께 죽습니다. 다른 물리 호스트에 배치하는 것을 권장합니다.",
                    )
    return ctx.findings


def _v22(ctx: _Ctx, answer: dict, cat: Catalog) -> None:
    hosts = answer.get("hosts") if isinstance(answer.get("hosts"), list) else []
    for i, h in enumerate(hosts):
        if not isinstance(h, dict):
            continue
        _, unknown = expand_components(h.get("bp_components"), cat)
        for name in unknown:
            ctx.error(
                "V-22",
                f"hosts[{i}].bp_components",
                f"프리셋 '{name}'이(가) catalog/presets.yaml에 없습니다.",
                "사용 가능한 프리셋: {}".format(", ".join(cat.presets.keys())),
            )


def _versions_match(answer_ver: str, installed: str) -> bool:
    a, b = answer_ver.strip(), installed.strip()
    return a == b or b.startswith(a + "-") or a.startswith(b + "-")


def _v21(ctx: _Ctx, answer: dict, installed: str) -> None:
    site = answer.get("site") if isinstance(answer.get("site"), dict) else {}
    want = site.get("bp_version")
    if want is None or not _versions_match(str(want), installed):
        ctx.error(
            "V-21",
            "site.bp_version",
            f"응답 파일의 bp_version({want})이 설치된 servicepattern-core({installed})와 다릅니다.",
            "응답 파일의 site.bp_version을 이미지 버전에 맞추거나 맞는 이미지를 쓰세요.",
        )


# --------------------------------------------------------------------------------------
# Secrets rules V-17..V-20
# --------------------------------------------------------------------------------------


def _get_secret(secrets: dict, section: str, key: str) -> Any:
    sec = secrets.get(section)
    return sec.get(key) if isinstance(sec, dict) else None


def _empty(v: Any) -> bool:
    return v is None or (isinstance(v, str) and not v.strip())


def _required_secrets(roles: set[str], mongo_auth: bool, passphrase_mode: bool) -> list[tuple[str, str]]:
    """Keys that must be filled in secrets.input.yaml. With a passphrase everything is derived or created by J40."""
    if passphrase_mode:
        return []
    need = [
        ("mariadb", "super_password"),
        ("mariadb", "readerwriter_password"),
        ("redis", "password"),
        ("redis", "admin_password"),
    ]
    if roles & {"config-db", "reporting-db"}:
        need += [("mariadb", "root_password"), ("mariadb", "replicator_password")]
    if "mongo" in roles and mongo_auth:
        need += [("mongo", "password"), ("mongo", "keyfile_b64")]
    if "users-auth" in roles:
        need += [("users_auth", "enc_key"), ("users_auth", "private_key_pem"), ("users_auth", "public_key_pem")]
    if "vrrp" in roles:
        need.append(("keepalived", "auth_pass"))
    if roles & {"elastic", "elastic-sync"}:
        need.append(("elastic", "elastic_sync_password"))
    need += [("tls", "server_pem"), ("deploy_ssh", "private_key"), ("deploy_ssh", "public_key")]
    return need


def _secrets_rules(ctx: _Ctx, answer: dict, model: Any, cat: Catalog, secrets: Any, passphrase_mode: bool) -> None:
    if not isinstance(secrets, dict):
        ctx.error(
            "V-17",
            "secrets",
            "비밀 파일의 최상위가 매핑이 아닙니다.",
            "examples/secrets.input.example.yaml 형식을 따르세요.",
        )
        return
    roles = role_union(compute_node_roles(model, cat))
    opts_auth = bool(model.options.get("mongo_auth"))
    mongo_auth = bool(_get_secret(secrets, "mongo", "auth_enabled")) or opts_auth

    # V-17: required values
    for section, key in _required_secrets(roles, mongo_auth, passphrase_mode):
        v = _get_secret(secrets, section, key)
        if _empty(v):
            extra = ""
            if (section, key) == ("users_auth", "enc_key"):
                extra = " enc_key는 한번 쓰면 바꿀 수 없으므로 무작위로 만들지 않습니다."
            ctx.error(
                "V-17",
                f"secrets.{section}.{key}",
                f"`{section}.{key}` 값이 비어 있습니다.{extra}",
                "비밀 파일에 값을 채우거나 사이트 암호문구(bp.site_passphrase)를 사용하세요.",
            )
    # V-17: every known value must be a string (auth_enabled: bool); numbers are never coerced
    for section, keys in empty_secrets().items():
        for key, default in keys.items():
            v = _get_secret(secrets, section, key)
            want = bool if isinstance(default, bool) else str
            if v is not None and not isinstance(v, want):
                ctx.error(
                    "V-17",
                    f"secrets.{section}.{key}",
                    f"`{section}.{key}`는 {'true/false' if want is bool else '문자열'}이어야 합니다.",
                    "값을 따옴표로 감싸 문자열로 적으세요." if want is str else "true 또는 false로 적으세요.",
                )
    enc = _get_secret(secrets, "users_auth", "enc_key")
    if isinstance(enc, str) and len(enc) > ENC_KEY_MAX:
        ctx.error(
            "V-17",
            "secrets.users_auth.enc_key",
            f"`users_auth.enc_key`가 {len(enc)}자입니다. {ENC_KEY_MAX}자 이하여야 합니다.",
            "openssl rand -hex 32 (64자)로 만든 값을 쓰세요.",
        )

    # V-18: forbidden characters in single-line values
    for section, key in PLAIN_SECRET_KEYS:
        v = _get_secret(secrets, section, key)
        if isinstance(v, str) and v and re.search(r"""['"\\#\s]""", v):
            ctx.error(
                "V-18",
                f"secrets.{section}.{key}",
                f"`{section}.{key}`에 따옴표, 역슬래시, 공백, # 중 하나가 들어 있습니다.",
                "cfg 파일 파싱이 깨지지 않도록 영숫자 위주의 값으로 바꾸세요.",
            )

    # V-19, V-20: server.pem
    pem = _get_secret(secrets, "tls", "server_pem")
    if isinstance(pem, str) and pem.strip():
        _tls_rules(ctx, answer, pem)


def _san_matches(pattern: str, host: str) -> bool:
    pattern, host = pattern.lower().rstrip("."), host.lower().rstrip(".")
    if pattern == host:
        return True
    if pattern.startswith("*."):
        return host.count(".") == pattern.count(".") and host.split(".", 1)[1] == pattern[2:]
    return False


def _tls_rules(ctx: _Ctx, answer: dict, pem: str) -> None:
    has_key = bool(_PRIVATE_KEY_RE.search(pem))
    cert_match = _CERT_RE.search(pem)
    if not has_key or not cert_match:
        missing = "개인키" if not has_key else "인증서"
        ctx.error(
            "V-19",
            "secrets.tls.server_pem",
            f"`tls.server_pem`에 {missing}가 없습니다. 개인키와 인증서가 모두 필요합니다.",
            "개인키 + 인증서(+ 중간 인증서) PEM을 이어 붙여 넣으세요.",
        )
        return
    try:
        from cryptography import x509
        from cryptography.x509.oid import NameOID

        cert = x509.load_pem_x509_certificate(cert_match.group(0).encode("ascii"))
    except Exception:  # noqa: BLE001 - any parse failure means an unusable certificate
        ctx.error(
            "V-19",
            "secrets.tls.server_pem",
            "`tls.server_pem`의 인증서를 읽을 수 없습니다.",
            "PEM 형식(-----BEGIN CERTIFICATE-----)인지 확인하세요.",
        )
        return
    site = answer.get("site") if isinstance(answer.get("site"), dict) else {}
    host = site.get("public_hostname")
    if not isinstance(host, str):
        return
    names: list[str] = []
    try:
        san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        names += san.get_values_for_type(x509.DNSName)
    except x509.ExtensionNotFound:
        pass
    names += [str(a.value) for a in cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME)]
    if not any(_san_matches(n, host) for n in names):
        ctx.warn(
            "V-20",
            "secrets.tls.server_pem",
            f"인증서의 CN/SAN에 public_hostname({host})이 없습니다.",
            "브라우저 경고가 나올 수 있습니다. 인증서 이름을 확인하세요.",
        )


# --------------------------------------------------------------------------------------
# Wizard and cross-node rules: V-23..V-26, V-04 (node), ENV-AVX
# --------------------------------------------------------------------------------------


def validate_passphrase(passphrase: str | None, confirm: str | None) -> list[Finding]:
    """V-24: passphrase has at least 12 characters and matches the confirmation."""
    ctx = _Ctx()
    if not isinstance(passphrase, str) or len(passphrase) < 12:
        ctx.error(
            "V-24",
            "bp.site_passphrase",
            "사이트 암호문구가 12자 미만입니다.",
            "12자 이상으로 정하고 사이트 문서에 보관하세요.",
        )
    if passphrase != confirm:
        ctx.error(
            "V-24", "bp.site_passphrase_confirm", "암호문구와 확인 값이 다릅니다.", "같은 암호문구를 두 번 입력하세요."
        )
    return ctx.findings


def _find_host(answer: dict, name: Any) -> dict | None:
    for h in answer.get("hosts") or []:
        if isinstance(h, dict) and h.get("name") == name:
            return h
    return None


def validate_node_network(node: dict, answer: dict) -> list[Finding]:
    """V-04 family: node identity values (node.yaml / OVF bp.ip ...) must equal the answer file's hosts[] entry."""
    ctx = _Ctx()
    name = node.get("node_name") or node.get("hostname")
    host = _find_host(answer, name)
    if host is None:
        return ctx.findings
    for key in ("ip", "prefix", "gateway"):
        have = node.get(key)
        if have in (None, ""):
            continue
        if str(have) != str(host.get(key)):
            ctx.error(
                "V-04",
                f"node.{key}",
                f"노드 식별값의 {key}({have})이(가) 응답 파일 hosts의 값({host.get(key)})과 다릅니다.",
                "노드 식별값을 비우거나 응답 파일과 같은 값으로 맞추세요.",
                node=str(name),
            )
    return ctx.findings


def validate_node_identity(node: dict, answer: dict) -> list[Finding]:
    """V-25: wizard bp.hostname and bp.ip equal the values of this VM's slot (category 3)."""
    ctx = _Ctx()
    hostname = node.get("hostname") or node.get("node_name")
    host = _find_host(answer, hostname)
    if host is None:
        ctx.error(
            "V-25",
            "bp.hostname",
            f"bp.hostname({hostname})이(가) 범주 3의 어떤 슬롯 호스트명과도 같지 않습니다.",
            "이 VM의 배포 옵션(슬롯)에 맞는 호스트명을 입력하세요.",
        )
        return ctx.findings
    ip = node.get("ip")
    if ip not in (None, "") and str(ip) != str(host.get("ip")):
        ctx.error(
            "V-25",
            "bp.ip",
            "bp.ip({})이(가) 범주 3의 {} 슬롯 IP({})와 다릅니다.".format(ip, hostname, host.get("ip")),
            "범주 1의 IP와 범주 3의 이 슬롯 IP를 같은 값으로 맞추세요.",
            node=str(hostname),
        )
    return ctx.findings


def validate_resources(actual: dict, size_key: str, catalog: Catalog | None = None) -> list[Finding]:
    """V-26 (WARN): vCPU, memory or disks smaller than the deployment option minimum.

    actual keys: vcpu, memory_gb, os_disk_gb, data_disk_gb (None = unknown, skipped).
    """
    cat = catalog if catalog is not None else load_catalog()
    ctx = _Ctx()
    size = cat.sizes.get(size_key)
    if not isinstance(size, dict):
        return ctx.findings
    disks = size.get("disk_gb", {})
    checks = (
        ("vcpu", "vCPU", size.get("vcpu"), False),
        ("memory_gb", "메모리(GB)", size.get("memory_gb"), False),
        ("os_disk_gb", "OS 디스크(GB)", disks.get("os"), False),
        ("data_disk_gb", "데이터 디스크(GB)", disks.get("data"), bool(size.get("data_optional"))),
    )
    for key, label, minimum, optional in checks:
        have = actual.get(key)
        if have is None or not minimum:
            continue
        if optional and have == 0:
            continue
        if have < minimum:
            ctx.warn(
                "V-26",
                f"resources.{key}",
                f"{label}가 {have}로, 배포 옵션 최소치 {minimum}보다 작습니다.",
                "VM 사양을 늘리거나 부족한 상태로 쓸 것인지 확인하세요.",
            )
    return ctx.findings


def diff_answers(a: Any, b: Any, prefix: str = "") -> list[str]:
    """Paths (dot notation) where two answer structures differ."""
    if isinstance(a, dict) and isinstance(b, dict):
        out: list[str] = []
        for k in sorted(set(a) | set(b), key=str):
            out += diff_answers(a.get(k), b.get(k), f"{prefix}.{k}" if prefix else str(k))
        return out
    if isinstance(a, list) and isinstance(b, list) and len(a) == len(b):
        out = []
        for i, (x, y) in enumerate(zip(a, b)):
            out += diff_answers(x, y, f"{prefix}[{i}]")
        return out
    return [] if a == b else [prefix or "$"]


def validate_fingerprints(fingerprints: dict, answers: dict | None = None) -> list[Finding]:
    """V-23: all nodes have the same site fingerprint. The majority value is the reference.

    fingerprints: {node: fingerprint}. answers: optional {node: answer dict} to name the differing fields.
    """
    ctx = _Ctx()
    if len(set(fingerprints.values())) <= 1:
        return ctx.findings
    counts: dict[str, int] = {}
    for fp in fingerprints.values():
        counts[fp] = counts.get(fp, 0) + 1
    best = max(counts.values())
    reference_fp = sorted(fp for fp, c in counts.items() if c == best)[0]
    ref_node = sorted(n for n, fp in fingerprints.items() if fp == reference_fp)[0]
    for node in sorted(fingerprints):
        if fingerprints[node] == reference_fp:
            continue
        fields = ""
        if answers and node in answers and ref_node in answers:
            diffs = diff_answers(answers[ref_node], answers[node])
            if diffs:
                fields = " 다른 필드: {}.".format(", ".join(diffs[:10]))
        ctx.error(
            "V-23",
            f"nodes.{node}.site_fingerprint",
            f"{node}의 사이트 지문({fingerprints[node]})이 {ref_node}의 지문({reference_fp})과 다릅니다.{fields}",
            "해당 VM에 입력한 사이트 공통 값(IP, 시간, 암호문구 등)을 다른 VM과 같게 고친 뒤 "
            "first-boot를 다시 실행하세요.",
            node=node,
        )
    return ctx.findings


def check_avx(cpuinfo_text: str) -> list[Finding]:
    """ENV-AVX (WARN): no avx flag in /proc/cpuinfo (MongoDB 5.0+ needs AVX)."""
    ctx = _Ctx()
    for line in cpuinfo_text.splitlines():
        if line.startswith("flags") and re.search(r"\bavx\b", line):
            return ctx.findings
    ctx.warn(
        "ENV-AVX",
        "cpu.flags",
        "CPU에 avx 플래그가 없습니다. MongoDB 5.0 이상은 AVX가 필요합니다.",
        "하이퍼바이저의 CPU 모델을 host-passthrough 등 AVX를 노출하는 설정으로 바꾸세요.",
    )
    return ctx.findings


# --------------------------------------------------------------------------------------
# Output
# --------------------------------------------------------------------------------------


def has_errors(findings: list[Finding]) -> bool:
    return any(f.level == ERROR for f in findings)


def findings_to_json(findings: list[Finding], site_fingerprint: str | None = None, schema_version: int = 1) -> dict:
    """exit-codes.md section 5 format."""
    errors = sum(1 for f in findings if f.level == ERROR)
    warnings = sum(1 for f in findings if f.level == WARN)
    return {
        "schema_version": schema_version,
        "ok": errors == 0,
        "errors": errors,
        "warnings": warnings,
        "site_fingerprint": site_fingerprint,
        "findings": [f.to_dict() for f in findings],
    }


def format_findings(findings: list[Finding]) -> list[str]:
    lines: list[str] = []
    for f in findings:
        lines.append(f"{f.level} {f.rule_id} {f.path}: {f.message}")
        lines.append(f"  → {f.hint}")
    return lines
