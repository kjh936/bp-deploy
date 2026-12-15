# ruff: noqa: E501  (Korean messages count as double width)
"""bpdeploy.client: bp-deploy-client, the operator-PC command line tool (design "KVM과 사전 준비용: bp-deploy-client").

Runs on the operator PC (Windows with Python, or Linux). Python 3.9, standard library + PyYAML (+ cryptography
through validate). It never changes a server directly; it writes commands or deletes ledger-listed resources.

Subcommands (`bp-deploy-client --ovftool-batch ...` is the same as `ovftool-batch`):
    ovftool-batch   one `ovftool` deploy command per server of the answer file (schema v1 and v2)
    site-code       the answer file as gzip + base64 text (OVF property bp.answer_b64, "사이트 코드")
    cleanup         delete the resources of deploy-ledger.json (preview by default)

Secrets: no password is ever written into a command line or a generated file.
  * the vCenter/ESXi password is not in the vi:// URL; ovftool asks for it.
  * the site passphrase is left out by default (deliver it with the seed ISO `site-passphrase` file, D-43).
    `--passphrase-env NAME` adds `--prop:bp.site_passphrase=` taken from the environment variable NAME when the
    generated script runs: the file holds only the variable name, never the value (the value is visible in the
    process list of the operator PC while ovftool runs).
"""

from __future__ import annotations

import argparse
import base64
import gzip
import json
import os
import posixpath
import re
import shlex
import subprocess
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import yaml

from .errors import EXIT_NO_INPUT, EXIT_OK, EXIT_STEP_FAILED, EXIT_VALIDATION, BpError
from .fsutil import atomic_write
from .model import Catalog, cluster_slices, load_answer, load_catalog
from .validate import format_findings, has_errors, validate_answer

OVFTOOL = "ovftool"
OVF_NETWORK = "Management"  # NetworkSection name of packaging/bp.ovf.j2
# TODO(BP 확인) [추정] OVF property value length limit of vCenter (OI-11); longer site codes need the seed ISO
OVF_PROP_WARN_LEN = 16000
CMD_LINE_LIMIT = 8000  # Windows cmd.exe limit is 8191 characters
SHELLS = ("sh", "cmd", "powershell")
DEFAULT_PASSPHRASE_ENV = "BP_SITE_PASSPHRASE"
_URL_PASSWORD = re.compile(r"^[a-z]+://[^/@]*:[^/@]*@", re.I)


class EnvRef:
    """A value read from an environment variable when the generated script runs (never written as a value)."""

    def __init__(self, name: str) -> None:
        self.name = name


Token = Any  # str | tuple[str, EnvRef]


# --------------------------------------------------------------------------------------
# Site code
# --------------------------------------------------------------------------------------


def site_code(answer: dict) -> str:
    """gzip + base64 of the answer file (same encoding as manager/ovfprops.py and bpdeploy/ovf.py read)."""
    raw = yaml.safe_dump(answer, sort_keys=False, allow_unicode=True).encode("utf-8")
    return base64.b64encode(gzip.compress(raw, mtime=0)).decode("ascii")


# --------------------------------------------------------------------------------------
# Topology and slot of each host
# --------------------------------------------------------------------------------------


def _translate(value: Any, mapping: dict[str, str]) -> Any:
    if isinstance(value, str):
        return mapping.get(value, value)
    if isinstance(value, list):
        return [_translate(v, mapping) for v in value]
    if isinstance(value, dict):
        return {k: _translate(v, mapping) for k, v in value.items()}
    return value


