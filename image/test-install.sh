#!/bin/bash
# Boot the shipping live USB on enrolled OVMF and exercise the real installer
# and updater. All block devices passed to QEMU are private test files.
set -euo pipefail
export PATH="$PATH:/usr/sbin:/sbin"
umask 077
here=$(cd "$(dirname "$0")" && pwd)
image=$(realpath "${1:?usage: image/test-install.sh IMAGE.img.xz [--ota-dir SIGNED_CANDIDATE_DIRECTORY]}")
shift
[[ -f "$image" && "$image" == *.img.xz ]]
ota=
if (( $# )); then
  [[ $# == 2 && $1 == --ota-dir ]]
  ota=$(realpath "$2")
  manifests=("$ota"/couchmix-ota-x86_64-*-manifest.json)
  [[ ${#manifests[@]} == 1 && -f "${manifests[0]}" && -f "${manifests[0]}.sig" ]]
  manifest=${manifests[0]}
  candidate=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["version"])' "$manifest")
  asset=$(basename "$manifest" -manifest.json).tar.zst
  [[ -f "$ota/$asset" ]]
fi

# The virtual NVMe can grow past the capacity of a RAM-backed /tmp.
scratch=${TMPDIR:-${XDG_CACHE_HOME:-$HOME/.cache}/couchmix}
mkdir -p "$scratch"
work=$(mktemp -d "$scratch/ovmf.XXXXXXXX")
cd "$work"
pid=
cleanup() {
  status=$?
  if [[ -n "$pid" ]]; then kill "$pid" 2>/dev/null || true; wait "$pid" || true; fi
  if (( status )); then
    for log in *.serial; do [[ ! -f "$log" ]] || tail -n 60 "$log" >&2; done
  fi
  cd /
  rm -rf "$work"
}
trap cleanup EXIT
xz -dc "$image" | dd of=live.raw bs=4M conv=sparse status=none
qemu-img create -q -f qcow2 nvme.qcow2 32G
truncate -s 160M other.raw
sfdisk --quiet other.raw <<'GPT'
label: gpt
size=32MiB,type=U,name=COUCHMIX
size=32MiB,type=L,name=ROOT_A
size=32MiB,type=L,name=ROOT_B
type=L,name=DATA
GPT
sha256sum other.raw > other.sha256
ovmf=${OVMF_DIR:-/usr/share/OVMF}
firmware="$ovmf/OVMF_CODE_4M.secboot.fd"
test -r "$firmware"
cp "$ovmf/OVMF_VARS_4M.ms.fd" vars.fd
ssh-keygen -q -t ed25519 -N '' -f key
touch system-dev
offset=$(sfdisk --json live.raw | python3 -c '
import json,sys
table=json.load(sys.stdin)["partitiontable"]
assert table["label"]=="gpt"
esp, root=table["partitions"]
assert [esp["name"],root["name"]]==["COUCHMIX_USB","COUCHMIX_LIVE"]
print(esp["start"]*table["sectorsize"])')
mcopy -o -i "live.raw@@$offset" key.pub ::/couchmix-dev.pub
mcopy -o -i "live.raw@@$offset" system-dev ::/couchmix-system-dev
port=$(python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1])')
guest() {
  ssh -T -o BatchMode=yes -o IdentitiesOnly=yes -o ConnectTimeout=3 -o LogLevel=ERROR \
      -o StrictHostKeyChecking=accept-new -o UserKnownHostsFile="$work/known" \
      -i key -p "$port" couchmix@127.0.0.1 "$@"
}
rootsh() { guest sudo -n bash -seu; }

cycle=0
boot() {
  local mode=$1 usb=2 nvme=1
  if [[ "$mode" == live ]]; then usb=1; nvme=2; fi
  # A new disposable variable store represents the firmware boot menu choosing
  # the live stick (or a lost NVRAM boot entry for the fallback-path test).
  if [[ "$mode" == live || "$mode" == fallback ]]; then cp "$ovmf/OVMF_VARS_4M.ms.fd" vars.fd; fi
  ((++cycle))
  echo "Boot $cycle ($mode, Secure Boot, live USB and two disks attached)"
  rm -f known
  qemu-system-x86_64 -enable-kvm -machine q35,smm=on -cpu host -smp 4 -m 4096 \
    -global driver=cfi.pflash01,property=secure,value=on \
    -drive "if=pflash,format=raw,readonly=on,file=$firmware" -drive if=pflash,format=raw,file=vars.fd \
    -drive file=live.raw,format=raw,if=none,id=usb -device qemu-xhci \
    -device "usb-storage,drive=usb,removable=on,bootindex=$usb" \
    -drive file=nvme.qcow2,format=qcow2,if=none,id=ssd -device "nvme,drive=ssd,serial=CMXTEST,bootindex=$nvme" \
    -drive file=other.raw,format=raw,if=none,id=other -device virtio-blk-pci,drive=other,serial=CMXDECOY \
    -device virtio-vga -device usb-kbd -netdev "user,id=net,restrict=on,hostfwd=tcp:127.0.0.1:$port-:22" \
    -device virtio-net-pci,netdev=net -display none -monitor none -serial "file:boot-$cycle.serial" -no-reboot </dev/null &
  pid=$!
  for _ in {1..125}; do
    if guest 'sudo -n true' </dev/null 2>/dev/null; then break; fi
    kill -0 "$pid" || return 1
    sleep 2
  done
  rootsh <<'VERIFY'
mokutil --sb-state | grep -F 'SecureBoot enabled'
test "$(lsblk -ndo SERIAL /dev/nvme0n1 | xargs)" = CMXTEST
test "$(lsblk -ndo SERIAL /dev/vda | xargs)" = CMXDECOY
test "$(lsblk -no PARTLABEL /dev/sda1 | xargs)" = COUCHMIX_USB
VERIFY
  if [[ "$mode" == live ]]; then
    guest 'test "$(findmnt -nro SOURCE /)" = /dev/sda2'
  else
    rootsh <<'MOUNTS'
test "$(findmnt -nro SOURCE /boot/couchmix-card)" = /dev/nvme0n1p1
test "$(findmnt -nro SOURCE /data)" = /dev/nvme0n1p4
# Force the ambiguous global aliases to the other disk, including on reload.
for spec in COUCHMIX:1 ROOT_A:2 ROOT_B:3 DATA:4; do
  ln -sfn "/dev/vda${spec#*:}" "/dev/disk/by-partlabel/${spec%:*}"
done
systemctl daemon-reload
test "$(systemctl show -p What --value data.mount)" = /dev/nvme0n1p4
test "$(systemctl show -p What --value "$(systemd-escape --path --suffix=mount /boot/couchmix-card)")" = /dev/nvme0n1p1
MOUNTS
  fi
}

wait_stopped() {
  local limit=$((SECONDS + ${1:-120}))
  while kill -0 "$pid" 2>/dev/null; do
    if (( SECONDS >= limit )); then
      guest 'sudo journalctl -b --no-pager -n 100 -u couchmix-update-install -u couchmix-update-confirm' >&2 || true
      echo "Guest did not reboot or power off" >&2
      return 1
    fi
    sleep 2
  done
  wait "$pid"
  pid=
}
stop_guest() { guest 'sudo -n systemctl --no-block poweroff' || true; wait_stopped; }

install_disk() {
  guest python3 - "$1" < "$here/check/install_rpc.py"
  # The installer RPC runs after autologin. Inspect the text console under
  # labwc for any boot messages or banners left on the player's display.
  rootsh <<'QUIET'
grep -qw 'vt.global_cursor_default=0' /proc/cmdline
grep -qw 'console=tty3' /proc/cmdline
python3 -c 'from pathlib import Path; text = Path("/dev/vcs1").read_bytes().strip(); assert not text, text[:200]'
QUIET
}

status() { guest 'sudo -n /usr/local/libexec/couchmix-updater-root status'; }
await_state() {
  local slot=$1 expected=$2 report
  for _ in {1..100}; do
    report=$(status)
    if python3 -c 'import json,sys; s=json.load(sys.stdin); sys.exit(not (s["running"]==s["default"]==sys.argv[1] and s["state"]==sys.argv[2] and not s["trial"]))' "$slot" "$expected" <<<"$report"; then
      echo "Verified slot $slot, updater state $expected"
      return 0
    fi
    sleep 2
  done
  status >&2
  return 1
}
stage_update() {
  guest 'sudo -n install -d -o couchmix -g couchmix /data/updater/staging'
  guest 'cat > /data/updater/staging/manifest.json' < "$manifest"
  guest 'cat > /data/updater/staging/manifest.json.sig' < "$manifest.sig"
  guest 'cat > /data/updater/staging/bundle.tar.zst' < "$ota/$asset"
  guest 'sudo -n systemctl start --no-block couchmix-update-install.service'
  wait_stopped 600
}

boot live
install_disk fresh
stop_guest
boot installed
await_state A idle
install_disk installed
rootsh <<'FIRST'
test -e /var/lib/couchmix/installed-to-disk
test "$(findmnt -nro SOURCE /)" = /dev/nvme0n1p2
efibootmgr -v | grep -i 'Couchmix.*debian.*shimx64.efi'
echo 'keep across all boots and repair' > /data/ovmf-install-test
FIRST
data_uuid=$(guest 'sudo blkid -s PARTUUID -o value /dev/nvme0n1p4')
if [[ -n "$ota" ]]; then
  # A launcher deliberately unavailable only on the first B trial makes the
  # real health check reject it. The old A remains usable without the service.
  guest 'mkdir -p ~/.config/systemd/user/couchmix-launcher.service.d
cat > ~/.config/systemd/user/couchmix-launcher.service.d/test-failure.conf' <<'FAULT'
[Unit]
ConditionKernelCommandLine=!couchmix.slot=B
FAULT
  stage_update
  boot installed
  guest 'grep -qw couchmix.slot=B /proc/cmdline && grep -qw couchmix.trial=1 /proc/cmdline'
  wait_stopped 230
  boot installed
  await_state A rolled_back
  guest 'rm ~/.config/systemd/user/couchmix-launcher.service.d/test-failure.conf'
  # Model an older EFI package floor and missing second-path MokManager.
  # The signed OTA's successful health confirmation must restore both boot paths.
  rootsh <<'EFI'
cd /boot/couchmix-card
rm EFI/debian/mmx64.efi
for dir in EFI/debian EFI/BOOT; do echo '# older menu' >> "$dir/grub.cfg"; done
python3 - <<'PY'
import json,pathlib
p=pathlib.Path("EFI/couchmix/efi-versions.json")
record=json.loads(p.read_text())
for entry in record.values(): entry["version"]="0"
p.write_text(json.dumps(record))
PY
sync
EFI
  stage_update
  boot installed
  guest 'grep -qw couchmix.slot=B /proc/cmdline && grep -qw couchmix.trial=1 /proc/cmdline'
  await_state B idle
  [[ "$(guest "sed -n 's/^VERSION=//p' /etc/couchmix-release")" == "$candidate" ]]
  rootsh <<'SIGNED'
cd /boot/couchmix-card
cmp EFI/BOOT/BOOTX64.EFI /usr/lib/shim/shimx64.efi.signed
cmp EFI/debian/shimx64.efi EFI/BOOT/BOOTX64.EFI
for dir in EFI/debian EFI/BOOT; do
  cmp "$dir/grub.cfg" /usr/local/lib/couchmix-updater/grub.cfg.in
  cmp "$dir/mmx64.efi" /usr/lib/shim/mmx64.efi.signed
  cmp "$dir/grubx64.efi" /usr/lib/grub/x86_64-efi-signed/grubx64.efi.signed
done
python3 -c 'import json; assert all(x["version"]!="0" for x in json.load(open("EFI/couchmix/efi-versions.json")).values())'
# A second update would now be free to overwrite A. Prove that loss of the
# primary pointer still boots B through the redundant record.
printf 'simulated torn FAT write\n' > EFI/couchmix/grubenv
sync -f .
SIGNED
  stop_guest
  boot installed
  await_state B idle
  guest 'sudo -n systemctl --no-block start couchmix-update-rollback.service'
  wait_stopped
  boot installed
  await_state A idle
  guest 'grep -qw couchmix.slot=A /proc/cmdline && grep -qw couchmix.trial=1 /proc/cmdline'
fi
stop_guest
boot fallback
guest 'grep -qw couchmix.slot=A /proc/cmdline && ! grep -qw couchmix.trial=1 /proc/cmdline'
# A repair must reconcile a stale journal on the next boot without modifying
# DATA from the live installer. Only the disposable VM contains this fixture.
rootsh <<'STALE'
printf '%s\n' '{"state":"error","reason":"QEMU repair fixture","rollback_target":null}' > /data/system/updater/state.json
sync
STALE
stop_guest
boot live
rootsh <<'DAMAGE'
# This is the disposable test NVMe's unmounted ESP. Destroy its FAT headers
# while retaining the GPT, installed roots, and the user's DATA partition.
device=/dev/nvme0n1p1
test "$(lsblk -ndo SERIAL /dev/nvme0n1 | xargs)" = CMXTEST
test "$(lsblk -ndo PARTLABEL "$device" | xargs)" = COUCHMIX
test -z "$(findmnt -rn -S "$device" || true)"
dd if=/dev/zero of="$device" bs=1M count=1 conv=fsync status=none
udevadm trigger --action=change /sys/class/block/nvme0n1p1
udevadm settle
test -z "$(lsblk -ndro FSTYPE "$device")"
DAMAGE
install_disk repair
stop_guest
boot installed
await_state A idle
status | python3 -c 'import json,sys; s=json.load(sys.stdin); assert s["installed_version"] and not s.get("reason")'
guest 'grep -Fx "keep across all boots and repair" /data/ovmf-install-test
       sudo -n cmp -n 4096 /dev/nvme0n1p3 /dev/zero'
[[ "$(guest 'sudo -n blkid -s PARTUUID -o value /dev/nvme0n1p4')" == "$data_uuid" ]]
stop_guest
sha256sum -c other.sha256
echo 'Secure Boot installation and repair passed.'
