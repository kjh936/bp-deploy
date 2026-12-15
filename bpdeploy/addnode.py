# ruff: noqa: E501  (Korean messages count as double width)
"""bpdeploy.addnode: input side of `bp-cluster-join --add-node <name>` (design "운영 중 서버 추가 (증설)").

Runs on the controller before add-node.yml. Nothing on any server changes until every check passed:
    1. the (updated) answer file passes V-01..V-30, the targets exist in hosts[]
    2. V-27: no target has a paired role
    3. V-32: the image of each new server has the BP version of cluster-release.json (build only: WARN)
    4. V-31 (optional, with a placement file): redundant pairs on one physical host (WARN)
then the controller's inventory.yml, group_vars and host_vars are regenerated from the answer file so the new
servers are in the inventory (ansible-secrets.yml is left alone: the passphrase is not available here).

Public API:
    check_add_node(paths, targets, answer, *, current=None, controller=None, image_release_file=None,
                   placement=None, catalog=None, run=None) -> list[Finding]
    refresh_inventory(paths, answer, node_name, catalog=None, *, dest=None, targets=()) -> None
    read_pending(paths) / clear_pending(paths)   targets of an add-node that started but did not finish
    read_remote_image_release(ip, key_file, user, run=None) -> dict | None
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable, Sequence
from pathlib import Path

import yaml

from .fsutil import atomic_write
from .inventory import ANSIBLE_USER, SSH_KEY_FILE, build_files, write_inventory
from .model import Catalog, build_model, find_node_cluster, load_catalog
from .release import CLUSTER_RELEASE_FILE, IMAGE_RELEASE_FILE, check_image_release, read_cluster_release, read_json_file
from .runner import Paths
from .validate import (
    ERROR,
    WARN,
    Finding,
    validate_add_node,
    validate_answer,
    validate_placement,
)

Run = Callable[[Sequence[str]], "tuple[int, str]"]


def default_run(cmd: Sequence[str]) -> tuple[int, str]:
    try:
        proc = subprocess.run(list(cmd), capture_output=True, text=True, timeout=30, check=False)
    except (FileNotFoundError, PermissionError):
        return 127, ""
    except subprocess.TimeoutExpired:
        return 124, ""
    return proc.returncode, proc.stdout


def read_remote_image_release(
    ip: str, key_file: str = SSH_KEY_FILE, user: str = ANSIBLE_USER, run: Run | None = None
) -> dict | None:
    """/etc/bp-image-release of a server through ssh (deploy key, no password prompt). None when unreachable."""
    cmd = [
        "ssh",
        "-i",
        key_file,
        "-o",
        "BatchMode=yes",
        "-o",
        "StrictHostKeyChecking=accept-new",
        "-o",
        "ConnectTimeout=10",
        f"{user}@{ip}",
        "cat",
        IMAGE_RELEASE_FILE,
    ]
    rc, out = (run or default_run)(cmd)
    if rc != 0:
        return None
    try:
        doc = json.loads(out)
    except ValueError:
        return None
    return doc if isinstance(doc, dict) else None


def _group_vars(paths: Paths) -> dict:
    try:
        doc = yaml.safe_load((paths.etc / "group_vars" / "all.yml").read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return {}
    return doc if isinstance(doc, dict) else {}


def check_add_node(
    paths: Paths,
    targets: list[str],
    answer: dict,
    *,
    current: dict | None = None,
    controller: str | None = None,
    image_release_file: str | None = None,
    placement: dict | None = None,
    catalog: Catalog | None = None,
    run: Run | None = None,
) -> list[Finding]:
    """V-01..V-30 on the answer, then V-27, V-32 and (with placement) V-31. All findings, never stops at the first."""
    cat = catalog if catalog is not None else load_catalog()
    findings = validate_answer(answer, None, cat)
    findings += validate_add_node(
        answer, targets, cat, current=current, controller=controller, pending=read_pending(paths)
    )
    release = read_cluster_release(paths.etc / Path(CLUSTER_RELEASE_FILE).name)
    gv = _group_vars(paths)
    if image_release_file is not None:
        images = {t: read_json_file(image_release_file) for t in targets}
    else:
        key = gv.get("ansible_ssh_private_key_file") or SSH_KEY_FILE
        user = gv.get("ansible_user") or ANSIBLE_USER
        images = {}
        for t in targets:
            cluster = find_node_cluster(answer, t)
            model = build_model(answer, cat, cluster) if cluster else None
            host = model.host(t) if model else None
            images[t] = read_remote_image_release(host.ip, key, user, run) if host else None
    for target, image in images.items():
        if image is None and release is not None and image_release_file is None:
            # unreachable new server: the playbook (J00) reads the image again once it is up, so only warn here
            findings.append(
                Finding(
                    "V-32",
                    WARN,
                    f"hosts.{target}",
                    f"{target}의 이미지 릴리스를 SSH로 읽지 못해 BP 버전을 지금 비교하지 못했습니다.",
                    "새 VM이 켜져 있는지 확인하세요. 증설 작업(J00)이 다시 검사합니다.",
                    node=target,
                )
            )
            continue
        for f in check_image_release(release, image):
            findings.append(Finding(f.rule_id, f.level, f.path, f"{target}: {f.message}", f.hint, node=target))
    if placement:
        findings += validate_placement(answer, placement, cat)
    return _dedupe(findings)


def _dedupe(findings: list[Finding]) -> list[Finding]:
    seen: set[tuple[str, str, str]] = set()
    out: list[Finding] = []
    for f in findings:
        key = (f.rule_id, f.path, f.message)
        if key not in seen:
            seen.add(key)
            out.append(f)
    return out


def has_error(findings: list[Finding]) -> bool:
    return any(f.level == ERROR for f in findings)


PENDING_FILE = "add-node-pending.json"


def read_pending(paths: Paths) -> list[str]:
    """Targets of an add-node whose inventory was written but whose playbook did not finish (a retry is allowed)."""
    try:
        doc = json.loads((paths.etc / PENDING_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    names = doc.get("targets") if isinstance(doc, dict) else None
    return [n for n in names if isinstance(n, str)] if isinstance(names, list) else []


def clear_pending(paths: Paths) -> None:
    try:
        (paths.etc / PENDING_FILE).unlink()
    except OSError:
        pass


def refresh_inventory(
    paths: Paths,
    answer: dict,
    node_name: str,
    catalog: Catalog | None = None,
    *,
    dest: Path | None = None,
    targets: Sequence[str] = (),
) -> None:
    """Store the updated answer file and rebuild inventory, group_vars and host_vars for the controller.

    With `dest` (--check) the files go to that directory only; answer.yaml, the pending marker and everything
    else under the controller's etc stay untouched.

    ansible-secrets.yml and the site fingerprint are kept as they are (the fingerprint cannot be recomputed
    without the passphrase; docs/open-items.md: adding a host changes the answer file content).
    """
    cat = catalog if catalog is not None else load_catalog()
    gv = _group_vars(paths)
    mongo_auth = None
    try:
        sec = yaml.safe_load((paths.etc / "ansible-secrets.yml").read_text(encoding="utf-8")) or {}
        mongo_auth = (sec.get("bp_secrets") or {}).get("mongo", {}).get("auth_enabled")
    except (OSError, yaml.YAMLError, AttributeError):
        pass
    secrets_input = {"mongo": {"auth_enabled": True}} if mongo_auth is True else None
    files = build_files(
        answer,
        node_name,
        cat,
        fingerprint=gv.get("bp_site_fingerprint"),
        force=gv.get("bp_force") or [],
        secrets_input=secrets_input,
    )
    dump = {"sort_keys": False, "allow_unicode": True, "default_flow_style": False}
    if dest is not None:
        write_inventory(dest, files, None)
        return
    atomic_write(paths.etc / "answer.yaml", yaml.safe_dump(answer, **dump), 0o600)
    atomic_write(paths.etc / PENDING_FILE, json.dumps({"targets": list(targets)}) + "\n", 0o600)
    write_inventory(paths.etc, files, None)