def infer_slots(
    cluster_answer: dict, catalog: Catalog, topology: str | None = None
) -> tuple[str | None, dict[str, str]]:
    """(topology, {host name: slot}) for one v1-style cluster answer, or (None, {}) when nothing fits.

    Hosts are generated in slot order, so the i-th host is the i-th slot. The match is only accepted when the
    topology's `cluster` block, translated with that mapping, equals the answer's cluster section.
    """
    hosts = [h.get("name") for h in cluster_answer.get("hosts") or [] if isinstance(h, dict)]
    site = cluster_answer.get("site") if isinstance(cluster_answer.get("site"), dict) else {}
    candidates = [topology] if topology else list(catalog.topologies)
    for name in candidates:
        topo = catalog.topologies.get(name)
        if not isinstance(topo, dict) or not topo.get("slots"):
            continue
        slots = list(topo["slots"])
        if topo.get("mode") == "single":
            if site.get("mode") == "single" and len(hosts) == 1:
                host = cluster_answer["hosts"][0]
                slot = "aio-full" if "elastic" in (host.get("roles") or []) else "aio"
                return name, {hosts[0]: slot if slot in topo["slots"] else slots[0]}
            continue
        if len(slots) != len(hosts):
            continue
        mapping = dict(zip(slots, hosts))
        want = _translate(topo.get("cluster") or {}, mapping)
        have = cluster_answer.get("cluster") or {}
        if all(_same(want.get(k), have.get(k)) for k in want):
            return name, {h: s for s, h in mapping.items()}
    return None, {}


def _same(a: Any, b: Any) -> bool:
    """Equal ignoring the optional `users_auth` default and mongo/redis keys the answer may omit."""
    if isinstance(a, dict) and isinstance(b, dict):
        return all(_same(a[k], b.get(k)) for k in a)
    return a == b


# --------------------------------------------------------------------------------------
# ovftool commands
# --------------------------------------------------------------------------------------


def _vmware_props(
    site: dict, host: dict, node: str, code: str, slot_hosts: dict[str, dict] | None
) -> list[tuple[str, str]]:
    """Same keys as manager/ovfprops.py (non-wizard path) plus bp.slot.* for wizard topologies."""
    props: list[tuple[str, str]] = []

    def put(key: str, value: Any) -> None:
        if value not in (None, "", []):
            props.append((key, str(value)))

    put("bp.site_name", site.get("name"))
    put("bp.bp_version", site.get("bp_version"))
    put("bp.timezone", site.get("timezone"))
    put("bp.cluster_cidr", site.get("cluster_cidr"))
    put("bp.public_hostname", site.get("public_hostname"))
    put("bp.search_domain", site.get("search_domain"))
    put("bp.dns", ",".join(site.get("dns_servers") or []))
    put("bp.ntp", ",".join(site.get("ntp_servers") or []))
    vip = site.get("vip")
    if isinstance(vip, dict):
        put("bp.vip", vip.get("address"))
    put("bp.hostname", host.get("name"))
    put("bp.ip", host.get("ip"))
    put("bp.prefix", host.get("prefix"))
    put("bp.gateway", host.get("gateway"))
    if slot_hosts:
        for slot, h in slot_hosts.items():
            put(f"bp.slot.{slot}.hostname", h.get("name"))
            put(f"bp.slot.{slot}.ip", h.get("ip"))
    put("bp.node_name", node)
    put("bp.answer_b64", code)
    return props


def _check_target(target: str) -> None:
    if _URL_PASSWORD.match(target):
        raise BpError(
            EXIT_NO_INPUT,
            "--target URL에 비밀번호가 들어 있습니다.",
            "비밀번호는 URL에 쓰지 마세요. vi://사용자@호스트/... 형식으로 쓰면 ovftool이 비밀번호를 물어봅니다.",
        )
    if not re.match(r"^vi://", target):
        raise BpError(
            EXIT_NO_INPUT,
            "--target은 vi:// 로 시작해야 합니다.",
            "예: vi://administrator%40vsphere.local@vcenter.example.com/Datacenter/host/Cluster",
        )


