#!/usr/bin/env bash
# Create VM 104 (immich-vm) on proxmox from an Ubuntu cloud image, configured with cloud-init.
# Run on proxmox as root: sudo bash create_vm.sh
set -euo pipefail

VMID=104
NAME=immich-vm
MEMORY=6144            # MiB
CORES=2
DISK_SIZE=100G
STORAGE=local-lvm
BRIDGE=vmbr0

CIUSER=user
SSH_KEYS=${SSH_KEYS:-/home/user/.ssh/authorized_keys}   # public keys allowed to log in
IP=10.0.0.156/24     # guests from .150 upwards, next free in creation order
GATEWAY=10.0.0.1    # same gateway media-vm uses
NAMESERVERS="1.1.1.1 8.8.8.8"

UBUNTU_VERSION=26.04
IMG_BASE=https://cloud-images.ubuntu.com/releases/${UBUNTU_VERSION}/release
IMG_NAME=ubuntu-${UBUNTU_VERSION}-server-cloudimg-amd64.img
WORKDIR=/var/tmp/cloudimg

if qm status "$VMID" &>/dev/null; then
    echo "VM $VMID already exists, aborting." >&2
    exit 1
fi
if [[ ! -s "$SSH_KEYS" ]]; then
    echo "No SSH public keys found at $SSH_KEYS, aborting." >&2
    exit 1
fi

# 1. Download the cloud image and verify its checksum
mkdir -p "$WORKDIR"
cd "$WORKDIR"
wget -O SHA256SUMS "$IMG_BASE/SHA256SUMS"
if [[ -f "$IMG_NAME" ]] && sha256sum --check --ignore-missing --quiet SHA256SUMS; then
    echo "Cached $IMG_NAME matches the published checksum, reusing it."
else
    # Missing, interrupted or outdated (cloud images are rebuilt under the same name): fetch fresh
    rm -f "$IMG_NAME"
    wget -O "$IMG_NAME" "$IMG_BASE/$IMG_NAME"
    sha256sum --check --ignore-missing SHA256SUMS
fi

# 2. Create the VM (no disk yet)
qm create "$VMID" \
    --name "$NAME" \
    --machine q35 \
    --ostype l26 \
    --cpu host \
    --cores "$CORES" \
    --memory "$MEMORY" \
    --scsihw virtio-scsi-single \
    --net0 "virtio,bridge=$BRIDGE" \
    --agent enabled=1 \
    --vga std

# 3. Import the image as the VM's disk and grow it
qm disk import "$VMID" "$WORKDIR/$IMG_NAME" "$STORAGE"
qm set "$VMID" --scsi0 "$STORAGE:vm-$VMID-disk-0,iothread=1,discard=on,ssd=1"
qm disk resize "$VMID" scsi0 "$DISK_SIZE"

# 4. Cloud-init drive: user, SSH keys, static IP, DNS
qm set "$VMID" --ide2 "$STORAGE:cloudinit" --boot order=scsi0
qm set "$VMID" \
    --ciuser "$CIUSER" \
    --sshkeys "$SSH_KEYS" \
    --ipconfig0 "ip=$IP,gw=$GATEWAY" \
    --nameserver "$NAMESERVERS" \
    --ciupgrade 1
# Optional: a password for console login if SSH/network setup fails
# qm set "$VMID" --cipassword "$(openssl passwd -6)"

cat <<EOF

VM $VMID ($NAME) created. Not started yet.
Next:
  qm start $VMID
  ssh -J proxmox $CIUSER@${IP%/*}   # from gpu-host, through proxmox; first boot takes a minute
  sudo apt install -y qemu-guest-agent && sudo systemctl start qemu-guest-agent
  install Tailscale, then add $VMID to the "Nightly to PBS" backup job
EOF
