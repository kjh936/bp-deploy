"""Shared helpers for the bpdeploy unit tests (fixtures, patches, fake secrets, fake certificates)."""

from __future__ import annotations

import copy
import datetime
import re
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]
EXAMPLES = ROOT / "examples"
FIXTURES = Path(__file__).resolve().parent / "fixtures"
DELETE = "__delete__"

_TOKEN = re.compile(r"([^.\[\]]+)|\[(\d+)\]")


def load_example(name: str) -> dict:
    with (EXAMPLES / (f"answer-{name}.yaml")).open(encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def _tokens(path: str) -> list[Any]:
    out: list[Any] = []
    for key, idx in _TOKEN.findall(path):
        out.append(int(idx) if idx else key)
    return out


def apply_patch(doc: dict, patch: dict | None) -> dict:
    """Return a deep copy of doc with `a.b[0].c: value` style patches applied. Value "__delete__" removes the key."""
    out = copy.deepcopy(doc)
    for path, value in (patch or {}).items():
        toks = _tokens(path)
        cur = out
        for tok in toks[:-1]:
            cur = cur[tok]
        last = toks[-1]
        if value == DELETE:
            if isinstance(cur, dict):
                cur.pop(last, None)
            else:
                del cur[last]
        elif isinstance(cur, list) and last == len(cur):
            cur.append(value)  # index == length appends (e.g. hosts[16] adds a 17th host)
        else:
            cur[last] = value
    return out


def make_pem(common_name: str, with_key: bool = True) -> str:
    """Throw-away self-signed certificate (+ private key) for tests, generated on the fly."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common_name)])
    now = datetime.datetime(2026, 1, 1)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(1)
        .not_valid_before(now)
        .not_valid_after(now + datetime.timedelta(days=3650))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(common_name)]), critical=False)
        .sign(key, hashes.SHA256())
    )
    pem = ""
    if with_key:
        pem += key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        ).decode("ascii")
    pem += cert.public_bytes(serialization.Encoding.PEM).decode("ascii")
    return pem


def base_secrets() -> dict:
    """A complete, valid secrets.input.yaml structure with obviously fake values (no real secrets)."""
    return {
        "mariadb": {
            "root_password": "FakeRoot0000000000000000000001",
            "super_password": "FakeSuper000000000000000000002",
            "readerwriter_password": "FakeReadWrite0000000000000003",
            "replicator_password": "FakeReplica00000000000000000004",
        },
        "mongo": {"auth_enabled": False, "user": "dbuser", "password": "", "keyfile_b64": ""},
        "redis": {
            "username": "bpuser",
            "password": "FakeRedis00000000000000000005",
            "admin_username": "bpadmin",
            "admin_password": "FakeRedisAdmin000000000000006",
        },
        "users_auth": {
            "enc_key": "0" * 63 + "7",
            "private_key_pem": "-----BEGIN PRIVATE KEY-----\nFAKE\n-----END PRIVATE KEY-----\n",
            "public_key_pem": "-----BEGIN PUBLIC KEY-----\nFAKE\n-----END PUBLIC KEY-----\n",
        },
        "tls": {"server_pem": "__PEM__:cc.example.com"},
        "keepalived": {"auth_pass": "Fake0008"},
        "deploy_ssh": {"private_key": "FAKE-PRIVATE", "public_key": "ssh-ed25519 FAKE bp-deploy"},
        "elastic": {"elastic_sync_password": "FakeElastic0000000000000000009"},
    }


def resolve_placeholders(secrets: dict) -> dict:
    """Replace `__PEM__:<cn>` and `__PEM_NOKEY__:<cn>` placeholders with generated certificates."""
    out = copy.deepcopy(secrets)
    for section in out.values():
        if not isinstance(section, dict):
            continue
        for key, val in list(section.items()):
            if isinstance(val, str) and val.startswith("__PEM__:"):
                section[key] = make_pem(val.split(":", 1)[1])
            elif isinstance(val, str) and val.startswith("__PEM_NOKEY__:"):
                section[key] = make_pem(val.split(":", 1)[1], with_key=False)
    return out