def ovftool_commands(
    answer: dict,
    catalog: Catalog,
    *,
    ova: str,
    target: str,
    datastore: str,
    network: str,
    cluster_networks: dict[str, str] | None = None,
    passphrase_env: str | None = None,
    power_on: bool = False,
    ssl_fingerprint: str | None = None,
    ovftool: str = OVFTOOL,
) -> list[dict[str, Any]]:
    """[{"cluster", "name", "slot", "args": [token, ...]}] for every server of every cluster, in answer order."""
    _check_target(target)
    out: list[dict[str, Any]] = []
    for cname, sl in cluster_slices(answer):
        site = sl.get("site") or {}
        topology, slots = infer_slots(sl, catalog, _declared_topology(answer, cname))
        wizard_hosts: dict[str, dict] | None = None
        topo = catalog.topologies.get(topology or "") or {}
        if topology and topo.get("wizard_slot_fields") and topo.get("mode") != "single":
            by_name = {h["name"]: h for h in sl["hosts"] if isinstance(h, dict) and "name" in h}
            wizard_hosts = {slot: by_name[host] for host, slot in slots.items() if host in by_name}
        code = site_code(answer)
        net = (cluster_networks or {}).get(cname) or network
        for host in sl["hosts"]:
            if not isinstance(host, dict) or not isinstance(host.get("name"), str):
                continue
            slot = slots.get(host["name"])
            args: list[Token] = [ovftool, "--acceptAllEulas", "--diskMode=thin", f"--name={host['name']}"]
            args += [f"--datastore={datastore}", f"--net:{OVF_NETWORK}={net}"]
            if topology and slot:
                args.append(f"--deploymentOption={topology}-{slot}")
            if ssl_fingerprint:
                args.append(f"--targetSSLThumbprint={ssl_fingerprint}")
            if power_on:
                args.append("--powerOn")
            for key, value in _vmware_props(site, host, host["name"], code, wizard_hosts):
                args.append(f"--prop:{key}={value}")
            if passphrase_env:
                for key in ("bp.site_passphrase", "bp.site_passphrase_confirm"):
                    args.append((f"--prop:{key}=", EnvRef(passphrase_env)))
            args += [ova, target]
            out.append({"cluster": cname, "name": host["name"], "slot": slot, "args": args})
    return out


def _declared_topology(answer: dict, cluster: str) -> str | None:
    for c in answer.get("clusters") or []:
        if isinstance(c, dict) and c.get("name") == cluster and isinstance(c.get("topology"), str):
            return c["topology"] if c["topology"] != "custom" else None
    return None


def _quote_sh(token: Token) -> str:
    if isinstance(token, tuple):
        return shlex.quote(token[0]) + '"${' + token[1].name + '}"'
    return shlex.quote(token)


def _quote_cmd(token: Token) -> str:
    if isinstance(token, tuple):
        return '"' + token[0].replace('"', '""').replace("%", "%%") + "%" + token[1].name + '%"'
    return '"' + token.replace('"', '""').replace("%", "%%") + '"'


def _quote_ps(token: Token) -> str:
    if isinstance(token, tuple):
        return '"' + token[0].replace("`", "``").replace('"', '`"').replace("$", "`$") + "$env:" + token[1].name + '"'
    return "'" + token.replace("'", "''") + "'"


def render_script(commands: list[dict[str, Any]], shell: str = "sh", *, passphrase_env: str | None = None) -> str:
    """The commands as a script. Contains no password and no passphrase value."""
    if shell not in SHELLS:
        raise ValueError(shell)
    quote = {"sh": _quote_sh, "cmd": _quote_cmd, "powershell": _quote_ps}[shell]
    rem = {"sh": "# ", "cmd": "REM ", "powershell": "# "}[shell]
    notes = [
        "bp-deploy-client ovftool-batch: one ovftool command per server (generated, no passwords inside).",
        "ovftool asks for the vCenter/ESXi password for every command (it is not in the vi:// URL).",
        "Data disks are not part of the OVA: add them in vSphere before the first power on.",
    ]
    if passphrase_env:
        notes.append(f"The site passphrase is read from the environment variable {passphrase_env} when this runs.")
    else:
        notes.append("No site passphrase here: use a seed ISO with a site-passphrase file (or secrets.input.yaml).")
    lines: list[str] = []
    if shell == "sh":
        lines += ["#!/bin/sh", "set -eu"]
    elif shell == "cmd":
        lines += ["@echo off"]
    else:
        lines += ["$ErrorActionPreference = 'Stop'"]
    lines += [rem + n for n in notes]
    if passphrase_env:
        if shell == "sh":
            lines.append(f': "${{{passphrase_env}:?set {passphrase_env} before running this script}}"')
        elif shell == "cmd":
            lines.append(f'if "%{passphrase_env}%"=="" (echo set {passphrase_env} first & exit /b 3)')
        else:
            lines.append(f"if (-not $env:{passphrase_env}) {{ Write-Error 'set {passphrase_env} first'; exit 3 }}")
    for cmd in commands:
        lines.append("")
        lines.append(f"{rem}{cmd['cluster']} / {cmd['name']}" + (f" ({cmd['slot']})" if cmd.get("slot") else ""))
        text = " ".join(quote(t) for t in cmd["args"])
        if shell == "powershell":
            text = "& " + text
        lines.append(text)
        if shell == "cmd":
            lines.append("if errorlevel 1 exit /b %errorlevel%")
        elif shell == "powershell":
            lines.append("if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }")
    return "\n".join(lines) + "\n"


