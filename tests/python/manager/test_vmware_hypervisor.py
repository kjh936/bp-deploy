# ruff: noqa: E501
"""VMware implementation with fake pyVmomi managed objects (T-21 logic, T-23 safety). No network."""

from __future__ import annotations

import pytest
from pyVmomi import vim

from manager.errors import ManagerError
from manager.hypervisor.base import VmSpec
from manager.hypervisor.vmware import (
    cert_fingerprint,
    option_id,
    ova_option_ids,
    read_ova_descriptor,
    thumbprint_hex,
)

from .vmwarefake import FP, Cloud, make_hv, make_ova


def spec(tmp_path, mode="ovf_properties", slot="db1", hostname="bp-db1", data=300, **placement):
    pl = {"cluster": "c1", "datastore": "ds1", "network": "pg-mgmt", **placement}
    return VmSpec(
        slot=slot, hostname=hostname, vcpu=6, memory_gb=24, data_disk_gb=data, full_copy=False, placement=pl,
        image_ref=make_ova(tmp_path / "bp.ova"), topology="ha6-lab", input_mode=mode,
        properties={"bp.hostname": hostname, "bp.site_passphrase": "SECRET-PASSPHRASE-1"},
        seed_iso=b"ISO-BYTES" if mode == "seed_iso" else None,
    )  # fmt: skip


def test_fingerprint_helpers():
    fp = cert_fingerprint(b"abc")
    assert fp.startswith("SHA256:") and fp.count(":") == 32 and fp == fp.upper().replace("SHA256", "SHA256")
    assert len(thumbprint_hex(fp)) == 64 and ":" not in thumbprint_hex(fp)
    assert thumbprint_hex("SHA256:made-up") != "x" and thumbprint_hex("ssh-rsa") == ""


def test_probe_sends_no_credentials_and_connect_needs_trust():
    cloud = Cloud()
    hv, _, connects = make_hv(cloud, trusted=None)
    fp, kind = hv.probe_fingerprint()
    assert kind == "x509" and fp == cert_fingerprint(b"der-bytes") and connects == []
    with pytest.raises(ManagerError) as e:
        hv.info()
    assert e.value.code == "not_trusted" and connects == []


def test_info_and_inventory_vcenter():
    cloud = Cloud()
    hv, _, connects = make_hv(cloud)
    info = hv.info()
    assert connects == [("10.0.0.7", FP, "pw-secret-9")]
    assert info.standalone_esxi is False and info.cpu_avx is False  # esx2 has no AVX
    assert info.free_disk_gb == 500.0 and info.free_memory_gb == 2 * (256 - 64)
    inv = hv.inventory()
    assert inv["hosts"] == ["esx1", "esx2"] and inv["clusters"] == ["c1"] and inv["networks"] == ["pg-mgmt"]
    assert inv["datastores"] == [{"name": "ds1", "free_gb": 500.0}]


def test_info_standalone_esxi():
    hv, _, _ = make_hv(Cloud("esxi"))
    info = hv.info()
    assert info.standalone_esxi is True and info.cpu_avx is True


def test_ova_helpers(tmp_path):
    path = make_ova(tmp_path / "a.ova")
    assert "ha6-lab-db1" in ova_option_ids(read_ova_descriptor(path))
    assert option_id("single", "aio") == "single-aio"
    bad = tmp_path / "bad.ova"
    bad.write_bytes(b"not a tar")
    with pytest.raises(ManagerError) as e:
        read_ova_descriptor(str(bad))
    assert e.value.code == "bad_ova"
    no_opts = make_ova(tmp_path / "n.ova", options=[])
    hv, _, _ = make_hv(Cloud())
    with pytest.raises(ManagerError):
        hv.register_local_image(no_opts, "ds1", "0" * 64)
    assert hv.register_local_image(path, "ds1", "0" * 64) == path
    assert hv.has_image("ds1", "0" * 64) is True and hv.uploads_image is False


