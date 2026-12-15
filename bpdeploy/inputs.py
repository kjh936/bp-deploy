"""bpdeploy.inputs: F00 input collection (seed ISO, OVF ovfEnv, guestinfo.bp.*).

Priority (design "입력 전달"): the first source that has a value wins.
    node identity   seed ISO (node.yaml, then meta-data local-hostname)  >  OVF / guestinfo bp.*
    answer file     seed ISO answer.yaml  >  OVF bp.answer_b64  >  answer synthesised from wizard keys
    secrets         seed ISO secrets.input.yaml (values)  +  OVF bp.site_passphrase (derived values)
Nothing is found -> BpError(EXIT_NO_INPUT) after `retries` attempts, `interval` seconds apart.

External commands (blkid, mount, umount, vmtoolsd, rpm -q) go through an injectable runner so tests
never touch the system. Secrets and the passphrase are never logged.
"""

from __future__ import annotations

import contextlib
import re
import subprocess
import time
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from .errors import EXIT_NO_INPUT, EXIT_VALIDATION, BpError
from .fsutil import atomic_write
from .model import Catalog, load_catalog, parse_yaml_text
from .ovf import GUESTINFO_FIXED_KEYS, OvfResult, convert_ovf_env, convert_properties

Runner = Callable[[Sequence[str]], "tuple[int, str]"]

SEED_LABELS = ("cidata", "BPSEED")
SEED_MOUNT = "/run/bp-seed"
RETRIES = 10
INTERVAL_SECONDS = 30
BP_RPM = "servicepattern-core"
_SAFE_NODE = re.compile(r"^[A-Za-z0-9._-]{1,63}$")


def default_runner(cmd: Sequence[str]) -> tuple[int, str]:
    """Run a command, return (returncode, stdout). Missing binaries give (127, '')."""
    try:
        proc = subprocess.run(list(cmd), capture_output=True, text=True, timeout=30, check=False)
    except (FileNotFoundError, PermissionError):
        return 127, ""
    except subprocess.TimeoutExpired:
        return 124, ""
    return proc.returncode, proc.stdout


@dataclass
class SeedData:
    node: dict = field(default_factory=dict)
    answer: dict | None = None
    secrets: dict | None = field(default=None, repr=False)
    passphrase: str | None = field(default=None, repr=False)


@dataclass
class Collected:
    node_name: str
    node: dict
    answer: dict
    secrets_input: dict | None = field(default=None, repr=False)
    passphrase: str | None = field(default=None, repr=False)
    passphrase_confirm: str | None = field(default=None, repr=False)
    wizard: bool = False
    ovf_node: dict = field(default_factory=dict)
    input_findings: list = field(default_factory=list)  # (level, rule_id, path, message, hint) from OVF conversion
    sources: dict = field(
        default_factory=dict
    )  # {"node": "seed|ovf", "answer": ..., "secrets": "seed|passphrase|both"}


# ----- seed ISO (NoCloud) -----

# Must equal manager/seediso.py PASSPHRASE_FILE (D-43).
SEED_PASSPHRASE_FILE = "site-passphrase"


def _read_yaml_file(path: Path, what: str) -> Any:
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError:
        raise BpError(
            EXIT_NO_INPUT, f"seed ISO의 {what}을(를) 읽지 못했습니다.", "seed ISO를 다시 만들어 연결하세요."
        ) from None
    return parse_yaml_text(text, what)


def read_seed_dir(path: Path | str) -> SeedData:
    """Read a mounted NoCloud-style seed directory: meta-data, node.yaml, answer.yaml, secrets.input.yaml."""
    base = Path(path)
    data = SeedData()
    meta = base / "meta-data"
    if meta.is_file():
        doc = _read_yaml_file(meta, "meta-data")
        if isinstance(doc, dict) and isinstance(doc.get("local-hostname"), str) and doc["local-hostname"].strip():
            data.node["node_name"] = doc["local-hostname"].strip()
    node_yaml = base / "node.yaml"
    if node_yaml.is_file():
        doc = _read_yaml_file(node_yaml, "node.yaml")
        if isinstance(doc, dict):
            for key in ("node_name", "ip", "prefix", "gateway"):
                if doc.get(key) not in (None, ""):
                    data.node[key] = doc[key]
            if "node_name" not in data.node and isinstance(doc.get("hostname"), str):
                data.node["node_name"] = doc["hostname"]
    answer = base / "answer.yaml"
    if answer.is_file():
        doc = _read_yaml_file(answer, "answer.yaml")
        if not isinstance(doc, dict):
            raise BpError(
                EXIT_VALIDATION, "seed ISO의 answer.yaml 최상위가 매핑이 아닙니다.", "응답 파일 형식을 확인하세요."
            )
        data.answer = doc
    secrets = base / "secrets.input.yaml"
    if secrets.is_file():
        doc = _read_yaml_file(secrets, "secrets.input.yaml")
        data.secrets = doc if isinstance(doc, dict) else None
    pass_file = base / SEED_PASSPHRASE_FILE
    if pass_file.is_file():
        try:
            text = pass_file.read_text(encoding="utf-8").rstrip("\r\n")
        except (OSError, UnicodeDecodeError):
            raise BpError(
                EXIT_NO_INPUT,
                f"seed ISO의 {SEED_PASSPHRASE_FILE} 파일을 읽지 못했습니다.",
                "seed ISO를 다시 만들어 연결하세요.",
            ) from None
        data.passphrase = text or None
    return data