def ovftool_batch_main(args: argparse.Namespace) -> int:
    answer = load_answer(args.answer)
    catalog = load_catalog()
    findings = validate_answer(answer, None, catalog, passphrase_mode=True)
    for line in format_findings(findings):
        sys.stderr.write(line + "\n")
    if has_errors(findings):
        raise BpError(
            EXIT_VALIDATION,
            "응답 파일 검증 오류가 있어 ovftool 명령을 만들지 않았습니다.",
            "위 오류(V-xx)를 고친 뒤 다시 실행하세요.",
        )
    nets: dict[str, str] = {}
    for item in args.cluster_network or []:
        name, sep, net = item.partition("=")
        if not sep or not name or not net:
            raise BpError(
                EXIT_NO_INPUT,
                f"--cluster-network 형식이 올바르지 않습니다: {item}",
                "예: --cluster-network c1=VM-Net-1",
            )
        nets[name] = net
    commands = ovftool_commands(
        answer,
        catalog,
        ova=args.ova,
        target=args.target,
        datastore=args.datastore,
        network=args.network,
        cluster_networks=nets,
        passphrase_env=args.passphrase_env,
        power_on=args.power_on,
        ssl_fingerprint=args.ssl_fingerprint,
        ovftool=args.ovftool,
    )
    for cmd in commands:
        if not cmd["slot"] and _declared_topology(answer, cmd["cluster"]) is None:
            sys.stderr.write(
                f"WARN {cmd['name']}: 토폴로지 슬롯을 알 수 없어 --deploymentOption을 넣지 않았습니다(custom). "
                "OVA의 기본 배포 옵션이 쓰입니다.\n"
            )
    script = render_script(commands, args.shell, passphrase_env=args.passphrase_env)
    code_len = len(site_code(answer))
    if code_len > OVF_PROP_WARN_LEN:
        sys.stderr.write(
            f"WARN 사이트 코드가 {code_len}자입니다. OVF 속성 길이 제한을 넘을 수 있으니 seed ISO 방식을 쓰세요(OI-11).\n"
        )
    if args.shell == "cmd" and any(len(" ".join(_quote_cmd(t) for t in c["args"])) > CMD_LINE_LIMIT for c in commands):
        sys.stderr.write("WARN cmd.exe의 명령줄 길이 제한(8191자)을 넘는 줄이 있습니다. PowerShell 또는 sh를 쓰세요.\n")
    if args.output:
        atomic_write(args.output, script, 0o700 if args.shell == "sh" else 0o600)
        print(f"ovftool 명령 {len(commands)}개를 {args.output}에 썼습니다.")
    else:
        sys.stdout.write(script)
    return EXIT_OK


# --------------------------------------------------------------------------------------
# Cleanup (deploy-ledger.json)
# --------------------------------------------------------------------------------------

LIVE_STATES = ("creating", "created", "delete_failed")
# delete rules and VMs first, the uploaded image last (same order as manager/cleanup.py)
DELETE_ORDER = {"drs_rule": 0, "vm": 1, "seed_iso": 2, "disk": 3, "image": 4}
KVM_URI = "qemu:///system"
Run = Callable[[Sequence[str]], "tuple[int, str, str]"]


class DeleteError(Exception):
    """A resource could not be deleted. The message is Korean, safe to print (no secrets)."""


def default_run(cmd: Sequence[str]) -> tuple[int, str, str]:
    try:
        proc = subprocess.run(
            list(cmd), capture_output=True, text=True, timeout=300, check=False, stdin=subprocess.DEVNULL
        )
    except (FileNotFoundError, PermissionError):
        return 127, "", "command not found"
    except subprocess.TimeoutExpired:
        return 124, "", "timeout"
    return proc.returncode, proc.stdout, proc.stderr