def test_create_vm_vcenter_ovf_properties(tmp_path):
    cloud = Cloud()
    hv, sent, _ = make_hv(cloud)
    created = []
    s = spec(tmp_path)
    ref = hv.create_vm(s, created.append)
    # import spec: deployment option, OVF properties, network mapping, no host (DRS picks one)
    cisp = next(v for k, v in cloud.calls if k == "import_spec")
    assert cisp.deploymentOption == "ha6-lab-db1" and cisp.entityName == "bp-db1" and cisp.diskProvisioning == "thin"
    assert {p.key: p.value for p in cisp.propertyMapping}["bp.hostname"] == "bp-db1"
    assert cisp.networkMapping[0].name == "Management" and cisp.networkMapping[0].network.name == "pg-mgmt"
    # the disk went through the NFC url with the lease's thumbprint
    assert sent.sent[0]["method"] == "POST" and sent.sent[0]["host"] == "10.0.0.7" and sent.sent[0]["data"] == b"D" * 5000
    assert sent.sent[0]["target"] == "/nfc/abc/disk-0.vmdk" and cloud.lease.completed and not cloud.lease.aborted
    assert cloud.lease.progress and cloud.lease.progress[-1] == 99 or cloud.lease.progress[-1] == 100
    # ledger: the VM is announced as soon as it exists
    assert [(r.kind, r.name, r.ref) for r in created] == [("vm", "bp-db1", ref)]
    # CPU, memory and a data disk on the first free unit (0 is used, 7 is the controller)
    vm_id, cfg = next(v for k, v in cloud.calls if k == "reconfig")
    assert vm_id == ref and cfg.numCPUs == 6 and cfg.memoryMB == 24 * 1024
    disk = cfg.deviceChange[0].device
    assert disk.capacityInKB == 300 * 1024 * 1024 and disk.unitNumber == 1 and disk.controllerKey == 1000
    assert cfg.deviceChange[0].fileOperation == "create" and len(cfg.deviceChange) == 1
    assert not cfg.extraConfig
    hv.power_on(ref)
    assert cloud.powered[ref] == "on" and hv.vm_stage(ref) == "power_on" and hv.vm_address(ref) == "10.0.0.50"


def test_create_vm_on_host_passes_host_and_pool(tmp_path):
    cloud = Cloud()
    hv, _, _ = make_hv(cloud)
    hv.create_vm(spec(tmp_path, hostname="bp-x", cluster=None, host="esx2"), lambda r: None)
    name, folder, host = next(v for k, v in cloud.calls if k == "import_vapp")
    assert host.name == "esx2" and folder.name == "vm"


def test_esxi_seed_iso_goes_to_datastore_and_cdrom(tmp_path):
    cloud = Cloud("esxi")
    hv, sent, _ = make_hv(cloud)
    s = spec(tmp_path, mode="seed_iso", cluster=None)
    plan = hv.planned_resources(s)
    assert [(r.kind, r.name) for r in plan] == [("seed_iso", "seed-bp-db1.iso"), ("vm", "bp-db1")]
    assert plan[0].ref == "" and plan[1].ref == ""  # the ISO ref is set only after the upload worked (QA 8)
    created = []
    hv.create_vm(s, created.append)
    cisp = next(v for k, v in cloud.calls if k == "import_spec")
    assert not cisp.propertyMapping  # OVF properties never reach the VM on standalone ESXi
    iso = sent.sent[-1]
    assert iso["method"] == "PUT" and iso["data"] == b"ISO-BYTES"
    assert iso["target"] == "/folder/bp-seed/seed-bp-db1.iso?dcPath=ha-datacenter&dsName=ds1"
    assert iso["headers"]["Cookie"] == "vmware_soap_session=SECRETCOOKIE" and iso["pin"] == thumbprint_hex(FP)
    _, cfg = next(v for k, v in cloud.calls if k == "reconfig")
    cd = [c for c in cfg.deviceChange if isinstance(c.device, vim.vm.device.VirtualCdrom)]
    assert cd[0].operation == "edit" and cd[0].device.backing.fileName == "[ds1] bp-seed/seed-bp-db1.iso"
    assert cd[0].device.connectable.startConnected is True
    assert [r.kind for r in created] == ["vm", "seed_iso"]
    assert created[1].ref == "ha-datacenter|[ds1] bp-seed/seed-bp-db1.iso"
    assert ("mkdir", "[ds1] bp-seed") in cloud.calls