def find_seed_device(runner: Runner = default_runner) -> str | None:
    for label in SEED_LABELS:
        rc, out = runner(["blkid", "-L", label])
        if rc == 0 and out.strip():
            return out.strip().splitlines()[0]
    return None


@contextlib.contextmanager
def seed_mounted(
    runner: Runner = default_runner, mountpoint: str = SEED_MOUNT, failed: list[str] | None = None
) -> Iterator[Path | None]:
    """Mount the seed ISO read-only for the duration of the block; yields None when there is no seed ISO.

    A device that exists but fails to mount is appended to `failed` (the caller keeps retrying: seed has priority).
    """
    device = find_seed_device(runner)
    if device is None:
        yield None
        return
    Path(mountpoint).mkdir(parents=True, exist_ok=True)
    rc, _ = runner(["mount", "-o", "ro,nosuid,nodev", device, mountpoint])
    if rc != 0:
        # the device may not be ready yet: same as "no seed ISO", the caller retries (design: 30s x 10)
        if failed is not None:
            failed.append(device)
        yield None
        return
    try:
        yield Path(mountpoint)
    finally:
        runner(["umount", mountpoint])


# ----- VMware: ovfEnv and guestinfo.bp.* -----


def read_ovf_env(runner: Runner = default_runner) -> str | None:
    rc, out = runner(["vmtoolsd", "--cmd", "info-get guestinfo.ovfEnv"])
    return out if rc == 0 and out.strip() else None


def guestinfo_keys(catalog: Catalog) -> list[str]:
    """Fixed keys plus slot keys of every topology that shows category 3 (wizard_slot_fields)."""
    keys = list(GUESTINFO_FIXED_KEYS)
    slots: list[str] = []
    for topo in catalog.topologies.values():
        if topo.get("wizard_slot_fields"):
            for s in topo.get("slots", {}):
                if s not in slots:
                    slots.append(s)
    for s in slots:
        keys += [f"bp.slot.{s}.hostname", f"bp.slot.{s}.ip"]
    for tname, topo in catalog.topologies.items():
        keys += [f"bp.option.{tname}.{s}" for s in (topo.get("slots") or {})]
    return keys


def read_guestinfo(runner: Runner = default_runner, catalog: Catalog | None = None) -> dict[str, str]:
    """ESXi without vCenter: values written to VM extraConfig as guestinfo.bp.<key> (design: T-21 to confirm)."""
    cat = catalog if catalog is not None else load_catalog()
    props: dict[str, str] = {}
    for key in guestinfo_keys(cat):
        rc, out = runner(["vmtoolsd", "--cmd", f"info-get guestinfo.{key}"])
        if rc == 127:
            return {}  # no vmtoolsd: not a VMware guest
        if rc == 0 and out.strip():
            props[key] = out.strip()
    return props


def installed_bp_version(runner: Runner = default_runner) -> str | None:
    """`rpm -q servicepattern-core` as VERSION-RELEASE, or None when not installed (V-21 is then skipped)."""
    rc, out = runner(["rpm", "-q", "--qf", "%{VERSION}-%{RELEASE}", BP_RPM])
    return out.strip() if rc == 0 and out.strip() else None


# ----- collection -----


def _node_from_sources(seed: SeedData | None, ovf: OvfResult | None) -> tuple[dict, str | None]:
    if seed is not None and seed.node.get("node_name"):
        return dict(seed.node), "seed"
    if ovf is not None and ovf.node.get("node_name"):
        return dict(ovf.node), "ovf"
    return {}, None


def _gather_once(
    runner: Runner, catalog: Catalog, seed_dir: Path | str | None, ovf_xml: str | None, failed: list[str]
) -> tuple[SeedData | None, OvfResult | None, str]:
    seed: SeedData | None = None
    if seed_dir is not None:
        seed = read_seed_dir(seed_dir)
    else:
        with seed_mounted(runner, failed=failed) as mounted:
            if mounted is not None:
                seed = read_seed_dir(mounted)
    ovf: OvfResult | None = None
    origin = "ovf"
    xml = ovf_xml if ovf_xml is not None else read_ovf_env(runner)
    if xml:
        ovf = convert_ovf_env(xml, catalog)
    else:
        props = read_guestinfo(runner, catalog)
        if props:
            ovf = convert_properties(props, catalog)
            origin = "guestinfo"
    return seed, ovf, origin


