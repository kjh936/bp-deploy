"""bpdeploy.derive: site passphrase -> master key -> item values, and the site fingerprint.

Public API (the deploy manager uses the same functions, so both sides compute the same values):
    derive_master_key(passphrase, site_name, *, n=SCRYPT_N) -> bytes
        Scrypt(passphrase, salt="bp-deploy/v1/" + site_name, n=2^17, r=8, p=1, length=32)
    derive_item(master_key, site_name, item, length=32, *, cluster=None) -> bytes
        HKDF-SHA256(master_key, salt=site_name, info="bp-deploy/v1/<item>")
        schema v2 (cluster given): info = "bp-deploy/v2/<cluster>/<item>"
    derive_alnum(master_key, site_name, item, length=32, *, cluster=None) -> str      (A-Za-z0-9)
    derive_hex(master_key, site_name, item, length=32, *, cluster=None) -> str        (hex of length/2 bytes)
    derive_ssh_keypair(master_key, site_name, *, cluster=None) -> (private_openssh_pem, public_line)
    derive_secrets(master_key, site_name, *, cluster=None) -> dict      (the bp_secrets structure)
    merge_secrets(derived, provided) -> dict    (values in secrets.input.yaml win over derived ones)
    secrets_from_input(provided) -> dict        (no passphrase: defaults + provided values only)
    common_part(answer) -> bytes                (canonical bytes of the site-common answer)
    site_fingerprint(answer, master_key=None) -> str
        first 8 hex chars of HMAC-SHA256(master_key, b"fingerprint" + common_part(answer)).
        Without a master key (secrets-file path, no passphrase) the plain SHA-256 of the same bytes is used.

The passphrase, the master key and derived values must never be logged or printed.
"""

from __future__ import annotations

import base64
import copy
import hashlib
import hmac
import json
import string
import struct
from typing import Any

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

SCRYPT_N = 2**17
SCRYPT_R = 8
SCRYPT_P = 1
MASTER_KEY_LENGTH = 32
SALT_PREFIX = "bp-deploy/v1/"
ALNUM = string.ascii_letters + string.digits
SSH_KEY_COMMENT = "bp-deploy"

# item name -> (kind, size) for derived values. kind: alnum | hex | b64 | ssh
ITEM_NAMES = {
    "mariadb.root": ("alnum", 32),
    "mariadb.super": ("alnum", 32),
    "mariadb.readerwriter": ("alnum", 32),
    "mariadb.replicator": ("alnum", 32),
    "mongo.password": ("alnum", 32),
    "mongo.keyfile": ("b64", 96),
    "redis.password": ("alnum", 32),
    "redis.admin_password": ("alnum", 32),
    "users_auth.enc_key": ("hex", 64),
    "keepalived.auth_pass": ("alnum", 8),  # [추정] keepalived limit
    "deploy_ssh.ed25519": ("ssh", 32),
    "elastic.elastic_sync_password": ("alnum", 32),
}

DEFAULT_MONGO_USER = "dbuser"
DEFAULT_REDIS_USER = "bpuser"
DEFAULT_REDIS_ADMIN = "bpadmin"


def derive_master_key(passphrase: str, site_name: str, *, n: int = SCRYPT_N) -> bytes:
    """Scrypt master key. The n parameter exists only so unit tests can run fast; production uses 2^17."""
    salt = (SALT_PREFIX + site_name).encode("utf-8")
    kdf = Scrypt(salt=salt, length=MASTER_KEY_LENGTH, n=n, r=SCRYPT_R, p=SCRYPT_P)
    return kdf.derive(passphrase.encode("utf-8"))


def _info(item: str, cluster: str | None) -> bytes:
    if cluster is None:
        return ("bp-deploy/v1/" + item).encode("utf-8")
    return (f"bp-deploy/v2/{cluster}/{item}").encode()


def derive_item(master_key: bytes, site_name: str, item: str, length: int = 32, *, cluster: str | None = None) -> bytes:
    hkdf = HKDF(algorithm=hashes.SHA256(), length=length, salt=site_name.encode("utf-8"), info=_info(item, cluster))
    return hkdf.derive(master_key)


def derive_alnum(master_key: bytes, site_name: str, item: str, length: int = 32, *, cluster: str | None = None) -> str:
    """Alphanumeric string without modulo bias: bytes >= 248 are skipped (248 = 4 * 62)."""
    stream = derive_item(master_key, site_name, item, max(128, length * 4), cluster=cluster)
    out = [ALNUM[b % 62] for b in stream if b < 248]
    if len(out) < length:  # probability below 2^-100 for length <= 32
        raise ValueError(f"not enough entropy bytes for {item}")
    return "".join(out[:length])


