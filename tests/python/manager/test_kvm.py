# ruff: noqa: E501  (Korean strings and long literals)
import hashlib
import io

import paramiko
import pytest

from manager import seediso, sshconn
from manager.errors import ManagerError
from manager.hypervisor.base import HypervisorConfig, VmSpec
from manager.hypervisor.kvm import KvmHypervisor, parse_size_bytes

from .kvmfake import POOL, FakeKvmConn, FakeKvmHost

PASSWORD = "Hv-Secret-pw-1"


def make(host=None, trusted="SHA256:hostkeyfp", probe=None):
    host = host or FakeKvmHost()
    cfg = HypervisorConfig("kvm-01", "kvm", "10.0.0.5", 22, "deploy", trusted)
    calls = []

    def factory(config, password, expected):
        calls.append((config.username, password, expected))
        host.logins.append((config.username, password, expected))
        return FakeKvmConn(host)

    hv = KvmHypervisor(cfg, PASSWORD, ssh_factory=factory, probe=probe or (lambda a, p: host.fingerprint))
    return hv, host, calls


def spec(**kw):
    base = dict(
        slot="db1", hostname="bp-db1", vcpu=4, memory_gb=8, data_disk_gb=100, full_copy=False,
        placement={"pool": "default", "network": "br0"}, image_ref=f"{POOL}/bp-image-abc.qcow2", seed_iso=b"ISO",
    )  # fmt: skip
    base.update(kw)
    return VmSpec(**base)


# ---- connection and trust (D-33) ---------------------------------------------------------------------


def test_probe_sends_no_credentials():
    hv, host, calls = make()
    assert hv.probe_fingerprint() == ("SHA256:hostkeyfp", "ssh")
    assert calls == [] and host.commands == []  # no login, no command


def test_info_refused_before_trust_without_login():
    hv, host, calls = make(trusted=None)
    with pytest.raises(ManagerError) as e:
        hv.info()
    assert e.value.code == "not_trusted" and calls == []


def test_login_passes_the_trusted_fingerprint_for_comparison():
    hv, host, calls = make()
    hv.info()
    assert calls == [("deploy", PASSWORD, "SHA256:hostkeyfp")]


def test_info_values():
    hv, host, _ = make()
    info = hv.info()
    assert info.version == "libvirt 9.0.0, QEMU 7.2.0" and info.fingerprint_kind == "ssh"
    assert info.free_memory_gb == 64.0 and info.free_disk_gb == 500.0 and info.cpu_avx is True
    host.avx_rc = 1
    assert make(host)[0].info().cpu_avx is False


def test_libvirt_failure_is_a_clear_error_without_command_line():
    hv, host, _ = make()
    host.fail.add("virsh")
    with pytest.raises(ManagerError) as e:
        hv.info()
    assert e.value.code == "kvm_command_failed" and PASSWORD not in e.value.message and "virsh -c" not in e.value.message


def test_inventory():
    hv, _, _ = make()
    inv = hv.inventory()
    assert inv["pools"] == ["default"] and inv["datastores"] == [{"name": "default", "free_gb": 500.0}]
    assert inv["networks"] == ["br0", "virbr0", "network:default"]


def test_parse_size():
    assert parse_size_bytes("1.5 GiB") == 1.5 * (1 << 30) and parse_size_bytes("1024 B") == 1024 and parse_size_bytes("x") == 0


# ---- image upload ----------------------------------------------------------------------------------------


def test_upload_verifies_sha_and_second_time_is_skipped(tmp_path):
    img = tmp_path / "bp.qcow2"
    img.write_bytes(b"golden" * 1000)
    sha = hashlib.sha256(img.read_bytes()).hexdigest()
    hv, host, _ = make()
    assert hv.has_image("default", sha) is False
    seen = []
    res = hv.upload_image(str(img), "default", sha, lambda p, s: seen.append(p))
    assert seen[-1] == 100 and res.kind == "image" and res.ref == f"{POOL}/bp-image-{sha[:16]}.qcow2"
    assert hv.has_image("default", sha) is True  # the checksum file exists: nothing uploaded again
    assert not any(k.endswith(".part") for k in host.files)


def test_upload_checksum_mismatch_removes_partial_file(tmp_path):
    img = tmp_path / "bp.qcow2"
    img.write_bytes(b"x" * 10)
    hv, host, _ = make()
    host.corrupt_upload = True
    with pytest.raises(ManagerError) as e:
        hv.upload_image(str(img), "default", hashlib.sha256(b"x" * 10).hexdigest(), lambda p, s: None)
    assert e.value.code == "checksum_mismatch" and not host.files


def test_same_file_name_with_other_checksum_is_not_the_image(tmp_path):
    hv, host, _ = make()
    sha = "a" * 64
    host.files[hv.image_path("default", sha)] = b"?"
    host.files[hv.image_path("default", sha) + ".sha256"] = b"b" * 64
    assert hv.has_image("default", sha) is False