class KvmSshDeleter:
    """Deletes KVM resources through the system `ssh` (key login, BatchMode: no password prompt) and virsh.

    Same safety rules as manager/hypervisor/kvm.py: a VM is found by its libvirt UUID (ref), files must be
    absolute, end in .qcow2 or .iso, and sit directly in a libvirt storage pool directory.
    """

    def __init__(self, target: str, *, port: int | None = None, key: str | None = None, run: Run | None = None) -> None:
        if not re.fullmatch(r"[A-Za-z0-9_.@-]+", target):
            raise BpError(EXIT_NO_INPUT, f"ssh 대상 이름이 올바르지 않습니다: {target}", "user@host 형식으로 쓰세요.")
        self.target, self.port, self.key = target, port, key
        self.run = run or default_run

    def _ssh(self, remote: list[str]) -> tuple[int, str, str]:
        cmd = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", "-o", "StrictHostKeyChecking=yes"]
        if self.port:
            cmd += ["-p", str(self.port)]
        if self.key:
            cmd += ["-i", self.key]
        cmd += [self.target, "--"] + [shlex.quote(a) for a in remote]
        return self.run(cmd)

    def _pools(self) -> set[str]:
        rc, out, _ = self._ssh(["virsh", "-c", KVM_URI, "pool-list", "--all", "--name"])
        if rc != 0:
            raise DeleteError("libvirt 스토리지 풀 목록을 읽지 못했습니다. SSH 접속과 libvirt 권한을 확인하세요.")
        paths: set[str] = set()
        for name in (n.strip() for n in out.splitlines()):
            if not name:
                continue
            rc, xml, _ = self._ssh(["virsh", "-c", KVM_URI, "pool-dumpxml", name])
            m = re.search(r"<path>([^<]+)</path>", xml) if rc == 0 else None
            if m:
                paths.add(m.group(1).rstrip("/") or "/")
        return paths

    def delete(self, kind: str, ref: str) -> None:
        if kind == "vm":
            if not re.fullmatch(r"[0-9a-fA-F-]{8,}", ref):
                raise DeleteError("VM 참조(ref)가 libvirt UUID 형식이 아니어서 삭제하지 않습니다.")
            self._ssh(["virsh", "-c", KVM_URI, "destroy", ref])  # already stopped is fine
            rc, _, err = self._ssh(["virsh", "-c", KVM_URI, "undefine", "--nvram", ref])
            if rc != 0 and "failed to get domain" not in err.lower() and "not found" not in err.lower():
                raise DeleteError("VM 삭제에 실패했습니다. 호스트의 libvirt 상태를 확인하세요.")
            return
        if kind not in ("disk", "seed_iso", "image"):
            raise DeleteError(f"KVM에서는 '{kind}' 종류를 지울 수 없습니다.")
        if not ref.startswith("/") or ".." in ref.split("/") or not ref.endswith((".qcow2", ".iso")):
            raise DeleteError("삭제 대상 경로가 올바르지 않아 지우지 않습니다.")
        if posixpath.dirname(ref) not in self._pools():
            raise DeleteError("스토리지 풀 밖의 파일은 지우지 않습니다. 배포 기록을 확인하세요.")
        files = [ref, ref + ".sha256"] if kind == "image" else [ref]
        rc, _, _ = self._ssh(["rm", "-f", "--", *files])
        if rc != 0:
            raise DeleteError("파일 삭제에 실패했습니다. 호스트의 권한을 확인하세요.")


class ExecDeleter:
    """Hands the deletion to an external helper: `<command...> delete <hypervisor_id> <kind> <ref>`.

    Exit code 0 = deleted (or already gone). The helper owns the hypervisor login (vCenter/ESXi through the
    manager's pyVmomi code, govc, ...). No password is passed here: the helper asks for it itself.
    """

    def __init__(self, command: list[str], hypervisor_id: str, run: Run | None = None) -> None:
        if not command or not all(isinstance(c, str) and c for c in command):
            raise BpError(
                EXIT_NO_INPUT,
                f"{hypervisor_id}의 command가 비어 있습니다.",
                "hypervisors 파일의 command 목록을 확인하세요.",
            )
        self.command, self.hypervisor_id, self.run = command, hypervisor_id, run or default_run

    def delete(self, kind: str, ref: str) -> None:
        rc, _, err = self.run([*self.command, "delete", self.hypervisor_id, kind, ref])
        if rc != 0:
            raise DeleteError(
                f"삭제 도우미가 실패했습니다(종료 코드 {rc}). " + (err.strip().splitlines() or [""])[-1][:200]
            )


