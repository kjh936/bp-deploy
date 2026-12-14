"""NoCloud-format seed ISO built in memory with pycdlib (design "KVM: NoCloud 형식 seed ISO").

Volume label `cidata`; files meta-data, user-data, answer.yaml and optional secrets files. cloud-init is not
installed in the image, only the format is shared. Same layout as tools/make-seed-iso.
Nothing is written to disk and no secret goes on a command line.
"""

from __future__ import annotations

import io

import pycdlib
import yaml

VOLUME_LABEL = "cidata"
USER_DATA = "#cloud-config\n"
# TODO(lead): bpdeploy/inputs.py does not read a passphrase from the seed ISO yet (only OVF bp.site_passphrase).
# The manager writes it to this file until the input tool reads it (see report, "리드 요청").
PASSPHRASE_FILE = "site-passphrase"


def meta_data(name: str, serial: int = 1) -> str:
    return f"instance-id: {name}-{serial:04d}\nlocal-hostname: {name}\n"


# ISO 9660 level 3 names (8.3 style); the real names are Rock Ridge and Joliet entries.
ISO_NAMES = {
    "meta-data": "METADATA.;1",
    "user-data": "USERDATA.;1",
    "answer.yaml": "ANSWER.YML;1",
    "secrets.input.yaml": "SECRETS.YML;1",
    PASSPHRASE_FILE: "SITEPASS.;1",
}


def build_seed_iso(
    node_name: str,
    answer: dict,
    secrets_input: dict | None = None,
    passphrase: str | None = None,
) -> bytes:
    """Return the ISO image bytes for one VM."""
    files: dict[str, bytes] = {
        "meta-data": meta_data(node_name).encode("utf-8"),
        "user-data": USER_DATA.encode("utf-8"),
        "answer.yaml": yaml.safe_dump(answer, sort_keys=False, allow_unicode=True).encode("utf-8"),
    }
    if secrets_input is not None:
        files["secrets.input.yaml"] = yaml.safe_dump(secrets_input, sort_keys=False).encode("utf-8")
    if passphrase:
        files[PASSPHRASE_FILE] = passphrase.encode("utf-8")
    iso = pycdlib.PyCdlib()
    iso.new(interchange_level=3, joliet=3, rock_ridge="1.09", vol_ident=VOLUME_LABEL)
    for name, data in files.items():
        iso_path = "/" + ISO_NAMES[name]
        iso.add_fp(io.BytesIO(data), len(data), iso_path, rr_name=name, joliet_path="/" + name)
    out = io.BytesIO()
    iso.write_fp(out)
    iso.close()
    return out.getvalue()


def read_seed_iso(data: bytes) -> dict[str, bytes]:
    """Read the files back (used by tests and by the self check before upload)."""
    iso = pycdlib.PyCdlib()
    iso.open_fp(io.BytesIO(data))
    out: dict[str, bytes] = {}
    try:
        for child in iso.list_children(joliet_path="/"):
            if child is None or child.is_dir() or child.is_dot() or child.is_dotdot():
                continue
            name = child.file_identifier().decode("utf-16_be")
            buf = io.BytesIO()
            iso.get_file_from_iso_fp(buf, joliet_path="/" + name)
            out[name] = buf.getvalue()
        label = iso.pvd.volume_identifier.decode("ascii").strip()
    finally:
        iso.close()
    out["__label__"] = label.encode("ascii")
    return out
