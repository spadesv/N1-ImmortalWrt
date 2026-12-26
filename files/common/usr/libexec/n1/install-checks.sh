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

# The generated N1 plan supplies sector counts, not displayed capacities.
n1_factory_install_plan() (
    set -o pipefail
    local src=$1 live=$2 kernel=$3 sectors=$4 mode=$5 bytes=0 size name digest
    local root_sectors=$6 boot_sectors=$7 unpacked
    (( sectors > 0 )) || exit 1
    digest=$(sha256sum "$src/SHA256SUMS" | cut -d' ' -f1) || exit 1
    n1_factory_verify "$src" "$live" "$kernel" || exit 1
    [[ $(cat "$src/boot-mode") == "$mode" ]] || exit 1
    for name in rootfs boot; do
        unpacked=$(tar -tvzf "$src/$name.tar.gz" | awk '$3 !~ /^[0-9]+$/ {exit 1} {s+=$3} END {printf "%.0f",s}') || exit 1
        if [[ "$name" == rootfs ]]; then
            ((root_sectors*512 > unpacked+268435456)) || exit 1
        else
            ((boot_sectors*512 > unpacked+8388608)) || exit 1
        fi
    done
    for name in $(n1_factory_names); do
        size=$(stat -c %s "$src/$name") || exit 1
        [[ "$size" =~ ^[0-9]{1,12}$ ]] || exit 1
        bytes=$((bytes+size))
    done
    (( sectors * 512 > bytes + 256 * 1024 * 1024 )) || exit 1
    [[ $(sha256sum "$src/SHA256SUMS" | cut -d' ' -f1) == "$digest" ]] || exit 1
    echo "$digest"
)

# The first 444 bytes and all sectors after LBA 0 belong to the vendor
# payload. The partition table and disk signature must stay on the device.
n1_vendor_ok() {
    local file=$1 digest
    [[ -f "$file" && ! -L "$file" && $(stat -c %s "$file") == 4194304 ]] || return 1
    digest=$(sha256sum "$file") || return 1
    [[ ${digest%% *} == e8a5d40e7bf76e3f5fcbdfc7f6e65ff1a57b302bcf174a116a2cb9322d88bef9 ]]
}

n1_write_vendor() (
    set -o pipefail
    local file=$1 disk=$2 before after
    n1_vendor_ok "$file" || exit 1
    before=$(od -An -v -tx1 -j444 -N68 "$disk") && [[ -n $before ]] || exit 1
    dd if="$file" of="$disk" bs=1 count=444 conv=notrunc,fsync || exit 1
    dd if="$file" of="$disk" bs=512 skip=1 seek=1 conv=notrunc,fsync || exit 1
    after=$(od -An -v -tx1 -j444 -N68 "$disk") && [[ $before == "$after" ]] || exit 1
    n1_boot_matches "$file" "$disk" && n1_vendor_ok "$file"
)

n1_boot_matches() (
    set -o pipefail
    local file=$1 disk=$2 digest
    digest=$({
        dd if="$disk" bs=1 count=444 &&
        dd if="$file" bs=1 skip=444 count=68 &&
        dd if="$disk" bs=512 skip=1 count=8191
    } | sha256sum) || exit 1
    [[ $digest == "$(sha256sum <"$file")" ]]
)

# Only empty media and primary DOS entries are supported. GPT metadata
# overlaps the vendor boot area. Never convert it as a side effect.
n1_disk_plan() (
    local dev=$1 table names bytes id type i expected
    local disk_bytes=$2 sys=${3:-/sys/class/block} disk limit start end count other node
    local -a mbr ids=() starts ends
    disk=$sys/${dev##*/}
    [[ $disk_bytes =~ ^[1-9][0-9]{0,11}$ ]] && ((disk_bytes % 512 == 0)) || exit 1
    limit=$((disk_bytes / 512))
    local actual
    actual=$(cat "$disk/size") && [[ $actual == "$limit" ]] || exit 1
    table=$(lsblk -dnr -o PTTYPE "$dev") || exit 1
    names=$(lsblk -nr -o NAME "$dev") || exit 1
    [[ ${names%%$'\n'*} == "${dev##*/}" ]] || exit 1
    bytes=$(od -An -v -tu1 -j446 -N66 "$dev") || exit 1
    read -ra mbr <<< "${bytes//$'\n'/ }"
    [[ ${#mbr[@]} == 66 ]] || exit 1
    case "$table" in
        '') [[ "$names" == "${dev##*/}" && ! ( ${mbr[64]} == 85 && ${mbr[65]} == 170 ) &&
               ! $bytes =~ [1-9] ]] || exit 1
            id=$(od -An -tx4 -j440 -N4 "$dev") || exit 1
            [[ $id =~ ^[[:space:]]*([a-f0-9]{8})$ ]] || exit 1
            printf 'o\nx\ni\n0x%s\nr\n' "${BASH_REMATCH[1]}"; exit ;;
        dos) [[ ${mbr[64]} == 85 && ${mbr[65]} == 170 ]] || exit 1 ;;
        *) echo "Unsupported partition table: $table" >&2; exit 1 ;;
    esac
    for id in 1 2 3 4; do
        i=$(((id-1)*16))
        type=${mbr[i+4]}
        case $type in
            0) [[ ! ${mbr[*]:i:16} =~ [1-9] ]] || exit 1; continue ;;
            5|15|133|238) exit 1 ;;
        esac
        # DOS LBA fields and sysfs use 512-byte sectors on the validated device.
        ((mbr[i] == 0 || mbr[i] == 128)) || exit 1
        start=$((mbr[i+8] | mbr[i+9]<<8 | mbr[i+10]<<16 | mbr[i+11]<<24))
        count=$((mbr[i+12] | mbr[i+13]<<8 | mbr[i+14]<<16 | mbr[i+15]<<24))
        end=$((start + count))
        ((start > 0 && count > 0 && end <= limit)) || exit 1
        for other in "${ids[@]}"; do
            ((end <= starts[other] || start >= ends[other])) || exit 1
        done
        node=${disk}p$id
        actual=$(cat "$node/partition") && [[ $actual == "$id" ]] || exit 1
        actual=$(cat "$node/start") && [[ $actual == "$start" ]] || exit 1
        actual=$(cat "$node/size") && [[ $actual == "$count" ]] || exit 1
        starts[id]=$start
        ends[id]=$end
        ids+=("$id")
    done
    expected=${dev##*/}
    for id in "${ids[@]}"; do expected+=$'\n'"${dev##*/}p$id"; done
    [[ "$names" == "$expected" ]] || exit 1
    for ((i=${#ids[@]}-1; i>=0; i--)); do
        printf 'd\n'
        if ((i>0)); then printf '%s\n' "${ids[i]}"; fi
    done
)