def load_hypervisors(path: Any, run: Run | None = None) -> dict[str, Any]:
    """hypervisors.yaml: {id: {type: kvm, ssh: user@host, port, key} | {type: exec, command: [...]}}. No secrets."""
    data = load_answer(path)
    out: dict[str, Any] = {}
    for hid, entry in data.items():
        if not isinstance(entry, dict):
            raise BpError(
                EXIT_NO_INPUT,
                f"하이퍼바이저 '{hid}' 항목이 매핑이 아닙니다.",
                "예: kvm-01: {type: kvm, ssh: root@kvm1}",
            )
        if any(k in entry for k in ("password", "passwd", "secret", "token")):
            raise BpError(
                EXIT_NO_INPUT,
                f"하이퍼바이저 '{hid}'에 비밀번호 항목이 있습니다.",
                "비밀번호는 파일에 쓰지 마세요(SSH 키 또는 도우미의 입력 창을 쓰세요).",
            )
        kind = entry.get("type")
        if kind == "kvm" and isinstance(entry.get("ssh"), str):
            out[str(hid)] = KvmSshDeleter(entry["ssh"], port=entry.get("port"), key=entry.get("key"), run=run)
        elif kind == "exec" and isinstance(entry.get("command"), list):
            out[str(hid)] = ExecDeleter([str(c) for c in entry["command"]], str(hid), run)
        else:
            raise BpError(
                EXIT_NO_INPUT,
                f"하이퍼바이저 '{hid}'의 type이 올바르지 않습니다.",
                "type은 kvm(ssh 필요) 또는 exec(command 필요)입니다.",
            )
    return out


def read_ledger(path: Any) -> dict:
    p = Path(path)
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise BpError(
            EXIT_NO_INPUT,
            f"배포 기록 파일이 없습니다: {p}",
            "--ledger 경로(프로젝트 폴더의 deploy-ledger.json)를 확인하세요.",
        ) from None
    except (OSError, ValueError):
        raise BpError(
            EXIT_NO_INPUT,
            f"배포 기록 파일을 읽을 수 없습니다: {p}",
            "파일을 직접 고치지 말고 배포 관리자에서 확인하세요.",
        ) from None
    if not isinstance(data, dict) or not isinstance(data.get("resources"), list) or data.get("schema_version") != 1:
        raise BpError(
            EXIT_NO_INPUT,
            "배포 기록 파일 형식이 올바르지 않습니다(schema_version 1).",
            "배포 관리자가 만든 deploy-ledger.json을 쓰세요.",
        )
    return data


def plan_cleanup(ledger: dict, slot: str | None = None) -> list[dict]:
    """The resources a cleanup would touch, in deletion order. Only entries of the ledger, never found by name."""
    if ledger.get("cluster_join_started") and slot is None:
        raise BpError(
            EXIT_STEP_FAILED,
            "클러스터 구성(cluster-join)이 이미 시작되어 전체 정리를 할 수 없습니다.",
            "DB 복제가 걸린 상태라 일부만 지우면 더 꼬입니다. 배포 관리자에서 실패 단계부터 [이어서 하기]를 쓰세요.",
        )
    live = [r for r in ledger["resources"] if isinstance(r, dict) and r.get("state") in LIVE_STATES]
    if slot is not None:
        live = [r for r in live if r.get("slot") == slot]
    live.sort(key=lambda r: (DELETE_ORDER.get(str(r.get("kind")), 9), -_serial(r)))
    return live


def _serial(resource: dict) -> int:
    m = re.search(r"(\d+)$", str(resource.get("id", "")))
    return int(m.group(1)) if m else 0


def _write_ledger(path: Any, ledger: dict) -> None:
    atomic_write(path, json.dumps(ledger, ensure_ascii=False, indent=2) + "\n", 0o644)


