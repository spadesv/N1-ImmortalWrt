# SPDX-License-Identifier: GPL-2.0-only
# shared root population, derived from the existing upgrade writer.
# Caller must hold the upgrade lock and mount the verified, freshly formatted
# inactive Btrfs partition. Never select, format, mount or unmount a device here.
n1_root_populate() {
    local active_theme mp=$1 archive=$2 uuid=$3 digest=$4 mode=$5 prepared=$6 work=$7
    [[ "$mp" == /* && "$mp" != / && -d "$mp" && ! -L "$mp" ]] || return 1
    mountpoint -q "$mp" || return 1
    n1_tx_uuid "$uuid" && [[ "$digest" =~ ^[0-9a-f]{64}$ ]] || return 1
    [[ "$mode" == clean || "$mode" == keep ]] || return 1
    [[ -d "$archive" && ! -L "$archive" && "$archive" == */"$digest" ]] || return 1
    local hash entries f
    hash=$(sha256sum "$archive/SHA256SUMS") || return 1
    [[ "${hash%% *}" == "$digest" ]] || return 1
    # The engine validates the archive before invoking the writer. Repeat the
    # outer byte verification here, before changing even the fresh root.
    (cd "$archive" && sha256sum -c SHA256SUMS >/dev/null) || return 1
    entries=$(find "$mp" -mindepth 1 -maxdepth 1 -print) || return 1
    [[ -z "$entries" ]] || return 1
    if [[ "$mode" == clean ]]; then
        [[ -z "$prepared" ]] || return 1
    else
        [[ -d "$work" && ! -L "$work" ]] || return 1
        for f in settings.tar.gz settings-xattrs root.shadow services.list; do
            n1_tx_file "$work/$f" || return 1
        done
        declare -F n1_restore_services >/dev/null || return 1
        if [[ -n "$prepared" ]]; then
            [[ -d "$prepared" && ! -L "$prepared" && "$prepared" == "$work/prepared-root" ]] || return 1
            n1_tx_file "$work/package-xattrs" && command -v setfattr >/dev/null || return 1
        fi
    fi
    btrfs subvolume create "$mp/etc" >&2 || return 1
    if [[ -n "$prepared" ]]; then
        (set -o pipefail; (cd "$prepared" && tar -cpf - root etc bin sbin lib opt usr www) | tar --numeric-owner -xpf - -C "$mp") || return 1
    else
        tar --numeric-owner -xzpf "$archive/rootfs.tar.gz" -C "$mp" || return 1
    fi
    (cd "$mp" && sha256sum -c "$archive/system-files.sha256" >/dev/null) || return 1
    mkdir -p "$mp"/{.snapshots,.reserved,boot,dev,mnt,overlay,proc,rom,run,sys,tmp/lock} || return 1
    chmod 1777 "$mp/tmp" && ln -s lib "$mp/lib64" && ln -s tmp "$mp/var" || return 1
    if [[ -n "$prepared" ]]; then (cd "$mp" && setfattr -h --restore="$work/package-xattrs") || return 1; fi
    # The factory checksum includes rc.local.orig. Verify before intentionally
    # consuming it and removing the USB-only startup expansion.
    n1_tx_file "$mp/etc/rc.local.orig" || return 1
    cp -- "$mp/etc/rc.local.orig" "$mp/etc/rc.local" || return 1
    rm -f -- "$mp/etc/first_run.sh" "$mp/etc/part_size" "$mp/etc/rc.local.orig" || return 1
    cat >"$mp/etc/fstab" <<EOF || return 1
UUID=$uuid / btrfs compress=zstd:1 0 1
LABEL=EMMC_BOOT /boot vfat defaults 0 2
EOF
    cat >"$mp/etc/config/fstab" <<EOF || return 1
config global
 option anon_mount '1'
 option auto_mount '1'
 option auto_swap '0'
config mount
 option target '/rom'
 option uuid '$uuid'
 option fstype 'btrfs'
 option options 'compress=zstd:1'
 option enabled '1'
config mount
 option target '/boot'
 option label 'EMMC_BOOT'
 option fstype 'vfat'
 option enabled '1'
EOF
    printf '%s\n' "$digest" >"$mp/etc/n1-build/factory.ref" || return 1
    chmod 600 "$mp/etc/n1-build/factory.ref" || return 1
    # A prepared root can contain extra packages absent from the factory image.
    (cd "$mp" && rm -f -- etc/n1-build/snapshot-apk.sha256 &&
        sha256sum etc/apk/world lib/apk/db/installed >etc/n1-build/snapshot-apk.sha256) || return 1
    btrfs subvolume snapshot -r "$mp/etc" "$mp/.snapshots/etc-000" >&2 || return 1
    if [[ "$mode" == keep ]]; then
        tar -xzpf "$work/settings.tar.gz" -C "$mp" --numeric-owner --no-overwrite-dir || return 1
        (cd "$mp" && setfattr -h --restore="$work/settings-xattrs") || return 1
        # The previous project image bundled Argon. Retire that default
        # without overriding a user who explicitly selected another theme.
        if [[ -f /etc/n1-build/build.env ]] &&
           grep -q '^ARGON_VERSION=' /etc/n1-build/build.env; then
            if [[ -f "$mp/etc/config/luci" ]] &&
               grep -Fq '/luci-static/argon' "$mp/etc/config/luci"; then
                active_theme=$(uci -c "$mp/etc/config" -q get luci.main.mediaurlbase) || return 1
                if [[ "$active_theme" == /luci-static/argon ]]; then
                    uci -c "$mp/etc/config" set luci.main.mediaurlbase=/luci-static/carbon || return 1
                    uci -c "$mp/etc/config" -q delete luci.themes.Argon || true
                    uci -c "$mp/etc/config" commit luci || return 1
                fi
            fi
            rm -f -- "$mp/etc/config/argon" || return 1
        fi
        awk -F: 'NR==FNR {saved=$0; next} $1=="root" {$0=saved} {print}' "$work/root.shadow" "$mp/etc/shadow" >"$mp/etc/shadow.new" || return 1
        chmod 600 "$mp/etc/shadow.new" && mv "$mp/etc/shadow.new" "$mp/etc/shadow" || return 1
        rm -f "$mp/etc/uci-defaults/zz-spadesv-n1" || return 1
        n1_restore_services "$mp" "$work/services.list" || return 1
    fi
    # The internal boot confirmation service is part of the transaction ABI,
    # not a user-selected application to disable during settings migration.
    [[ -x "$mp/etc/init.d/n1-boot-confirm" && -x "$mp/usr/libexec/n1/boot-confirm" ]] || return 1
    ln -sfn ../init.d/n1-boot-confirm "$mp/etc/rc.d/S99n1-boot-confirm" || return 1
    btrfs subvolume snapshot -r "$mp/etc" "$mp/.snapshots/etc-001" >&2 || return 1
    sync && btrfs device stats -c "$mp" >&2 || return 1
    n1_root_verify "$mp" "$uuid" "$digest"
}
n1_root_verify() {
    local mp=$1 uuid=$2 digest=$3 f snap
    [[ "$mp" == /* && "$mp" != / && -d "$mp" && ! -L "$mp" ]] && mountpoint -q "$mp" || return 1
    n1_tx_uuid "$uuid" && [[ "$digest" =~ ^[0-9a-f]{64}$ ]] || return 1
    for f in etc/fstab etc/config/fstab etc/n1-build/factory.ref etc/rc.local lib/apk/db/installed; do
        n1_tx_file "$mp/$f" || return 1
    done
    [[ $(cat "$mp/etc/n1-build/factory.ref") == "$digest" ]] || return 1
    [[ $(readlink "$mp/etc/rc.d/S99n1-boot-confirm") == ../init.d/n1-boot-confirm ]] || return 1
    [[ $(cat "$mp/etc/fstab") == "$(printf 'UUID=%s / btrfs compress=zstd:1 0 1\nLABEL=EMMC_BOOT /boot vfat defaults 0 2' "$uuid")" ]] || return 1
    grep -Fxq " option uuid '$uuid'" "$mp/etc/config/fstab" &&
        grep -Fxq " option options 'compress=zstd:1'" "$mp/etc/config/fstab" || return 1
    for f in etc/first_run.sh etc/part_size etc/rc.local.orig; do
        [[ ! -e "$mp/$f" && ! -L "$mp/$f" ]] || return 1
    done
    [[ $(readlink "$mp/lib64") == lib && $(readlink "$mp/var") == tmp && $(stat -c %a "$mp/tmp") == 1777 ]] || return 1
    for snap in etc-000 etc-001; do
        [[ $(btrfs property get -ts "$mp/.snapshots/$snap" ro) == ro=true ]] || return 1
        cmp "$mp/etc/fstab" "$mp/.snapshots/$snap/fstab" &&
            cmp "$mp/etc/config/fstab" "$mp/.snapshots/$snap/config/fstab" &&
            cmp "$mp/etc/n1-build/factory.ref" "$mp/.snapshots/$snap/n1-build/factory.ref" || return 1
    done
}
