"""Static checks of the image build files (kickstart, playbooks, roles, entry points). Stage 1, image.

The real build needs an OL 9 VM; these tests only guard design rules that can be read from the files.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
KS = ROOT / "packaging" / "ks" / "bp-ol9.ks"
PLAYBOOKS = ROOT / "ansible" / "playbooks"
ROLES = sorted((ROOT / "ansible" / "roles").glob("bp_image_*"))
STEP_ROLES = {
    "bp_image_os": "B20",
    "bp_image_tuning": "B30",
    "bp_image_thirdparty": "B40",
    "bp_image_bp": "B50",
    "bp_image_pin": "B60",
    "bp_image_services": "B70",
}


def tasks_of(path: Path) -> list:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or []
    out = []
    for task in data:
        out.append(task)
        for key in ("block", "rescue", "always"):
            out.extend(task.get(key, []))
    return out


def all_task_files() -> list:
    files = [PLAYBOOKS / "image-build.yml", PLAYBOOKS / "image-seal.yml"]
    for role in ROLES:
        files.extend(sorted((role / "tasks").glob("*.yml")))
    return files


def test_all_image_files_use_lf() -> None:
    paths = [KS, ROOT / "packaging" / "bp.ovf.j2", ROOT / "bin" / "bp-image-build", ROOT / "bin" / "bp-image-seal"]
    paths += [p for p in (ROOT / "tools").iterdir() if p.is_file()]
    paths += all_task_files()
    for path in paths:
        assert b"\r" not in path.read_bytes(), path


def test_kickstart_rules() -> None:
    text = KS.read_text(encoding="utf-8")
    packages = text.split("%packages", 1)[1].split("%end", 1)[0].split()
    for wanted in (
        "open-vm-tools",
        "qemu-guest-agent",
        "dracut-config-generic",
        "kernel",
        "-kernel-uek",
        "-cloud-init",
    ):
        assert wanted in packages
    assert "selinux --disabled" in text
    assert "rootpw --lock" in text
    assert "cloud-init" not in [p for p in packages if not p.startswith("-")]


def test_kickstart_does_not_pin_nic_names_or_password() -> None:
    text = KS.read_text(encoding="utf-8")
    for forbidden in (
        "net.ifnames",
        "biosdevname",
        "HWADDR",
        "--device=ens",
        "--device=eth",
        "--plaintext",
        "--iscrypted",
    ):
        assert forbidden not in text
    assert "--device=link" in text


def test_playbooks_use_step_id_tags() -> None:
    build = yaml.safe_load((PLAYBOOKS / "image-build.yml").read_text(encoding="utf-8"))[0]
    tags = {Path(r["role"]).name: r["tags"] for r in build["roles"]}
    assert {k: v[0] for k, v in tags.items()} == STEP_ROLES
    seal = yaml.safe_load((PLAYBOOKS / "image-seal.yml").read_text(encoding="utf-8"))[0]
    assert Path(seal["roles"][0]["role"]).name == "bp_image_seal" and seal["roles"][0]["tags"] == ["B80"]


def test_tasks_carry_step_tags() -> None:
    allowed = set(STEP_ROLES.values()) | {"B80", "verify", "always"}
    for role in ROLES:
        for path in sorted((role / "tasks").glob("*.yml")):
            for task in tasks_of(path):
                tags = task.get("tags")
                assert tags, f"{path}: {task.get('name')} has no tags"
                assert set(tags) <= allowed, f"{path}: {task.get('name')}"


def test_command_and_shell_are_idempotent() -> None:
    for path in all_task_files():
        for task in tasks_of(path):
            for module in ("ansible.builtin.command", "ansible.builtin.shell"):
                if module in task:
                    args = task[module]
                    guarded = "changed_when" in task or (
                        isinstance(args, dict) and ("creates" in args or "removes" in args)
                    )
                    assert guarded, f"{path}: {task['name']}"


def test_task_names_are_english_and_capitalized() -> None:
    for path in all_task_files():
        for task in tasks_of(path):
            name = task.get("name", "")
            assert name and name[0].isupper(), (path, name)
            assert not re.search(r"[가-힣]", name), (path, name)


def test_fail_messages_have_three_parts_in_korean() -> None:
    for path in all_task_files():
        for task in tasks_of(path):
            for module in ("ansible.builtin.fail", "ansible.builtin.assert"):
                body = task.get(module)
                msg = body.get("msg") or body.get("fail_msg") if body else None
                if msg:
                    assert "무엇이" in msg and "왜" in msg and "다음 할 일" in msg, (path, task["name"])


def test_services_role_never_disables_firstboot_and_uses_catalog() -> None:
    defaults = yaml.safe_load((ROOT / "ansible/roles/bp_image_services/defaults/main.yml").read_text(encoding="utf-8"))
    assert "bp-firstboot.service" in defaults["bp_image_services_must_enable"]
    assert "bp-firstboot" not in defaults["bp_image_services_design_disable"]
    design_list = {"mariadb", "mongod", "redis", "redis-sentinel", "nginx", "keepalived", "elasticsearch", "users-auth"}
    assert design_list <= set(defaults["bp_image_services_design_disable"])
    main = (ROOT / "ansible/roles/bp_image_services/tasks/disable_list.yml").read_text(encoding="utf-8")
    assert "roles.yaml" in main


def test_os_role_installs_both_guest_agents() -> None:
    defaults = yaml.safe_load((ROOT / "ansible/roles/bp_image_os/defaults/main.yml").read_text(encoding="utf-8"))
    packages = defaults["bp_image_os_packages"]
    assert "open-vm-tools" in packages and "qemu-guest-agent" in packages and "dracut-config-generic" in packages
    assert "cloud-init" not in packages
    for driver in ("vmw_pvscsi", "vmxnet3", "virtio_blk", "virtio_net"):
        assert driver in defaults["bp_image_os_dracut_drivers"]


def test_tuning_values_match_design() -> None:
    defaults = yaml.safe_load((ROOT / "ansible/roles/bp_image_tuning/defaults/main.yml").read_text(encoding="utf-8"))
    sysctl = {k: str(v) for k, v in defaults["bp_image_tuning_sysctl"].items()}
    assert sysctl == {
        "kernel.core_pattern": "/usr/tmp/core.%e.%p",
        "net.ipv4.tcp_syn_retries": "2",
        "net.ipv4.ip_local_reserved_ports": "45000-45500",
        "fs.file-max": "2097152",
        "fs.inotify.max_user_watches": "65536",
        "vm.max_map_count": "262144",
    }
    assert defaults["bp_image_tuning_limits"] == [
        "* soft core unlimited",
        "spuser soft nofile 8192",
        "spuser hard nofile 8192",
    ]


def test_seal_covers_every_row_of_the_design_table() -> None:
    defaults = yaml.safe_load((ROOT / "ansible/roles/bp_image_seal/defaults/main.yml").read_text(encoding="utf-8"))
    text = (ROOT / "ansible/roles/bp_image_seal/tasks/main.yml").read_text(encoding="utf-8")
    assert defaults["bp_image_seal_machine_id"] == "/etc/machine-id"
    assert defaults["bp_image_seal_dbus_machine_id"] == "/var/lib/dbus/machine-id"
    assert defaults["bp_image_seal_random_seed"] == "/var/lib/systemd/random-seed"
    assert defaults["bp_image_seal_ssh_pattern"] == "ssh_host_*"
    assert defaults["bp_image_seal_nm_dir"] == "/etc/NetworkManager/system-connections"
    assert defaults["bp_image_seal_redis_dir"] == "/var/lib/redis"
    cleaned = set(defaults["bp_image_seal_clean_dirs_extra"])
    assert {"/var/log/servicepattern", "/var/log/bp-deploy", "/var/lib/bp-deploy", "/etc/bp-deploy"} <= cleaned
    assert "/root/.bash_history" in defaults["bp_image_seal_remove_files"]
    assert {Path(p).name for p in defaults["bp_image_seal_bp_config_files"]} == {
        "Configuration.cfg",
        "cfgserver.cfg",
        "server.pem",
    }
    assert "data_paths.mysql" in text and "data_paths.mongo" in text
    assert "dnf clean all" in text
    # machine-id is truncated, never deleted
    machine_task = next(
        t
        for t in tasks_of(ROOT / "ansible/roles/bp_image_seal/tasks/main.yml")
        if t["name"].startswith("Truncate machine-id")
    )
    assert machine_task["ansible.builtin.copy"]["content"] == ""
    # dbus machine-id is only removed when it is not a symlink
    dbus = next(
        t for t in tasks_of(ROOT / "ansible/roles/bp_image_seal/tasks/main.yml") if "dbus machine-id when" in t["name"]
    )
    assert "islnk" in dbus["when"]


def test_seal_verify_is_reachable_with_verify_tag() -> None:
    for task in tasks_of(ROOT / "ansible/roles/bp_image_seal/tasks/verify.yml"):
        assert "verify" in task["tags"]


def test_entry_points_are_executable_python() -> None:
    for name in ("bp-image-build", "bp-image-seal"):
        path = ROOT / "bin" / name
        assert path.read_text(encoding="utf-8").startswith("#!/usr/bin/env python3")
        assert path.stat().st_mode & 0o111
    for name in ("export-qcow2", "export-ova", "make-seed-iso"):
        assert (ROOT / "tools" / name).stat().st_mode & 0o111


@pytest.mark.parametrize("name", ["image-build.yml", "image-seal.yml"])
def test_playbooks_run_locally(name: str) -> None:
    play = yaml.safe_load((PLAYBOOKS / name).read_text(encoding="utf-8"))[0]
    assert play["hosts"] == "localhost" and play["connection"] == "local"


def load_bin(name: str):
    import importlib.machinery
    import importlib.util

    loader = importlib.machinery.SourceFileLoader(name.replace("-", "_"), str(ROOT / "bin" / name))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


@pytest.mark.parametrize("name", ["bp-image-build", "bp-image-seal"])
def test_image_tools_refuse_deployed_vm_without_force(
    name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    module = load_bin(name)
    import image_run

    marker = tmp_path / "answer.yaml"
    marker.write_text("x: 1\n", encoding="utf-8")
    monkeypatch.setattr(image_run, "DEPLOYED_MARKERS", (str(tmp_path / "F90.json"), str(marker)))
    calls = []
    monkeypatch.setattr(image_run, "run_playbook", lambda *a, **k: calls.append(k) or 0)
    build = tmp_path / "build.yaml"
    build.write_text("bp_version: 5.x.y\nbuild: 1\nrepo_mode: online\n", encoding="utf-8")
    import build_config

    monkeypatch.setattr(build_config, "check_os", lambda *a, **k: [])
    monkeypatch.setattr(build_config, "check_build_config", lambda *a, **k: [])
    argv = [str(build)] if name == "bp-image-build" else []
    assert module.main(argv) == 8
    err = capsys.readouterr().err
    assert "무엇이" in err and "왜" in err and "다음 할 일" in err and "--force" in err
    assert calls == []
    assert module.main(["--force"] + argv) == 0
    assert len(calls) == 1 and calls[0]["extra_vars"]["bp_image_force"] == "true"


def test_guard_allows_clean_vm_and_verify(tmp_path: Path) -> None:
    import image_run

    assert image_run.guard_deployed(False, (str(tmp_path / "none"),)) == 0
    marker = tmp_path / "F90.json"
    marker.write_text("{}", encoding="utf-8")
    assert image_run.guard_deployed(False, (str(marker),)) == 8
    assert image_run.guard_deployed(True, (str(marker),)) == 0


def test_seal_and_services_roles_guard_deployed_vm() -> None:
    for role, key in (("bp_image_seal", "B80"), ("bp_image_services", "B70")):
        defaults = yaml.safe_load((ROOT / f"ansible/roles/{role}/defaults/main.yml").read_text(encoding="utf-8"))
        assert set(defaults[f"{role}_deployed_markers"]) == {
            "/var/lib/bp-deploy/state/F90.json",
            "/etc/bp-deploy/answer.yaml",
        }
        task = next(t for t in tasks_of(ROOT / f"ansible/roles/{role}/tasks/main.yml") if "deployed VM" in t["name"])
        assert "bp_image_force" in " ".join(task["when"]) and key in task["tags"]
        assert "--force" in task["ansible.builtin.fail"]["msg"]


def test_image_tools_are_not_linked_into_path() -> None:
    defaults = yaml.safe_load((ROOT / "ansible/roles/bp_image_bp/defaults/main.yml").read_text(encoding="utf-8"))
    assert not {"bp-image-build", "bp-image-seal"} & set(defaults["bp_image_bp_commands"])
    assert {"bp-image-build", "bp-image-seal"} <= set(defaults["bp_image_bp_unlinked_commands"])


def test_seal_removes_build_leftovers() -> None:
    defaults = yaml.safe_load((ROOT / "ansible/roles/bp_image_seal/defaults/main.yml").read_text(encoding="utf-8"))
    removed = set(defaults["bp_image_seal_remove_files"])
    assert {"/root/build.yaml", "/root/ks-post.log", "/opt/bp-deploy-src"} <= removed


def test_packer_uploads_only_tool_directories_and_does_not_hide_exit_7() -> None:
    text = (ROOT / "packaging/packer/bp-ol9.pkr.hcl").read_text(encoding="utf-8")
    assert 'source      = "${path.root}/../../"' not in text
    assert "git ls-files" in text
    dirs = yaml.safe_load((ROOT / "ansible/roles/bp_image_bp/defaults/main.yml").read_text(encoding="utf-8"))[
        "bp_image_bp_tool_subdirs"
    ]
    assert f'tool_dirs = "{" ".join(dirs)}"' in text
    for forbidden in (".git", "manager", "client", "tests"):
        assert forbidden not in dirs
    assert "bp-deploy-src " not in text.replace("bp-deploy-src.tar.gz", "")
    assert "rc=$?" not in text
    # only the first build run may end with 7 (reboot); the second run and the seal must be 0
    blocks = re.findall(r"valid_exit_codes\s*=\s*\[([^\]]*)\]", text)
    assert [b.replace(" ", "") for b in blocks] == ["0,7", "0", "0"]


def test_firewalld_is_stopped_and_masked_with_systemd_module() -> None:
    task = next(t for t in tasks_of(ROOT / "ansible/roles/bp_image_os/tasks/main.yml") if "firewalld" in t["name"])
    args = task["ansible.builtin.systemd_service"]
    assert args["masked"] is True and args["state"] == "stopped"
    assert "firewalld.service" in task["when"]


def test_initramfs_check_consults_modules_builtin() -> None:
    text = (ROOT / "ansible/roles/bp_image_os/tasks/initramfs.yml").read_text(encoding="utf-8")
    assert "modules.builtin" in text and "builtin_text" in text


def test_seal_cache_clean_reports_change_only_when_files_were_removed() -> None:
    tasks = tasks_of(ROOT / "ansible/roles/bp_image_seal/tasks/main.yml")
    task = next(t for t in tasks if t["name"] == "Clean the package cache")
    assert task["changed_when"] != "true" and "removed" in task["changed_when"]


def test_packer_verifies_and_packs_collection_bundle() -> None:
    text = (ROOT / "packaging/packer/bp-ol9.pkr.hcl").read_text(encoding="utf-8")
    assert "tools/bundle-collections.sh verify" in text
    assert "ansible/collections/ansible_collections" in text
    assert text.index("bundle-collections.sh verify") < text.index("git ls-files -z")
    assert "bundle-collections.sh download" in text  # Korean hint names the next step
    assert "':!ansible/roles/*/molecule'" in text
    assert (ROOT / "tools/bundle-collections.sh").is_file()


def test_b50_checks_pinned_collections_and_syntax() -> None:
    path = ROOT / "ansible/roles/bp_image_bp/tasks/main.yml"
    text = path.read_text(encoding="utf-8")
    assert "MANIFEST.json" in text and "collection_info.version" in text
    assert "requirements.yml" in text
    tasks = {t["name"]: t for t in tasks_of(path)}
    syntax = tasks["Check playbook syntax inside the image"]
    assert syntax["changed_when"] is False
    assert syntax["environment"]["ANSIBLE_CONFIG"].endswith("/ansible/ansible.cfg")
    assert "--syntax-check" in syntax["ansible.builtin.command"]
    defaults = yaml.safe_load((ROOT / "ansible/roles/bp_image_bp/defaults/main.yml").read_text(encoding="utf-8"))
    assert defaults["bp_image_bp_syntax_playbooks"] == ["firstboot.yml", "cluster-join.yml"]
    for name in ("firstboot.yml", "cluster-join.yml"):
        assert (PLAYBOOKS / name).is_file()
    pins = yaml.safe_load((ROOT / "ansible/collections/requirements.yml").read_text(encoding="utf-8"))["collections"]
    assert {p["name"] for p in pins} == {"ansible.posix", "community.general", "community.mysql", "community.mongodb"}