def collect_inputs(
    *,
    seed_dir: Path | str | None = None,
    ovf_xml: str | None = None,
    runner: Runner = default_runner,
    catalog: Catalog | None = None,
    retries: int = RETRIES,
    interval: float = INTERVAL_SECONDS,
    sleep: Callable[[float], None] = time.sleep,
) -> Collected:
    """F00: gather node identity, answer file and secrets input. Raises BpError(EXIT_NO_INPUT) if incomplete."""
    cat = catalog if catalog is not None else load_catalog()
    missing: list[str] = []
    mount_failed: list[str] = []
    for attempt in range(max(1, retries)):
        mount_failed = []
        seed, ovf, origin = _gather_once(runner, cat, seed_dir, ovf_xml, mount_failed)
        node, node_src = _node_from_sources(seed, ovf)
        answer: dict | None = None
        answer_src = None
        if seed is not None and seed.answer is not None:
            answer, answer_src = seed.answer, "seed"
        elif ovf is not None and ovf.answer is not None:
            answer, answer_src = ovf.answer, origin
        secrets = seed.secrets if seed is not None else None
        passphrase = ovf.passphrase if ovf is not None else None
        passphrase_confirm = ovf.passphrase_confirm if ovf is not None else None
        seed_pass = seed.passphrase if seed is not None else None
        if seed_pass:
            if passphrase and passphrase != seed_pass:
                raise BpError(
                    EXIT_NO_INPUT,
                    f"seed ISO의 {SEED_PASSPHRASE_FILE}와 OVF 속성 bp.site_passphrase의 암호문구가 서로 다릅니다.",
                    "한쪽만 입력하거나 두 값을 같게 맞춘 뒤 'bp-firstboot'를 다시 실행하세요.",
                    step="F00",
                )
            passphrase = seed_pass
            passphrase_confirm = seed_pass  # the manager already confirmed it (V-24)
        missing = []
        if not node.get("node_name"):
            missing.append("노드 식별값(node_name)")
        if answer is None:
            missing.append("응답 파일(answer.yaml)")
        if secrets is None and not passphrase:
            missing.append("비밀 값(secrets.input.yaml 또는 사이트 암호문구)")
        # a seed device that exists but cannot be mounted yet keeps the retry loop going (seed has priority)
        if not missing and not mount_failed:
            assert answer is not None
            sec_src = (
                "both" if (secrets is not None and passphrase) else ("seed" if secrets is not None else "passphrase")
            )
            return Collected(
                node_name=str(node["node_name"]),
                node=node,
                answer=answer,
                secrets_input=secrets,
                passphrase=passphrase,
                passphrase_confirm=passphrase_confirm,
                wizard=bool(ovf is not None and ovf.wizard and answer_src != "seed"),
                ovf_node=dict(ovf.node) if ovf is not None else {},
                input_findings=list(ovf.findings) if ovf is not None and answer_src != "seed" else [],
                sources={"node": node_src, "answer": answer_src, "secrets": sec_src},
            )
        if attempt + 1 < retries:
            sleep(interval)
    mount_note = ""
    if mount_failed:
        mount_note = f"{', '.join(mount_failed)} 장치는 있으나 마운트 실패했습니다(seed ISO 손상 또는 미준비). "
        if not missing:
            missing = ["seed ISO 마운트"]
    raise BpError(
        EXIT_NO_INPUT,
        "입력이 없습니다: " + ", ".join(missing) + ".",
        mount_note
        + "seed ISO를 VM에 연결했는지(볼륨 레이블 cidata 또는 BPSEED), 또는 OVF 속성이 입력되었는지 확인한 뒤 "
        "'bp-firstboot'를 다시 실행하세요.",
        step="F00",
    )


def _safe_node_name(name: str) -> str:
    if not _SAFE_NODE.match(name):
        raise BpError(
            EXIT_VALIDATION,
            "node_name 형식이 올바르지 않습니다(영숫자, 점, 하이픈, 밑줄만 허용).",
            "VM의 노드 식별값(meta-data local-hostname 또는 OVF bp.node_name)을 고치세요.",
            step="F00",
        )
    return name


def write_normalized(etc_dir: Path | str, collected: Collected, source_label: str | None = None) -> None:
    """Store normalised copies in /etc/bp-deploy: answer.yaml (0600), secrets.input.yaml (0600), node.env."""
    base = Path(etc_dir)
    name = _safe_node_name(collected.node_name)
    dump = {"sort_keys": False, "allow_unicode": True, "default_flow_style": False}
    atomic_write(base / "answer.yaml", yaml.safe_dump(collected.answer, **dump), 0o600)
    if collected.secrets_input is not None:
        atomic_write(base / "secrets.input.yaml", yaml.safe_dump(collected.secrets_input, **dump), 0o600)
    origin = source_label or collected.sources.get("node") or "unknown"
    atomic_write(base / "node.env", f"NODE_NAME={name}\nINPUT_SOURCE={origin}\n", 0o644)
