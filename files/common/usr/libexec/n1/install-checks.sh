#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-only
# SPDX-FileCopyrightText: 2026 SpadesV
# Read-only checks for the USB factory archives.
n1_factory_names() {
    printf '%s\n' SHA256SUMS boot-files.sha256 boot-mode boot.tar.gz rootfs.tar.gz system-files.sha256
}

n1_factory_hashes() (
    set -o pipefail
    local dir=$1 name
    [[ -d "$dir" && ! -L "$dir" ]] || exit 1
    for name in $(n1_factory_names); do
        [[ -f "$dir/$name" && ! -L "$dir/$name" && -s "$dir/$name" ]] || exit 1
    done
    # Accept only the five generated manifest entries, never arbitrary paths.
    LC_ALL=C awk 'NF!=2 || length($1)!=64 || $1 !~ /^[a-f0-9]+$/ {bad=1} {n[$2]++}
        END {exit !(NR==5 && !bad && n["boot-files.sha256"]==1 && n["boot-mode"]==1 && n["boot.tar.gz"]==1 && n["rootfs.tar.gz"]==1 && n["system-files.sha256"]==1)}' "$dir/SHA256SUMS" || exit 1
    (cd "$dir" && sha256sum -c SHA256SUMS >/dev/null) || exit 1
    [[ $(cat "$dir/boot-mode") =~ ^[01]$ ]] || exit 1
)

# Scan each archive's member list once. Stream selected regular files into a
# private directory in a single further rootfs pass, never using archive paths
# as extraction destinations. Reject missing or duplicate identity members.
n1_factory_verify() (
    set -o pipefail
    umask 077
    local dir=$1 live=$2 kernel=$3 name rootlist bootlist meta
    local build="$live/etc/n1-build"
    n1_factory_hashes "$dir" || exit 1
    [[ $(cat "$build/source-commit") =~ ^[a-f0-9]{40}$ &&
       -s "$build/build-revision" && $(cat "$build/upgrade-abi") == 1 && $(cat "$build/transaction-abi") == 1 &&
       $(grep '^N1_SYSTEM=' "$build/build.env") == N1_SYSTEM=immortalwrt &&
       $(grep '^KERNEL_RELEASE=' "$build/build.env") == "KERNEL_RELEASE=$kernel" ]] || exit 1
    rootlist=$(tar -tzf "$dir/rootfs.tar.gz") || exit 1
    bootlist=$(tar -tzf "$dir/boot.tar.gz") || exit 1
    grep -Eq '(^/|(^|/)\.\.(/|$))' <<<"$rootlist" && exit 1
    grep -Eq '(^/|(^|/)\.\.(/|$))' <<<"$bootlist" && exit 1
    local -a members=(etc/n1-build/identity.json etc/n1-build/source-commit etc/n1-build/build-revision etc/n1-build/build.env etc/n1-build/upgrade-abi etc/n1-build/transaction-abi etc/openwrt_release etc/apk/world)
    for name in "${members[@]}"; do
        [[ $(grep -Fxc "$name" <<<"$rootlist" || true) == 1 ]] || exit 1
    done
    meta=$(mktemp -d) || exit 1
    trap 'rm -rf -- "$meta"' EXIT
    trap 'exit 1' HUP INT TERM
    N1_FACTORY_META="$meta" tar -xzf "$dir/rootfs.tar.gz" --to-command='
        case "$TAR_FILENAME" in
            etc/n1-build/identity.json|etc/n1-build/source-commit|etc/n1-build/build-revision|etc/n1-build/build.env|etc/n1-build/upgrade-abi|etc/n1-build/transaction-abi|etc/openwrt_release|etc/apk/world)
                cat >"$N1_FACTORY_META/${TAR_FILENAME##*/}" ;;
            *) exit 1 ;;
        esac
    ' -- "${members[@]}" || exit 1
    for name in "${members[@]}"; do
        [[ -f "$meta/${name##*/}" && ! -L "$meta/${name##*/}" ]] || exit 1
    done
    # Compare immutable build metadata only. The live APK world may have changed.
    for name in identity.json source-commit build-revision build.env upgrade-abi transaction-abi; do
        cmp "$meta/$name" "$build/$name" >/dev/null || exit 1
    done
    local release
    release=$(grep '^DISTRIB_RELEASE=' "$live/etc/openwrt_release") || exit 1
    [[ "$release" =~ ^DISTRIB_RELEASE=\'[0-9]+\.[0-9]+\.[0-9]+\'$ &&
       $(grep '^DISTRIB_RELEASE=' "$meta/openwrt_release") == "$release" ]] || exit 1
)

# Use the exact shared partition size calculated by Flippy, in 512-byte sectors.
n1_factory_install_plan() (
    set -o pipefail
    local src=$1 live=$2 kernel=$3 sectors=$4 mode=$5 bytes=0 size name digest
    (( sectors > 0 )) || exit 1
    digest=$(sha256sum "$src/SHA256SUMS" | cut -d' ' -f1) || exit 1
    n1_factory_verify "$src" "$live" "$kernel" || exit 1
    [[ $(cat "$src/boot-mode") == "$mode" ]] || exit 1
    for name in $(n1_factory_names); do
        size=$(stat -c %s "$src/$name") || exit 1
        [[ "$size" =~ ^[0-9]{1,12}$ ]] || exit 1
        bytes=$((bytes+size))
    done
    (( sectors * 512 > bytes + 256 * 1024 * 1024 )) || exit 1
    [[ $(sha256sum "$src/SHA256SUMS" | cut -d' ' -f1) == "$digest" ]] || exit 1
    echo "$digest"
)