# ---- VM -----------------------------------------------------------------------------------------------------


def test_create_vm_makes_disks_iso_and_defines_without_starting():
    hv, host, _ = make()
    made = []
    ref = hv.create_vm(spec(), made.append)
    assert [(r.kind, r.name) for r in made] == [
        ("disk", "bp-db1-os.qcow2"), ("disk", "bp-db1-data.qcow2"), ("seed_iso", "seed-bp-db1.iso"), ("vm", "bp-db1"),
    ]  # fmt: skip
    assert made[-1].ref == ref == "uuid-bp-db1"
    assert host.domains["bp-db1"]["state"] == "shut off"  # defined only; power_on starts it
    qemu = [c for c in host.commands if c[0] == "qemu-img"]
    assert qemu[0][:8] == ["qemu-img", "create", "-f", "qcow2", "-F", "qcow2", "-b", spec().image_ref]
    assert qemu[1][-1] == "100G"
    vi = next(c for c in host.commands if c[0] == "virt-install")
    assert "--print-xml" in vi and "bridge=br0,model=virtio" in vi and vi[vi.index("--memory") + 1] == "8192"
    assert host.files[f"{POOL}/seed-bp-db1.iso"] == b"ISO"


def test_full_copy_converts_instead_of_backing_file():
    hv, host, _ = make()
    hv.create_vm(spec(full_copy=True), lambda r: None)
    assert any(c[:3] == ["qemu-img", "convert", "-O"] for c in host.commands)
    assert not any("-b" in c for c in host.commands if c[0] == "qemu-img")


def test_planned_resources_match_what_is_created():
    hv, _, _ = make()
    plan = [(r.kind, r.name) for r in hv.planned_resources(spec())]
    made = []
    hv.create_vm(spec(), made.append)
    assert plan == [(r.kind, r.name) for r in made]
    assert [r.ref for r in hv.planned_resources(spec())][:3] == [r.ref for r in made][:3]


def test_existing_vm_name_is_never_touched():
    hv, host, _ = make()
    host.domains["bp-db1"] = {"uuid": "someone-else", "state": "running"}
    with pytest.raises(ManagerError) as e:
        hv.create_vm(spec(), lambda r: None)
    assert e.value.code == "vm_exists" and not any(c[0] == "qemu-img" for c in host.commands)


def test_existing_disk_file_is_never_overwritten():
    hv, host, _ = make()
    host.files[f"{POOL}/bp-db1-os.qcow2"] = b"theirs"
    with pytest.raises(ManagerError) as e:
        hv.create_vm(spec(), lambda r: None)
    assert e.value.code == "file_exists" and host.files[f"{POOL}/bp-db1-os.qcow2"] == b"theirs"


@pytest.mark.parametrize(
    ("kw", "code"),
    [
        ({"hostname": "bp-db1; rm -rf /"}, "bad_hostname"),
        ({"placement": {"pool": "default; reboot", "network": "br0"}}, "bad_pool"),
        ({"placement": {"pool": "default", "network": "br0,model=e1000 --disk /etc/shadow"}}, "bad_network"),
        ({"placement": {"pool": "default", "network": None}}, "no_network"),
    ],
)
def test_names_that_could_inject_options_are_rejected(kw, code):
    hv, host, _ = make()
    with pytest.raises(ManagerError) as e:
        hv.create_vm(spec(**kw), lambda r: None)
    assert e.value.code == code
    assert not any(c[0] in ("qemu-img", "virt-install") for c in host.commands)


def test_no_secret_in_any_command_or_file_name():
    hv, host, _ = make()
    hv.info()
    hv.create_vm(spec(), lambda r: None)
    assert PASSWORD not in repr(host.commands)


def test_commands_are_argument_lists_quoted_once():
    assert sshconn.quote_argv(["virsh", "domuuid", "a b; rm -rf /"]) == "virsh domuuid 'a b; rm -rf /'"


def test_power_on_stage_and_address():
    hv, host, _ = make()
    ref = hv.create_vm(spec(), lambda r: None)
    assert hv.vm_stage(ref) == "disk" and hv.vm_address(ref) == "10.0.6.11"
    hv.power_on(ref)
    assert hv.vm_stage(ref) == "power_on"
    host.domains["bp-db1"]["state"] = "crashed"
    assert hv.vm_stage(ref) == "failed"
    assert hv.vm_stage("uuid-gone") == "pending"


def test_create_failure_leaves_what_was_made_for_the_ledger():
    hv, host, _ = make()
    host.fail.add("virt-install")
    made = []
    with pytest.raises(ManagerError):
        hv.create_vm(spec(), made.append)
    assert [r.kind for r in made] == ["disk", "disk", "seed_iso"]


# ---- delete (ledger entries only, by ref) -------------------------------------------------------------------------


