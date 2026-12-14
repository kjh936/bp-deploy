# Kickstart for the BP golden image build VM (design B10). Oracle Linux 9.6 or newer, BIOS boot.
#
# What it does: minimal OS, RHCK (not UEK), no cloud-init, no fixed NIC name, key-only root SSH.
# Everything else (updates, tuning, BP, seal) is done afterwards by bp-image-build (image-build.yml).
#
# Placeholder __BP_BUILD_SSH_PUBKEY__ is replaced with the public key of the build operator
# before the installer reads this file (packer http directory or sed). No password is stored here.

# Installer
text
cdrom
lang en_US.UTF-8
keyboard us
timezone UTC --utc
reboot

# Accounts: root login by key only
rootpw --lock
sshkey --username=root "__BP_BUILD_SSH_PUBKEY__"

# Network: DHCP on the first link. The profile is removed by the seal step; names are never pinned,
# because KVM (ens3) and VMware (ens192) name the NIC differently.
network --bootproto=dhcp --device=link --activate --onboot=yes --hostname=bp-image-build

# Security: SELinux and firewalld are switched off, as the BP install guide requires
selinux --disabled
firewall --disabled
services --enabled=sshd,chronyd

# Disk: one 50 GB OS disk, BIOS, plain partitions (no LVM) so the root partition can grow on a bigger disk
zerombr
clearpart --all --initlabel
bootloader --location=mbr --timeout=1 --append="console=tty0 console=ttyS0,115200n8"
part /boot --fstype=xfs --size=1024
part / --fstype=xfs --grow
# Data disks (/data) are added at deploy time and mounted by first boot step F35.

firstboot --disable

%packages
@^minimal-environment
kernel
-kernel-uek
-kernel-uek-core
-kernel-uek-modules
-cloud-init
-firewalld
openssh-server
chrony
python3
tar
rsync
open-vm-tools
qemu-guest-agent
dracut-config-generic
-iwl*-firmware
%end

%post --log=/root/ks-post.log
# Make sure the default kernel is RHCK even if UEK was pulled in by a dependency.
if command -v grubby >/dev/null 2>&1; then
  rhck="$(rpm -q --last kernel | head -n 1 | awk '{print $1}' | sed 's/^kernel-//')"
  if [ -n "$rhck" ] && [ -e "/boot/vmlinuz-$rhck" ]; then
    grubby --set-default "/boot/vmlinuz-$rhck"
  fi
fi
# No persistent NIC naming rules (first boot step F15 picks the first Ethernet device).
rm -f /etc/udev/rules.d/70-persistent-net.rules
%end
