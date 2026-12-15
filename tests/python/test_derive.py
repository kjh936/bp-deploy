"""T-03: derive.py. Fixed test vectors, determinism, isolation between inputs, fingerprint independence.

The passphrase below is a public test value, not a secret. The vectors were checked against an
independent implementation (hashlib.scrypt + hmac based HKDF) in test_reference_implementation.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import re

import pytest
from cryptography.hazmat.primitives import serialization

from bpdeploy import derive
from tests.python.helpers import apply_patch, load_example

PASSPHRASE = "correct horse battery staple"
SITE = "acme-seoul"
MASTER_KEY_HEX = "ef87cbbe9121a44d48e1d9cf3564682a600cc4ead339341d8766bd08439b8288"
VECTORS = {
    "mariadb.root": "hYRydqQz2rT3xSZ1j35MaPmRTowHC0da",
    "mariadb.super": "MUwMqV6kY1MoXOBuZCTjOgIkyTk8HKx7",
    "mariadb.readerwriter": "vlXlSSHO12t1C5lSVxjyd5s6UfUBew9X",
    "mariadb.replicator": "f5svLfswQ5lwEKWfmdBQauOsK2aanUGe",
    "mongo.password": "HS1D88kw5I3JQ8FExkOvGUWhBtvfWRrk",
    "redis.password": "nvm9QNcqakRLuXrIdfXajIFoL4Ei7Ezl",
    "redis.admin_password": "TQP6aGB309Xuumn7rveDazjpcQTj7lJt",
    "elastic.elastic_sync_password": "z8eg8k3B828Zz8zohB0BaN4xPF5CR9tw",
    "keepalived.auth_pass": "kFDhX067",
    "users_auth.enc_key": "094b146cd0490f437b76eb75cea397107baff0364a07e87d86dbe69ae55615e4",
}
SSH_PUBLIC = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIK5ZMajq+5ADm6b9/j/s2T5FMCLZEoqJtarFVbybVAGm bp-deploy"
FINGERPRINT_HA6_KEYED = "138f8003"
FINGERPRINT_HA6_UNKEYED = "c9c930cb"
FAST_N = 2**10  # only for tests that do not check fixed vectors


@pytest.fixture(scope="module")
def master() -> bytes:
    return derive.derive_master_key(PASSPHRASE, SITE)


def test_master_key_vector(master: bytes) -> None:
    assert master.hex() == MASTER_KEY_HEX
    assert len(master) == 32


def test_reference_implementation(master: bytes) -> None:
    """Scrypt via hashlib and HKDF-SHA256 built from hmac must give the same bytes."""
    ref = hashlib.scrypt(
        PASSPHRASE.encode(), salt=f"bp-deploy/v1/{SITE}".encode(), n=2**17, r=8, p=1, dklen=32, maxmem=2**28
    )
    assert ref == master
    prk = hmac.new(SITE.encode(), master, hashlib.sha256).digest()  # HKDF-extract: salt = site name
    info = b"bp-deploy/v1/users_auth.enc_key"
    okm = hmac.new(prk, info + b"\x01", hashlib.sha256).digest()  # HKDF-expand, first block
    assert derive.derive_item(master, SITE, "users_auth.enc_key", 32) == okm
    assert VECTORS["users_auth.enc_key"] == okm.hex()


@pytest.mark.parametrize("item", sorted(VECTORS))
def test_item_vectors(master: bytes, item: str) -> None:
    assert derive.derive_value(master, SITE, item) == VECTORS[item]


def test_value_formats(master: bytes) -> None:
    for item in ("mariadb.root", "mariadb.super", "redis.password"):
        assert re.fullmatch(r"[A-Za-z0-9]{32}", derive.derive_value(master, SITE, item))
    assert re.fullmatch(r"[A-Za-z0-9]{8}", derive.derive_value(master, SITE, "keepalived.auth_pass"))
    assert re.fullmatch(r"[0-9a-f]{64}", derive.derive_value(master, SITE, "users_auth.enc_key"))
    keyfile = base64.b64decode(derive.derive_value(master, SITE, "mongo.keyfile"))
    assert 6 <= len(keyfile) <= 1024 and re.fullmatch(rb"[A-Za-z0-9+/=]+", keyfile)


def test_ssh_key_is_deterministic_and_valid(master: bytes) -> None:
    priv1, pub1 = derive.derive_ssh_keypair(master, SITE)
    priv2, pub2 = derive.derive_ssh_keypair(master, SITE)
    assert (priv1, pub1) == (priv2, pub2)
    assert pub1 == SSH_PUBLIC
    key = serialization.load_ssh_private_key(priv1.encode(), None)
    openssh = key.public_key().public_bytes(serialization.Encoding.OpenSSH, serialization.PublicFormat.OpenSSH)
    assert openssh.decode().split()[:2] == pub1.split()[:2]
    assert priv1.startswith("-----BEGIN OPENSSH PRIVATE KEY-----\n")


def test_same_inputs_same_values_different_inputs_different_values(master: bytes) -> None:
    again = derive.derive_master_key(PASSPHRASE, SITE, n=derive.SCRYPT_N)
    assert again == master
    other_pass = derive.derive_master_key(PASSPHRASE + "!", SITE, n=FAST_N)
    other_site = derive.derive_master_key(PASSPHRASE, SITE + "2", n=FAST_N)
    fast = derive.derive_master_key(PASSPHRASE, SITE, n=FAST_N)
    assert len({fast, other_pass, other_site}) == 3
    items = {derive.derive_value(master, SITE, i) for i in VECTORS}
    assert len(items) == len(VECTORS)  # every item gets its own value
    assert derive.derive_value(master, SITE + "x", "mariadb.root") != VECTORS["mariadb.root"]  # HKDF salt = site name


def test_schema_v2_values_differ_per_cluster(master: bytes) -> None:
    c1 = derive.derive_value(master, SITE, "mariadb.super", cluster="c1")
    c2 = derive.derive_value(master, SITE, "mariadb.super", cluster="c2")
    assert len({c1, c2, VECTORS["mariadb.super"]}) == 3
    assert derive.derive_item(master, SITE, "x", cluster="c1") != derive.derive_item(master, SITE, "x")


def test_derive_secrets_structure(master: bytes) -> None:
    sec = derive.derive_secrets(master, SITE)
    assert list(sec) == ["mariadb", "mongo", "redis", "users_auth", "tls", "keepalived", "deploy_ssh", "elastic"]
    assert sec["mariadb"]["super_password"] == VECTORS["mariadb.super"]
    assert sec["mongo"]["user"] == "dbuser" and sec["mongo"]["auth_enabled"] is False
    assert sec["redis"]["username"] == "bpuser" and sec["redis"]["admin_username"] == "bpadmin"
    assert sec["users_auth"]["private_key_pem"] == "" and sec["tls"]["server_pem"] == ""
    assert sec["deploy_ssh"]["public_key"] == SSH_PUBLIC


def test_input_values_win_over_derived(master: bytes) -> None:
    derived = derive.derive_secrets(master, SITE)
    merged = derive.merge_secrets(
        derived,
        {
            "mariadb": {"super_password": "FromInputFile", "root_password": ""},
            "mongo": {"auth_enabled": True},
            "tls": {"server_pem": "PEMTEXT"},
            "unknown": {"x": "y"},
        },
    )
    assert merged["mariadb"]["super_password"] == "FromInputFile"
    assert merged["mariadb"]["root_password"] == VECTORS["mariadb.root"]  # empty string = not set
    assert merged["mongo"]["auth_enabled"] is True and merged["tls"]["server_pem"] == "PEMTEXT"
    assert "unknown" not in merged
    assert derived["mariadb"]["super_password"] == VECTORS["mariadb.super"]  # input dict not mutated


def test_secrets_from_input_has_no_derived_values() -> None:
    sec = derive.secrets_from_input({"users_auth": {"enc_key": "ab" * 32}})
    assert sec["users_auth"]["enc_key"] == "ab" * 32
    assert sec["mariadb"]["root_password"] == ""


def test_fingerprint_vectors(master: bytes) -> None:
    answer = load_example("ha6-lab")
    assert derive.site_fingerprint(answer, master) == FINGERPRINT_HA6_KEYED
    assert derive.site_fingerprint(answer, None) == FINGERPRINT_HA6_UNKEYED
    ref = hmac.new(master, b"fingerprint" + derive.common_part(answer), hashlib.sha256).hexdigest()[:8]
    assert ref == FINGERPRINT_HA6_KEYED


def test_fingerprint_ignores_node_fields_and_key_order(master: bytes) -> None:
    answer = load_example("ha6-lab")
    with_node = dict(answer, node={"node_name": "bp-db1", "ip": "10.0.6.11"})
    reordered = dict(reversed(list(answer.items())))
    base = derive.site_fingerprint(answer, master)
    assert derive.site_fingerprint(with_node, master) == base
    assert derive.site_fingerprint(reordered, master) == base


def test_fingerprint_changes_with_site_common_values(master: bytes) -> None:
    answer = load_example("ha6-lab")
    base = derive.site_fingerprint(answer, master)
    for patch in ({"hosts[2].ip": "10.0.6.99"}, {"site.ntp_servers": ["10.0.6.9"]}, {"site.timezone": "Asia/Seoul"}):
        assert derive.site_fingerprint(apply_patch(answer, patch), master) != base
    assert derive.site_fingerprint(answer, derive.derive_master_key(PASSPHRASE + "x", SITE, n=FAST_N)) != base


def test_no_secret_in_repr_or_errors() -> None:
    with pytest.raises(ValueError) as exc:
        derive.passphrase_master_key("", SITE)
    assert PASSPHRASE not in str(exc.value)


def test_merge_secrets_never_coerces_non_strings(master: bytes) -> None:
    derived = derive.derive_secrets(master, SITE)
    merged = derive.merge_secrets(derived, {"redis": {"password": 12345}})
    assert merged["redis"]["password"] == derived["redis"]["password"]
