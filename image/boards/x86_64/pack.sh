# Sourced by image/pack.sh after building the A/B roots.
# The USB has its own clean working root. Its persistent settings stay on
# that filesystem, while the installer can always restore the factory slot.
install -d "$root/usr/share/couchmix/installer" "$root/var/lib/couchmix/live-data"
zstd -T0 -5 -q -f "$slots/rootfs.img" -o "$root/usr/share/couchmix/installer/rootfs.img.zst"
rm -f "$root/var/lib/couchmix/installed-to-disk" "$root/boot/couchmix-slot.cfg"
cp "$base_release" "$root/etc/couchmix-release"
printf 'LAYOUT=live_usb\n' >>"$root/etc/couchmix-release"
{
    echo 'PARTLABEL=COUCHMIX_LIVE / ext4 defaults,noatime 0 1'
    echo 'PARTLABEL=COUCHMIX_USB /boot/couchmix-card vfat noauto,defaults,noatime,umask=0077 0 2'
    echo '/var/lib/couchmix/live-data /data none bind 0 0'
    cat "$work/binds"
} > "$root/etc/fstab"
# Leave live writable space for Wi-Fi and device setup and keep the media
# small enough for an 8 GB stick, regardless of compression ratio.
used=$(du -sx --block-size=1 "$root" | cut -f1)
live_mib=$(( (used + 1048575) / 1048576 + 768 ))
ext4 "$work/live.ext4" COUCHMIX_LIVE "${live_mib}M"
truncate -s 0 "$img"
truncate -s "$(((live_mib + 514)*1048576))" "$img"
sfdisk --no-reread --no-tell-kernel "$img" <<GPT
label: gpt
start=2048, size=1048576, type=U, name=COUCHMIX_USB
size=$((live_mib*2048)), type=L, name=COUCHMIX_LIVE
GPT
# Debian's initramfs matches the canonical lowercase PARTUUID. sfdisk
# prints GPT identifiers in uppercase; blkid will not match that spelling.
uuid=$(sfdisk --part-uuid "$img" 2)
uuid=${uuid,,}
fsuuid=$(blkid -p -s UUID -o value "$work/live.ext4")
esp=$work/esp
mkdir "$esp"
python3 "$slot_tool" refresh-efi "$esp" "$root"
mapfile -t kernels < <(cd "$root/boot" && ls -1 vmlinuz-* | sort -V)
kernel=${kernels[-1]}
initrd=initrd.img-${kernel#vmlinuz-}
test -f "$root/boot/$initrd"
read -r boot_args < "$root/boot/couchmix-args"
cat >"$esp/EFI/BOOT/grub.cfg" <<GRUB
clear
search --no-floppy --fs-uuid --set=root $fsuuid
linux /boot/$kernel root=PARTUUID=$uuid rw rootwait $boot_args cgroup_enable=memory panic=10 oops=panic systemd.crash_action=reboot couchmix.live=1
initrd /boot/$initrd
boot
GRUB
cp "$esp/EFI/BOOT/grub.cfg" "$esp/EFI/debian/grub.cfg"
printf 'couchmix-boot 1\nboard=%s\n' "$BOARD" >"$esp/couchmix-boot.txt"
truncate -s 512M "$work/esp.fat"
mkfs.fat -F 32 -n CMX_USB "$work/esp.fat"
mcopy -s -i "$work/esp.fat" "$esp"/* ::/
fsck.fat -n "$work/esp.fat"
dd if="$work/esp.fat" of="$img" bs=1M seek=1 conv=notrunc,sparse status=none
dd if="$work/live.ext4" of="$img" bs=1M seek=513 conv=notrunc,sparse status=none
