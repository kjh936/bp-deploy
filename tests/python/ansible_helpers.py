"""Shared helpers for the ansible-based tests (bp_state callback, cluster-join): a fake /etc/bp-deploy and
/var/lib/bp-deploy in a temp directory and a runner for ansible-playbook with the callback enabled."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
ANSIBLE_CFG = ROOT / "ansible" / "ansible.cfg"
CALLBACK_FILE = ROOT / "ansible" / "callback_plugins" / "bp_state.py"

SECRET_DB = "Zq7-fake-db-password-0001"
SECRET_REDIS = "Zq7-fake-redis-password-0002"
SECRET_PEM_BODY = "MIIFAKEPEMBODYLINE0123456789abcdef"
SECRET_PEM = "-----BEGIN PRIVATE KEY-----\n" + SECRET_PEM_BODY + "\n-----END PRIVATE KEY-----"
ALL_SECRETS = [SECRET_DB, SECRET_REDIS, SECRET_PEM_BODY]


def _load_callback_module():
    spec = importlib.util.spec_from_file_location("bp_state_under_test", CALLBACK_FILE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


bp_state = _load_callback_module()


class Env:
    """A fake /etc/bp-deploy, /var/lib/bp-deploy, console and issue in a temp directory."""

    def __init__(self, base: Path) -> None:
        self.base = base
        self.etc = base / "etc"
        self.var = base / "var"
        self.log = base / "log" / "run.log"
        self.console = base / "console"
        self.issue = base / "issue"
        self.release = base / "bp-image-release"
        self.work = base / "work"
        for d in (self.etc / "group_vars", self.var, self.work, self.log.parent):
            d.mkdir(parents=True)
        self.issue.write_text("Oracle Linux Server\n\\S \\r\n", encoding="utf-8")
        (self.etc / "node.env").write_text("NODE_NAME=bp-db1\n", encoding="utf-8")
        (self.etc / "answer.yaml").write_text("site: {name: acme}\n", encoding="utf-8")
        (self.etc / "group_vars" / "all.yml").write_text(
            "bp_site_name: acme-seoul\nbp_cluster_name: default\nbp_site_fingerprint: 3fa91c0d\n", encoding="utf-8"
        )
        secrets = {
            "bp_secrets": {
                "mariadb": {"root_password": SECRET_DB},
                "redis": {"password": SECRET_REDIS},
                "tls": {"server_pem": SECRET_PEM},
            }
        }
        (self.etc / "ansible-secrets.yml").write_text(yaml.safe_dump(secrets), encoding="utf-8")
        self.release.write_text(
            json.dumps({"bp_version": "5.1.0", "image_name": "bp-5.1.0-ol9.6-b03", "build": "b03"}), encoding="utf-8"
        )

    def environ(self) -> dict:
        env = dict(os.environ)
        env.update(
            {
                "ANSIBLE_CONFIG": str(ANSIBLE_CFG),
                "ANSIBLE_LOG_PATH": str(self.log),
                "ANSIBLE_FORCE_COLOR": "0",
                "ANSIBLE_LOCALHOST_WARNING": "False",
                "ANSIBLE_INVENTORY_UNPARSED_WARNING": "False",
                "BP_ETC_DIR": str(self.etc),
                "BP_VAR_DIR": str(self.var),
                "BP_CONSOLE_PATH": str(self.console),
                "BP_ISSUE_PATH": str(self.issue),
                "BP_IMAGE_RELEASE_FILE": str(self.release),
                "BP_LOG_FILE": str(self.log),
                "BP_RUN_STARTED": "2026-12-14T13:04:01+09:00",
            }
        )
        env.pop("BP_PHASE", None)
        env.pop("BP_CHECK_MODE", None)
        return env

    def run(self, playbook_text: str, *args: str, name: str = "cluster-join", extra_env: dict | None = None):
        path = self.work / (name + ".yml")
        path.write_text(playbook_text, encoding="utf-8")
        env = self.environ()
        env.update(extra_env or {})
        return subprocess.run(  # noqa: S603
            ["ansible-playbook", "-i", "localhost,", "-c", "local", str(path), *args],  # noqa: S607
            env=env,
            cwd=str(self.work),
            capture_output=True,
            text=True,
            check=False,
        )

    def run_cluster_join(
        self, inventory: dict, *args: str, extra_vars: dict | None = None, extra_env: dict | None = None
    ) -> subprocess.CompletedProcess:
        """Run the real ansible/playbooks/cluster-join.yml with an inventory built by the test."""
        inv = self.work / "inventory.yml"
        inv.write_text(yaml.safe_dump(inventory), encoding="utf-8")
        variables = {"bp_join_secrets_file": str(self.etc / "ansible-secrets.yml"), "bp_force": []}
        variables.update(extra_vars or {})
        env = self.environ()
        env.update(extra_env or {})
        return subprocess.run(  # noqa: S603
            [  # noqa: S607
                "ansible-playbook",
                "-i",
                str(inv),
                str(ROOT / "ansible" / "playbooks" / "cluster-join.yml"),
                "-e",
                json.dumps(variables),
                *args,
            ],
            env=env,
            cwd=str(self.work),
            capture_output=True,
            text=True,
            check=False,
        )

    def state(self, step: str) -> dict:
        return json.loads((self.var / "state" / (step + ".json")).read_text(encoding="utf-8"))

    def has_state(self, step: str) -> bool:
        return (self.var / "state" / (step + ".json")).exists()

    def report(self) -> dict:
        return json.loads((self.var / "report.json").read_text(encoding="utf-8"))

    def all_output_files(self, log: Path | None = None) -> str:
        parts = []
        for p in [log or self.log, self.console, self.issue, self.var / "report.json"]:
            if p.exists():
                parts.append(p.read_text(encoding="utf-8"))
        for p in sorted((self.var / "state").glob("*.json")):
            parts.append(p.read_text(encoding="utf-8"))
        return "\n".join(parts)
