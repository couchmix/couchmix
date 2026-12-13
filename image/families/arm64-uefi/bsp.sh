# Debian's monolithic GRUB binary reads /EFI/debian/grub.cfg relative to
# the loaded ESP, including when OpenABL boots a trailing ESP on shared UFS.
install_arm64_grub() {
    install -D -o root -g root -m 0644 \
        /usr/lib/grub/arm64-efi/monolithic/grubaa64.efi \
        /usr/local/lib/couchmix-updater/BOOTAA64.EFI
    install -D -o root -g root -m 0644 "$CM_REPO/image/families/arm64-uefi/grub.cfg.in" \
        /usr/local/lib/couchmix-updater/grub.cfg.in
}
