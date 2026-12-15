# Packer template (qemu builder): B10 install, B20-B80 via bp-image-build and bp-image-seal.
# Optional: without Packer, do B10 by hand and run `bp-image-build build.yaml` (design "제작 흐름").
# [추정] Tool choice follows the team standard. Lab-check this template with the real ISO (docs/lab-tests.md).
#
#   packer build -var iso_url=... -var iso_checksum=sha256:... -var ssh_pubkey_file=... \
#                -var ssh_private_key_file=... -var build_yaml=build.yaml packaging/packer/

packer {
  required_plugins {
    qemu = {
      version = ">= 1.0.0"
      source  = "github.com/hashicorp/qemu"
    }
  }
}

variable "iso_url" {
  type = string
}

variable "iso_checksum" {
  type = string
}

variable "ssh_pubkey_file" {
  type = string
}

variable "ssh_private_key_file" {
  type = string
}

variable "build_yaml" {
  type = string
}

variable "output_dir" {
  type    = string
  default = "output-bp-ol9"
}

locals {
  ks_dir = "${path.root}/../ks"
}

source "qemu" "bp_ol9" {
  iso_url          = var.iso_url
  iso_checksum     = var.iso_checksum
  output_directory = var.output_dir
  vm_name          = "build.qcow2"
  format           = "qcow2"
  disk_size        = "50G"
  cpus             = 4
  memory           = 8192
  headless         = true
  accelerator      = "kvm"
  net_device       = "virtio-net"
  disk_interface   = "virtio-scsi"

  # The kickstart is served from memory with the build key already substituted.
  http_content = {
    "/bp-ol9.ks" = replace(file("${local.ks_dir}/bp-ol9.ks"), "__BP_BUILD_SSH_PUBKEY__", trimspace(file(var.ssh_pubkey_file)))
  }
  boot_wait    = "10s"
  boot_command = ["<up><wait>e<wait><down><down><end><wait> inst.ks=http://{{ .HTTPIP }}:{{ .HTTPPort }}/bp-ol9.ks inst.text<wait><leftCtrlOn>x<leftCtrlOff>"]

  communicator         = "ssh"
  ssh_username         = "root"
  ssh_private_key_file = var.ssh_private_key_file
  ssh_timeout          = "60m"
  # Poweroff is done by bp-image-seal --poweroff, so Packer does not run a shutdown command.
  shutdown_command     = ""
  shutdown_timeout     = "10m"
}

locals {
  repo_root = "${path.root}/../.."
  # Only the directories B50 installs on the VM (bp_image_bp_tool_subdirs). No .git, manager/, client/, tests/, docs/.
  tool_dirs = "bin bpdeploy ansible catalog systemd tools packaging"
  # Offline collection bundle made by tools/bundle-collections.sh (not tracked by git).

  collections_dir = "ansible/collections/ansible_collections"

  tool_tar = "${var.output_dir}-tool.tar.gz"
}

build {
  sources = ["source.qemu.bp_ol9"]

  # Pack git-tracked files of the tool directories plus the offline collection bundle (D-51: the bundle is .gitignored,
  # so git ls-files never lists it). The bundle must match requirements.yml or the build stops here.
  provisioner "shell-local" {
    execute_command = ["bash", "-o", "pipefail", "-c", "{{ .Vars }} {{ .Script }}"]
    inline = [
      "cd ${local.repo_root} && { tools/bundle-collections.sh verify || { echo '빌드 중단: Ansible 컬렉션 번들이 없거나 requirements.yml과 다릅니다. 먼저 tools/bundle-collections.sh download <디렉터리> 후 install <디렉터리>, 또는 git 을 실행하세요.' >&2; exit 1; }; }",
      "cd ${local.repo_root} && test -d ${local.collections_dir}",
      "cd ${local.repo_root} && { git ls-files -z -- ${local.tool_dirs} ':!ansible/roles/*/molecule'; printf '%s\\0' ${local.collections_dir}; } | tar --null -T - -czf ${abspath(local.tool_tar)}",
      "test -s ${abspath(local.tool_tar)} && tar -tzf ${abspath(local.tool_tar)} | grep . >/dev/null",
      "tar -tzf ${abspath(local.tool_tar)} | grep '^${local.collections_dir}/.*MANIFEST.json$' >/dev/null",
    ]
  }

  provisioner "file" {
    source      = local.tool_tar
    destination = "/root/bp-deploy-src.tar.gz"
  }

  # The host-side archive is no longer needed once uploaded.
  provisioner "shell-local" {
    inline = ["rm -f ${abspath(local.tool_tar)}"]
  }

  # The tool tree is unpacked straight into its final place /opt/bp-deploy (no staging directory is left behind).
  provisioner "shell" {
    inline = [
      "mkdir -p /opt/bp-deploy && tar -xzf /root/bp-deploy-src.tar.gz -C /opt/bp-deploy && rm -f /root/bp-deploy-src.tar.gz",
    ]
  }

  # build.yaml (with RPM paths valid on the VM). bp-image-seal removes it (bp_image_seal_remove_files).
  provisioner "file" {
    source      = var.build_yaml
    destination = "/root/build.yaml"
  }

  # First run. Exit code 7 means "reboot needed" (design exit codes): --auto-reboot reboots and 7 is accepted here only.
  provisioner "shell" {
    expect_disconnect = true
    inline            = ["/opt/bp-deploy/bin/bp-image-build --auto-reboot /root/build.yaml"]
    valid_exit_codes  = [0, 7]
  }

  # Second run after the reboot. It must finish with 0: a second 7 (reboot wanted again) fails the build on purpose
  # instead of being treated as success. Fix the cause (for example a kernel update loop), then run it by hand.
  provisioner "shell" {
    pause_before     = "90s"
    inline           = ["/opt/bp-deploy/bin/bp-image-build /root/build.yaml"]
    valid_exit_codes = [0]
  }

  # Seal and power off. Only 0 is a success.
  provisioner "shell" {
    inline            = ["/opt/bp-deploy/bin/bp-image-seal --poweroff"]
    expect_disconnect = true
    valid_exit_codes  = [0]
  }

  # Export with tools/export-qcow2 and tools/export-ova after the build disk is sealed and the VM is off.
}