def test_esxi_guestinfo_keys(tmp_path):
    cloud = Cloud("esxi")
    hv, sent, _ = make_hv(cloud)
    hv.create_vm(spec(tmp_path, mode="guestinfo", cluster=None), lambda r: None)
    _, cfg = next(v for k, v in cloud.calls if k == "reconfig")
    extra = {o.key: o.value for o in cfg.extraConfig}
    assert extra["guestinfo.bp.hostname"] == "bp-db1" and "guestinfo.bp.site_passphrase" in extra
    assert len(sent.sent) == 1  # only the disk, no seed ISO
    assert not [c for c in cfg.deviceChange if isinstance(c.device, vim.vm.device.VirtualCdrom)]
    assert hv.planned_resources(spec(tmp_path, mode="guestinfo", cluster=None))[0].kind == "vm"


def test_data_disk_zero_adds_nothing(tmp_path):
    cloud = Cloud()
    hv, _, _ = make_hv(cloud)
    hv.create_vm(spec(tmp_path, data=0), lambda r: None)
    _, cfg = next(v for k, v in cloud.calls if k == "reconfig")
    assert cfg.deviceChange == []


def test_same_name_vm_is_never_touched(tmp_path):
    """T-23: a VM we did not create stops the deploy before anything is made, and delete works by ref only."""
    cloud = Cloud(existing_vms=("bp-db1",))
    hv, _, _ = make_hv(cloud)
    with pytest.raises(ManagerError) as e:
        hv.create_vm(spec(tmp_path), lambda r: None)
    assert e.value.code == "vm_exists" and not cloud.created_vms and not cloud.destroyed
    hv.delete_resource("vm", "vm-999")  # unknown ref: nothing happens
    assert cloud.destroyed == [] and len(cloud.vms) == 1
    hv.delete_resource("vm", "vm-1")  # the other VM is only deleted when its own ref is given
    assert cloud.destroyed == ["vm-1"]


def test_delete_created_vm_powers_off_first(tmp_path):
    cloud = Cloud()
    hv, _, _ = make_hv(cloud)
    ref = hv.create_vm(spec(tmp_path), lambda r: None)
    hv.power_on(ref)
    hv.delete_resource("vm", ref)
    assert cloud.destroyed == [ref] and hv.vm_stage(ref) == "failed"
    hv.delete_resource("vm", ref)  # already gone: no error
    hv.delete_resource("image", "x")
    hv.delete_resource("disk", "x")


def test_delete_seed_iso(tmp_path):
    cloud = Cloud("esxi")
    hv, _, _ = make_hv(cloud)
    hv.delete_resource("seed_iso", "ha-datacenter|[ds1] bp-seed/seed-bp-db1.iso")
    assert cloud.files_deleted == [("ha-datacenter", "[ds1] bp-seed/seed-bp-db1.iso")]
    hv.delete_resource("seed_iso", "nodc|[ds1] x.iso")  # unknown datacenter: skip


