"""D-43: the site passphrase written by the manager's seed ISO is read by bpdeploy.inputs (cross test)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from bpdeploy import inputs
from bpdeploy.errors import BpError

ROOT = Path(__file__).resolve().parent.parent.parent
ANSWER = {"schema_version": 1, "site": {"name": "acme"}}
PHRASE = "correct horse 암호 battery"


def _write(base: Path, files: dict[str, bytes]) -> Path:
    for name, data in files.items():
        (base / name).write_bytes(data)
    return base


def _seed(base: Path, passphrase: str) -> Path:
    return _write(
        base,
        {
            "meta-data": b"instance-id: bp-n1\nlocal-hostname: n1\n",
            "answer.yaml": b"schema_version: 1\n",
            "site-passphrase": (passphrase + "\n").encode("utf-8"),
        },
    )


def _collect(seed: Path):  # noqa: ANN202
    return inputs.collect_inputs(seed_dir=seed, ovf_xml=None, runner=lambda cmd: (1, ""), retries=1)


def test_passphrase_file_name_constant() -> None:
    assert inputs.SEED_PASSPHRASE_FILE == "site-passphrase"


def test_seed_passphrase_is_read_and_confirmed(tmp_path: Path) -> None:
    got = _collect(_seed(tmp_path, PHRASE))
    assert got.passphrase == PHRASE and got.passphrase_confirm == PHRASE
    assert got.sources["secrets"] == "passphrase"


def test_seed_and_ovf_passphrase_mismatch_is_code_3(tmp_path: Path) -> None:
    _seed(tmp_path, PHRASE)
    fake = inputs.OvfResult(answer={"schema_version": 1}, node={"node_name": "n1"}, passphrase="other")
    orig = inputs._gather_once

    def gather(runner, cat, seed_dir, ovf_xml, mount_failed):  # noqa: ANN001, ANN202
        seed, _ovf, origin = orig(runner, cat, seed_dir, ovf_xml, mount_failed)
        return seed, fake, origin

    mp = pytest.MonkeyPatch()
    try:
        mp.setattr(inputs, "_gather_once", gather)
        with pytest.raises(BpError) as err:
            _collect(tmp_path)
    finally:
        mp.undo()
    assert err.value.code == 3  # EXIT_NO_INPUT
    assert "other" not in err.value.format() and PHRASE not in err.value.format()


def test_cross_manager_seed_iso(tmp_path: Path) -> None:
    if sys.version_info < (3, 11):
        pytest.skip("manager requires Python 3.11")
    pytest.importorskip("pycdlib")
    sys.path.insert(0, str(ROOT))
    try:
        seediso = pytest.importorskip("manager.seediso")
    finally:
        sys.path.remove(str(ROOT))
    assert seediso.PASSPHRASE_FILE == inputs.SEED_PASSPHRASE_FILE
    iso = seediso.build_seed_iso("n1", {"schema_version": 1}, None, PHRASE)
    for name, data in seediso.read_seed_iso(iso).items():
        (tmp_path / name).write_bytes(data)
    got = _collect(tmp_path)
    assert got.passphrase == PHRASE and got.passphrase_confirm == PHRASE and got.node_name == "n1"
