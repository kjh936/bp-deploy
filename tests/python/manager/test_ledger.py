# ruff: noqa: E501  (Korean strings and long literals)
import json

import pytest

from manager.errors import ManagerError
from manager.ledger import Ledger


def test_start_add_update_and_file_shape(tmp_path):
    led = Ledger(tmp_path)
    assert led.read() is None
    data = led.start("acme-seoul")
    assert data["schema_version"] == 1 and data["project"] == "acme-seoul" and data["cluster_join_started"] is False
    rid = led.add("vm", "kvm-01", "bp-db1", "", "pool:default", "db1")
    saved = json.loads((tmp_path / "deploy-ledger.json").read_text(encoding="utf-8"))
    assert saved["resources"][0] == {
        "id": "r-0001", "kind": "vm", "hypervisor_id": "kvm-01", "name": "bp-db1", "ref": "", "location": "pool:default",
        "slot": "db1", "created_at": saved["resources"][0]["created_at"], "state": "creating", "added_by": "deploy",
    }  # fmt: skip
    led.update(rid, state="created", ref="uuid-1")
    assert led.find("kvm-01", "vm", "bp-db1")["ref"] == "uuid-1"
    assert led.find("kvm-01", "vm", "bp-other") is None  # lookups never match by name alone across kinds


def test_no_temp_files_are_left_behind(tmp_path):
    led = Ledger(tmp_path)
    led.start("p")
    led.add("disk", "kvm-01", "d", "/x.qcow2", "pool:default", "db1")
    assert sorted(p.name for p in tmp_path.iterdir()) == ["deploy-ledger.json"]


def test_new_deploy_cannot_overwrite_live_resources(tmp_path):
    led = Ledger(tmp_path)
    led.start("p")
    rid = led.add("vm", "kvm-01", "bp-db1", "u", "pool:default", "db1", state="created")
    with pytest.raises(ManagerError) as e:
        led.start("p")
    assert e.value.status == 409 and e.value.code == "ledger_not_empty"
    led.update(rid, state="deleted")
    assert led.start("p")["resources"] == []  # everything was deleted: a new deploy may begin


def test_secret_values_never_reach_the_file(tmp_path):
    led = Ledger(tmp_path, lambda: ["Hv-Secret-pw-1"])
    led.start("p")
    with pytest.raises(ManagerError):
        led.add("vm", "kvm-01", "bp-Hv-Secret-pw-1", "", "pool:default", "db1")
    assert "Hv-Secret-pw-1" not in (tmp_path / "deploy-ledger.json").read_text(encoding="utf-8")


def test_cluster_join_flag_and_bad_file(tmp_path):
    led = Ledger(tmp_path)
    with pytest.raises(ManagerError):
        led.set_cluster_join_started()
    led.start("p")
    led.set_cluster_join_started()
    assert led.read()["cluster_join_started"] is True
    (tmp_path / "deploy-ledger.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(ManagerError) as e:
        led.read()
    assert e.value.code == "bad_ledger"


def test_unknown_kind_is_a_programming_error(tmp_path):
    led = Ledger(tmp_path)
    led.start("p")
    with pytest.raises(ValueError):
        led.add("network", "kvm-01", "x", "r", "l", None)