def derive_hex(master_key: bytes, site_name: str, item: str, length: int = 64, *, cluster: str | None = None) -> str:
    return derive_item(master_key, site_name, item, (length + 1) // 2, cluster=cluster).hex()[:length]


def _ssh_string(data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + data


def openssh_ed25519(seed: bytes, comment: str = SSH_KEY_COMMENT) -> tuple[str, str]:
    """Deterministic OpenSSH ed25519 key pair from a 32-byte seed.

    cryptography's own OpenSSH serializer inserts a random check value; building the container here
    keeps the key file byte-identical on every VM.
    """
    key = Ed25519PrivateKey.from_private_bytes(seed)
    pub = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    pubblob = _ssh_string(b"ssh-ed25519") + _ssh_string(pub)
    check = hashlib.sha256(seed).digest()[:4]
    priv = check + check + pubblob + _ssh_string(seed + pub) + _ssh_string(comment.encode("utf-8"))
    pad = (-len(priv)) % 8
    priv += bytes(range(1, pad + 1))
    blob = b"openssh-key-v1\x00" + _ssh_string(b"none") + _ssh_string(b"none") + _ssh_string(b"") + struct.pack(">I", 1)
    blob += _ssh_string(pubblob) + _ssh_string(priv)
    b64 = base64.b64encode(blob).decode("ascii")
    lines = [b64[i : i + 70] for i in range(0, len(b64), 70)]
    pem = "-----BEGIN OPENSSH PRIVATE KEY-----\n" + "\n".join(lines) + "\n-----END OPENSSH PRIVATE KEY-----\n"
    pub_line = "ssh-ed25519 {} {}".format(base64.b64encode(pubblob).decode("ascii"), comment)
    return pem, pub_line


def derive_ssh_keypair(master_key: bytes, site_name: str, *, cluster: str | None = None) -> tuple[str, str]:
    seed = derive_item(master_key, site_name, "deploy_ssh.ed25519", 32, cluster=cluster)
    return openssh_ed25519(seed)


def derive_value(master_key: bytes, site_name: str, item: str, *, cluster: str | None = None) -> str:
    kind, size = ITEM_NAMES[item]
    if kind == "alnum":
        return derive_alnum(master_key, site_name, item, size, cluster=cluster)
    if kind == "hex":
        return derive_hex(master_key, site_name, item, size, cluster=cluster)
    if kind == "b64":
        # mongod keyfile content is base64 text; keyfile_b64 is that text, base64-encoded once more.
        raw = derive_item(master_key, site_name, item, size, cluster=cluster)
        keyfile_text = base64.b64encode(raw)
        return base64.b64encode(keyfile_text).decode("ascii")
    raise ValueError(f"use derive_ssh_keypair for {item}")


def derive_secrets(master_key: bytes, site_name: str, *, cluster: str | None = None) -> dict:
    """The full bp_secrets structure with every derivable value filled. PEM keys and server_pem stay empty."""

    def v(item: str) -> str:
        return derive_value(master_key, site_name, item, cluster=cluster)

    private_key, public_key = derive_ssh_keypair(master_key, site_name, cluster=cluster)
    return {
        "mariadb": {
            "root_password": v("mariadb.root"),
            "super_password": v("mariadb.super"),
            "readerwriter_password": v("mariadb.readerwriter"),
            "replicator_password": v("mariadb.replicator"),
        },
        "mongo": {
            "auth_enabled": False,
            "user": DEFAULT_MONGO_USER,
            "password": v("mongo.password"),
            "keyfile_b64": v("mongo.keyfile"),
        },
        "redis": {
            "username": DEFAULT_REDIS_USER,
            "password": v("redis.password"),
            "admin_username": DEFAULT_REDIS_ADMIN,
            "admin_password": v("redis.admin_password"),
        },
        "users_auth": {"enc_key": v("users_auth.enc_key"), "private_key_pem": "", "public_key_pem": ""},
        "tls": {"server_pem": ""},
        "keepalived": {"auth_pass": v("keepalived.auth_pass")},
        "deploy_ssh": {"private_key": private_key, "public_key": public_key},
        "elastic": {"elastic_sync_password": v("elastic.elastic_sync_password")},
    }


def empty_secrets() -> dict:
    """Skeleton with defaults and no secret values (secrets-file path without passphrase)."""
    return {
        "mariadb": {"root_password": "", "super_password": "", "readerwriter_password": "", "replicator_password": ""},
        "mongo": {"auth_enabled": False, "user": DEFAULT_MONGO_USER, "password": "", "keyfile_b64": ""},
        "redis": {
            "username": DEFAULT_REDIS_USER,
            "password": "",
            "admin_username": DEFAULT_REDIS_ADMIN,
            "admin_password": "",
        },
        "users_auth": {"enc_key": "", "private_key_pem": "", "public_key_pem": ""},
        "tls": {"server_pem": ""},
        "keepalived": {"auth_pass": ""},
        "deploy_ssh": {"private_key": "", "public_key": ""},
        "elastic": {"elastic_sync_password": ""},
    }


def merge_secrets(derived: dict, provided: dict | None) -> dict:
    """Overlay secrets.input.yaml values on derived ones (empty string or None = not set; unknown keys dropped)."""
    out = copy.deepcopy(derived)
    if not isinstance(provided, dict):
        return out
    for section, keys in out.items():
        src = provided.get(section)
        if not isinstance(src, dict):
            continue
        for key in keys:
            val = src.get(key)
            if val is None or (isinstance(val, str) and not val.strip()):
                continue
            if isinstance(keys[key], bool):
                if isinstance(val, bool):
                    keys[key] = val
            elif isinstance(val, str):  # non-strings are V-17 errors, never coerced
                keys[key] = val
    return out


def secrets_from_input(provided: dict | None) -> dict:
    return merge_secrets(empty_secrets(), provided)


# ----- site fingerprint -----


def common_part(answer: dict) -> bytes:
    """Canonical bytes of the answer without node-specific values.

    Node-specific values (bp.hostname, bp.ip, ... = this VM's identity) are not part of the answer
    structure; a top-level `node` key, if present, is removed. Key order and whitespace do not matter.
    """
    data = {k: v for k, v in answer.items() if k != "node"}
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str).encode("utf-8")


def site_fingerprint(answer: dict, master_key: bytes | None = None) -> str:
    payload = b"fingerprint" + common_part(answer)
    if master_key is None:
        return hashlib.sha256(payload).hexdigest()[:8]
    return hmac.new(master_key, payload, hashlib.sha256).hexdigest()[:8]


def passphrase_master_key(passphrase: Any, site_name: str) -> bytes:
    """Convenience wrapper that rejects empty input before the expensive Scrypt call."""
    if not isinstance(passphrase, str) or not passphrase:
        raise ValueError("empty passphrase")
    return derive_master_key(passphrase, site_name)