def test_delete_vm_by_uuid_and_files_inside_pool_only():
    hv, host, _ = make()
    ref = hv.create_vm(spec(), lambda r: None)
    hv.power_on(ref)
    hv.delete_resource("vm", ref)
    assert "bp-db1" not in host.domains
    hv.delete_resource("vm", ref)  # already gone is fine
    hv.delete_resource("disk", f"{POOL}/bp-db1-os.qcow2")
    assert f"{POOL}/bp-db1-os.qcow2" not in host.files
    for bad in ("/etc/passwd", f"{POOL}/../etc/x.qcow2", "/tmp/x.qcow2", "relative.qcow2"):
        with pytest.raises(ManagerError):
            hv.delete_resource("disk", bad)
    with pytest.raises(ManagerError):
        hv.delete_resource("other", "x")


# ---- seed ISO ------------------------------------------------------------------------------------------------------


def test_seed_iso_is_nocloud_with_label_and_files():
    iso = seediso.build_seed_iso("bp-db1", {"hosts": [{"name": "bp-db1"}]}, {"mariadb": {"root_password": "x"}}, "pass phrase 12")
    files = seediso.read_seed_iso(iso)
    assert files["__label__"] == b"cidata"
    assert files["meta-data"].decode() == "instance-id: bp-db1-0001\nlocal-hostname: bp-db1\n"
    assert files["user-data"] == b"#cloud-config\n" and b"bp-db1" in files["answer.yaml"]
    assert b"root_password" in files["secrets.input.yaml"] and files[seediso.PASSPHRASE_FILE] == b"pass phrase 12"
    plain = seediso.read_seed_iso(seediso.build_seed_iso("bp-db1", {"hosts": []}))
    assert "secrets.input.yaml" not in plain and seediso.PASSPHRASE_FILE not in plain


# ---- paramiko wiring (mock transport): fingerprint first, credentials after --------------------------------------------


class FakeKey(paramiko.PKey):
    def __init__(self, blob: bytes) -> None:
        self._blob = blob

    def asbytes(self) -> bytes:
        return self._blob


class FakeTransport:
    instances: list = []
    key = FakeKey(b"host-key-blob")

    def __init__(self, sock) -> None:
        self.calls: list[str] = []
        FakeTransport.instances.append(self)

    def start_client(self, timeout=None) -> None:
        self.calls.append("start_client")

    def get_remote_server_key(self):
        return self.key

    def auth_password(self, user, password) -> None:
        self.calls.append("auth_password")

    def auth_publickey(self, user, key) -> None:
        self.calls.append("auth_publickey")

    def close(self) -> None:
        self.calls.append("close")


def expected_fp(blob: bytes) -> str:
    import base64

    return "SHA256:" + base64.b64encode(hashlib.sha256(blob).digest()).decode().rstrip("=")


@pytest.fixture
def fake_paramiko(monkeypatch):
    FakeTransport.instances = []
    monkeypatch.setattr(sshconn.paramiko, "Transport", FakeTransport)
    monkeypatch.setattr(sshconn.socket, "create_connection", lambda addr, timeout=None: io.BytesIO())
    return FakeTransport


def test_probe_host_key_reads_key_only(fake_paramiko):
    fp = sshconn.probe_host_key("10.0.0.5", 22)
    assert fp == expected_fp(b"host-key-blob")
    assert fake_paramiko.instances[0].calls == ["start_client", "close"]  # never auth


def test_wrong_fingerprint_closes_before_password_is_sent(fake_paramiko):
    with pytest.raises(ManagerError) as e:
        sshconn.ParamikoConn("10.0.0.5", 22, "deploy", password=PASSWORD, expected_fingerprint="SHA256:other")
    assert e.value.code == "fingerprint_mismatch" and PASSWORD not in e.value.message
    calls = fake_paramiko.instances[0].calls
    assert "auth_password" not in calls and calls[-1] == "close"


def test_right_fingerprint_then_password(fake_paramiko):
    conn = sshconn.ParamikoConn(
        "10.0.0.5", 22, "deploy", password=PASSWORD, expected_fingerprint=expected_fp(b"host-key-blob")
    )
    assert fake_paramiko.instances[0].calls == ["start_client", "auth_password"] and conn.fingerprint


def test_connection_failure_is_unreachable_error(monkeypatch):
    def boom(addr, timeout=None):
        raise OSError("refused")

    monkeypatch.setattr(sshconn.socket, "create_connection", boom)
    with pytest.raises(ManagerError) as e:
        sshconn.probe_host_key("10.0.0.5", 22)
    assert e.value.code == "hypervisor_unreachable" and "10.0.0.5:22" in e.value.message


def test_vm_login_uses_derived_key_pem(fake_paramiko, monkeypatch):
    from bpdeploy import derive

    pem, _pub = derive.derive_ssh_keypair(derive.derive_master_key("correct horse battery", "acme"), "acme")
    sshconn.ParamikoConn("10.0.6.11", 22, "root", key_pem=pem)
    assert fake_paramiko.instances[0].calls == ["start_client", "auth_publickey"]
