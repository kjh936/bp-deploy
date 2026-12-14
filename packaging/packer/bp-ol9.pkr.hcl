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

build {
  sources = ["source.qemu.bp_ol9"]

  provisioner "shell" {
    inline = ["mkdir -p /opt/bp-deploy-src"]
  }

  # The tool tree and build.yaml (with RPM paths valid on the VM) are uploaded; bp-image-build installs the tool into /opt/bp-deploy.
  provisioner "file" {
    source      = "${path.root}/../../"
    destination = "/opt/bp-deploy-src"
  }

  provisioner "file" {
    source      = var.build_yaml
    destination = "/root/build.yaml"
  }

  # Exit code 7 means "reboot, then run again" (design exit codes). Run until it returns 0.
  provisioner "shell" {
    expect_disconnect = true
    inline = [
      "/opt/bp-deploy-src/bin/bp-image-build --auto-reboot /root/build.yaml; rc=$?; if [ $rc -ne 0 ] && [ $rc -ne 7 ]; then exit $rc; fi",
    ]
    valid_exit_codes = [0, 7]
  }

  provisioner "shell" {
    pause_before = "90s"
    inline = [
      "/opt/bp-deploy/bin/bp-image-build /root/build.yaml",
      "/opt/bp-deploy/bin/bp-image-seal --poweroff",
    ]
    expect_disconnect = true
    valid_exit_codes  = [0, 7]
  }

  # Export with tools/export-qcow2 and tools/export-ova after the build disk is sealed and the VM is off.
}
