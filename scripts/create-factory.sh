#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-only
# SPDX-FileCopyrightText: 2026 SpadesV
set -Eeuo pipefail
root=$(realpath "${1:?root directory}")
boot=$(realpath "${2:?boot directory}")
[[ "$root" != / && "$boot" != / ]]
factory="$root/.factory"
mkdir -p "$factory"
# Flippy removes an empty /opt; installation and package staging expect it.
mkdir -p "$root/opt"
# Only immutable system content: no mounts, snapshots, logs or installer backups.
tar --numeric-owner \
    --exclude='etc/dropbear/dropbear_*_host_key' \
    --exclude='etc/ssh/ssh_host_*' --exclude='etc/uhttpd.crt' \
    --exclude='etc/uhttpd.key' --exclude='etc/urandom.seed' \
    -czpf "$factory/rootfs.tar.gz" -C "$root" root etc bin sbin lib opt usr www
tar --numeric-owner -czpf "$factory/boot.tar.gz" -C "$boot" .
header=$(od -An -tx1 -j8 -N4 "$boot/zImage" | tr -d ' \n')
case "$header" in 00000801) echo 0 ;; *) echo 1 ;; esac > "$factory/boot-mode"
(cd "$root"; sha256sum usr/bin/sing-box usr/sbin/emmc usr/sbin/n1-install \
    sbin/firstboot etc/init.d/n1-hardware usr/libexec/n1/network-sync.sh \
    usr/libexec/n1/upgrade usr/libexec/n1/backup usr/libexec/n1/packages.sh \
    etc/n1-build/transaction-abi etc/init.d/n1-boot-confirm usr/libexec/n1/boot-confirm \
    usr/libexec/n1/{boot-slots,transaction,engine,factory-store,runtime-confirm,device-writer,root-populate,upgrade-device}.sh \
    usr/libexec/n1/mounts.sh usr/libexec/n1/install-checks.sh etc/hotplug.d/block/10-mount \
    www/luci-static/resources/n1/{upload,upgrade}_*.js www/luci-static/resources/view/system/n1_flash_*.js \
    www/luci-static/resources/view/status/include/{10_system,11_n1_*}.js \
    www/luci-static/resources/view/system/{flash,n1-poweroff}.js \
    usr/share/luci/menu.d/{luci-mod-system,zz-n1-system,n1-poweroff}.json \
    usr/share/rpcd/acl.d/{luci-mod-system,n1-flash,n1-poweroff}.json \
    etc/n1-build/luci-upstream.json \
    www/luci-static/resources/ui.js \
    usr/share/ucode/luci/template/header.ut usr/lib/lua/luci/i18n/n1.zh-cn.lmo \
    etc/n1-build/identity.json etc/n1-build/upgrade-abi \
    etc/n1-build/source-commit etc/n1-build/apk-keys.sha256 usr/share/n1/NOTICE; \
    find lib/modules -type f -name '*.ko' -print0 | sort -z | xargs -0 -r sha256sum) \
    > "$factory/system-files.sha256"
(cd "$boot"; sha256sum zImage uInitrd dtb/amlogic/meson-gxl-s905d-phicomm-n1.dtb) \
    > "$factory/boot-files.sha256"
(cd "$factory"; sha256sum rootfs.tar.gz boot.tar.gz boot-mode system-files.sha256 boot-files.sha256 > SHA256SUMS)
chmod 0600 "$factory"/*
# Reserve space for first boot and ordinary operation.
available=$(df -Pk "$root" | awk 'NR==2 {print $4}')
[[ "$available" -ge 262144 ]] || { echo '出厂安装文件生成后，根分区剩余空间不足 256 MiB。' >&2; exit 1; }