def test_import_errors_and_lease_abort(tmp_path):
    cloud = Cloud()
    cloud.import_error = "network Management missing"
    hv, _, _ = make_hv(cloud)
    with pytest.raises(ManagerError) as e:
        hv.create_vm(spec(tmp_path), lambda r: None)
    assert e.value.code == "ovf_import_spec_failed" and not cloud.created_vms

    cloud = Cloud()
    cloud.lease_error = "datastore full"
    hv, _, _ = make_hv(cloud)
    with pytest.raises(ManagerError) as e:
        hv.create_vm(spec(tmp_path), lambda r: None)
    assert e.value.code == "vmware_import_failed" and cloud.lease.aborted

    cloud = Cloud()
    hv, sent, _ = make_hv(cloud)
    sent.fail = ManagerError(502, "upload_failed", "x", "y")
    created = []
    with pytest.raises(ManagerError):
        hv.create_vm(spec(tmp_path), created.append)
    assert cloud.lease.aborted and [r.kind for r in created] == ["vm"]  # the ledger knows the VM; delete tolerates it being gone


def test_missing_option_placement_and_secrets(tmp_path):
    cloud = Cloud()
    hv, _, _ = make_hv(cloud)
    s = spec(tmp_path)
    s.topology = "ha16-max"
    with pytest.raises(ManagerError) as e:
        hv.create_vm(s, lambda r: None)
    assert e.value.code == "no_deployment_option"
    s = spec(tmp_path, datastore="nope")
    with pytest.raises(ManagerError) as e:
        hv.create_vm(s, lambda r: None)
    assert e.value.code == "placement_not_found"
    s = spec(tmp_path, cluster=None)
    with pytest.raises(ManagerError) as e:
        hv.create_vm(s, lambda r: None)
    assert e.value.code == "placement_missing"  # vCenter without host or cluster
    # nothing secret in the spec repr or in the errors
    assert "SECRET-PASSPHRASE" not in repr(spec(tmp_path)) and "SECRET-PASSPHRASE" not in e.value.message


def test_reconfigure_failure_is_reported(tmp_path):
    cloud = Cloud()
    cloud.reconfig_error = "disk limit"
    hv, _, _ = make_hv(cloud)
    with pytest.raises(ManagerError) as e:
        hv.create_vm(spec(tmp_path), lambda r: None)
    assert e.value.code == "vmware_task_failed" and "disk limit" in e.value.message


def test_anti_affinity_rule_create_and_delete(tmp_path):
    cloud = Cloud()
    hv, _, _ = make_hv(cloud)
    a = hv.create_vm(spec(tmp_path, hostname="bp-db1"), lambda r: None)
    b = hv.create_vm(spec(tmp_path, hostname="bp-db2", slot="db2"), lambda r: None)
    res = hv.create_anti_affinity_rule("c1", "bp-config-db", [a, b])
    assert res.kind == "drs_rule" and res.ref == "domain-c1|bp-config-db"
    assert cloud.rule_list[0].name == "bp-config-db" and len(cloud.rule_list[0].vm) == 2 and cloud.rule_list[0].mandatory is False
    hv.delete_resource("drs_rule", res.ref)
    assert cloud.rule_list == []
    hv.delete_resource("drs_rule", res.ref)  # already gone
    with pytest.raises(ManagerError):
        hv.create_anti_affinity_rule("c1", "x", [a])


def test_detach_seed_iso_points_the_cdrom_back_to_a_client_device(tmp_path):
    cloud = Cloud("esxi")
    hv, _, _ = make_hv(cloud)
    ref = hv.create_vm(spec(tmp_path, mode="seed_iso", cluster=None), lambda r: None)
    hv.detach_seed_iso(ref, "ha-datacenter|[ds1] bp-seed/seed-bp-db1.iso")
    _, cfg = [v for k, v in cloud.calls if k == "reconfig"][-1]
    dev = cfg.deviceChange[0].device
    assert isinstance(dev.backing, vim.vm.device.VirtualCdrom.RemotePassthroughBackingInfo) and cfg.deviceChange[0].operation == "edit"
    n = len([k for k, _ in cloud.calls if k == "reconfig"])
    hv.detach_seed_iso(ref, "ha-datacenter|[ds1] bp-seed/seed-bp-db1.iso")  # already detached: nothing more to change
    hv.detach_seed_iso("vm-gone", "x|[ds1] y.iso")
    assert len([k for k, _ in cloud.calls if k == "reconfig"]) == n