def format_plan(plan: list[dict], ledger: dict) -> list[str]:
    lines = [f"프로젝트 {ledger.get('project', '?')} / 배포 {ledger.get('deploy_id', '?')}: 지울 자원 {len(plan)}개"]
    for r in plan:
        note = "" if r.get("ref") else "  (ref 없음: 기록만 닫고 하이퍼바이저는 건드리지 않음)"
        lines.append(
            "  {id}  {kind:<8} {name}  [{hv}]  ref={ref}  {loc}{note}".format(
                id=r.get("id", "?"),
                kind=r.get("kind", "?"),
                name=r.get("name", "?"),
                hv=r.get("hypervisor_id", "?"),
                ref=r.get("ref") or "-",
                loc=r.get("location") or "",
                note=note,
            )
        )
    return lines


def cleanup_main(args: argparse.Namespace, *, deleters: dict[str, Any] | None = None) -> int:
    ledger = read_ledger(args.ledger)
    plan = plan_cleanup(ledger, args.slot)
    for line in format_plan(plan, ledger):
        print(line)
    if not plan:
        print("지울 자원이 기록에 없습니다.")
        return EXIT_OK
    if args.confirm_delete is None:
        print("미리보기입니다. 아무것도 지우지 않았습니다.")
        print(f"위 목록을 지우려면 같은 명령에 '--confirm-delete {ledger.get('deploy_id')}'를 붙이세요.")
        return EXIT_OK
    if args.confirm_delete != ledger.get("deploy_id"):
        raise BpError(
            EXIT_NO_INPUT,
            "--confirm-delete 값이 이 배포의 deploy_id와 다릅니다. 아무것도 지우지 않았습니다.",
            f"위 목록을 확인한 뒤 --confirm-delete {ledger.get('deploy_id')} 를 그대로 쓰세요.",
        )
    hvs = deleters if deleters is not None else (load_hypervisors(args.hypervisors) if args.hypervisors else {})
    deleted = failed = 0
    for r in plan:
        label = f"{r.get('kind')} {r.get('name')}"
        if not r.get("ref"):
            r["state"] = "deleted"  # never confirmed by the hypervisor: close the record only
            print(f"{label}: ref가 기록되지 않아 기록만 닫습니다. 같은 이름의 VM이 남아 있으면 직접 확인하세요.")
            deleted += 1
            _write_ledger(args.ledger, ledger)
            continue
        deleter = hvs.get(str(r.get("hypervisor_id")))
        try:
            if deleter is None:
                raise DeleteError(
                    f"하이퍼바이저 '{r.get('hypervisor_id')}'의 삭제 방법이 --hypervisors 파일에 없습니다."
                )
            deleter.delete(str(r["kind"]), str(r["ref"]))
        except DeleteError as exc:
            r["state"] = "delete_failed"
            print(f"{label}: 삭제 실패 - {exc}")
            failed += 1
        else:
            r["state"] = "deleted"
            print(f"{label}: 삭제했습니다.")
            deleted += 1
        _write_ledger(args.ledger, ledger)
    print(f"삭제 {deleted}개, 실패 {failed}개")
    if failed:
        raise BpError(
            EXIT_STEP_FAILED,
            f"{failed}개 자원을 지우지 못했습니다. 지우지 못한 항목은 기록에 delete_failed로 남아 있습니다.",
            "원인(SSH 접속, 권한, --hypervisors 파일)을 고친 뒤 같은 명령을 다시 실행하세요.",
        )
    return EXIT_OK


# --------------------------------------------------------------------------------------
# Entry point
# --------------------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="bp-deploy-client",
        description="운영자 PC용 명령행 도구: ovftool 일괄 명령, 사이트 코드, 배포 실패 정리",
    )
    sub = parser.add_subparsers(dest="command", metavar="<명령>")
    ov = sub.add_parser("ovftool-batch", help="서버마다 ovftool 배포 명령을 한 번에 만듭니다(--ovftool-batch도 같음)")
    ov.add_argument("--answer", required=True, metavar="answer.yaml", help="응답 파일(schema 1 또는 2)")
    ov.add_argument("--ova", required=True, help="OVA 파일 경로")
    ov.add_argument("--target", required=True, help="vi://사용자@vcenter/Datacenter/host/Cluster (비밀번호 없이)")
    ov.add_argument("--datastore", required=True, help="데이터스토어 이름")
    ov.add_argument("--network", required=True, help="관리 네트워크(포트 그룹) 이름")
    ov.add_argument(
        "--cluster-network", action="append", metavar="CLUSTER=NET", help="클러스터별 네트워크(여러 번 가능)"
    )
    ov.add_argument(
        "--passphrase-env",
        nargs="?",
        const=DEFAULT_PASSPHRASE_ENV,
        metavar="VAR",
        help=f"사이트 암호문구를 환경 변수(기본 {DEFAULT_PASSPHRASE_ENV})에서 읽어 넣음. 없으면 암호문구는 명령에 넣지 않음",
    )
    ov.add_argument("--shell", choices=SHELLS, default="powershell" if os.name == "nt" else "sh", help="출력 형식")
    ov.add_argument("--power-on", action="store_true", help="배포 후 전원 켜기(--powerOn)")
    ov.add_argument("--ssl-fingerprint", metavar="SHA1", help="대상 인증서 지문(--targetSSLThumbprint)")
    ov.add_argument("--ovftool", default=OVFTOOL, help="ovftool 실행 파일 경로")
    ov.add_argument("--output", metavar="FILE", help="스크립트를 파일로 저장(기본: 표준 출력)")
    sc = sub.add_parser("site-code", help="응답 파일을 gzip+base64 사이트 코드(bp.answer_b64)로 출력")
    sc.add_argument("--answer", required=True, metavar="answer.yaml")
    cl = sub.add_parser("cleanup", help="배포 기록(deploy-ledger.json)에 있는 자원만 정리(기본은 미리보기)")
    cl.add_argument("--ledger", required=True, metavar="FILE", help="프로젝트 폴더의 deploy-ledger.json")
    cl.add_argument("--hypervisors", metavar="FILE", help="하이퍼바이저별 삭제 방법 YAML(비밀번호 없음)")
    cl.add_argument("--slot", metavar="SLOT", help="이 슬롯의 자원만(실패한 VM만 다시 만들기)")
    cl.add_argument(
        "--confirm-delete", metavar="DEPLOY_ID", help="미리보기 목록을 확인했다는 표시: 이 배포의 deploy_id"
    )
    for name in ("new", "import"):
        sub.add_parser(name, help="아직 구현되지 않았습니다(배포 관리자 또는 examples/ 를 쓰세요)")
    return parser


def main(argv: list[str] | None = None) -> int:
    args_in = list(sys.argv[1:] if argv is None else argv)
    if "--ovftool-batch" in args_in:  # design: an option of bp-deploy-client
        args_in = ["ovftool-batch"] + [a for a in args_in if a != "--ovftool-batch"]
    parser = build_parser()
    try:
        args = parser.parse_args(args_in)
    except SystemExit as exc:
        if exc.code in (0, None):
            raise
        raise SystemExit(EXIT_NO_INPUT) from None
    try:
        if args.command == "ovftool-batch":
            return ovftool_batch_main(args)
        if args.command == "site-code":
            sys.stdout.write(site_code(load_answer(args.answer)) + "\n")
            return EXIT_OK
        if args.command == "cleanup":
            return cleanup_main(args)
        if args.command in ("new", "import"):
            raise BpError(
                EXIT_NO_INPUT,
                f"'{args.command}'은(는) 이 버전에서 아직 지원하지 않습니다.",
                "examples/ 의 응답 파일을 고쳐 쓰거나 배포 관리자를 쓰세요.",
            )
        parser.print_usage(sys.stderr)
        return EXIT_NO_INPUT
    except BpError as exc:
        sys.stderr.write(exc.format() + "\n")
        return exc.code
    except Exception as exc:  # noqa: BLE001 - entry point maps everything to exit code 4
        sys.stderr.write(f"[bp-deploy-client] 예상하지 못한 오류({exc.__class__.__name__})가 발생했습니다.\n")
        if os.environ.get("BP_DEBUG"):
            raise
        return EXIT_STEP_FAILED
