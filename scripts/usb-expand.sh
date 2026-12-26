#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-only
# N1 DOS image. Only the mounted USB root's two missing partitions may be created.
set -Eeuo pipefail
fail() { echo "N1 USB: $*" >&2; logger -t n1-firstboot "N1 USB: $*" || :; exit 1; }
trap 'fail "expansion failed at line $LINENO"' ERR
exec 9>>/var/lock/n1-upgrade.guard
flock -n 9 || fail 'maintenance in progress'
read -r skip boot root <<< '@USB_FIELDS@'
[[ -f /etc/part_size && ! -L /etc/part_size ]] &&
    awk -v s="$skip" -v b="$boot" -v r="$root" 'NR!=1 || NF!=3 || $1!=s || $2!=b || $3!=r || $0~/[^0-9 \t]/ {exit 1} END {if(NR!=1) exit 1}' /etc/part_size ||
    fail 'invalid /etc/part_size'
source_dev=$(awk '$2=="/" && $3=="btrfs" {print $1}' /proc/mounts)
[[ $source_dev =~ ^/dev/(sd[a-z])2$ ]] || fail 'not a USB root'
disk=${BASH_REMATCH[1]}
dev=/dev/$disk
sys=/sys/class/block/$disk
[[ $(realpath "$sys") == */usb[0-9]*/* && $(awk '$2=="/boot" && $3=="vfat" {print $1}' /proc/mounts) == "${dev}1" ]] ||
    fail 'USB and BOOT identity mismatch'
pttype=$(lsblk -dnr -o PTTYPE "$dev")
[[ $pttype == dos && $(cat "$sys/queue/logical_block_size") == 512 ]] ||
    fail 'expected DOS and 512-byte sectors'
total=$(cat "$sys/size")
p3=$(((skip+boot+root)*2048))
p4=$((p3+root*2048))
# Leave at least 256 MiB for a usable Btrfs filesystem. DOS addresses 2^32 sectors.
[[ $total =~ ^[1-9][0-9]{0,9}$ ]] && ((total <= 4294967296 && total >= p4+256*2048)) ||
    fail "unsupported medium size ($total sectors)"
check_part() {
    local path="$sys/$disk$1"
    [[ -b "$dev$1" && -d "$path" && $(cat "$path/partition") == "$1" &&
       $(cat "$path/start") == "$2" && $(cat "$path/size") == "$3" ]] ||
        fail "partition $1 does not match N1 layout"
}
check_part 1 "$((skip*2048))" "$((boot*2048))"
check_part 2 "$(((skip+boot)*2048))" "$((root*2048))"
parts=("$sys/$disk"[0-9]*)
if ((${#parts[@]} == 2)); then
    # Compare the on-disk table too. Never repair or rewrite a stale table.
    table=$(LC_ALL=C parted -ms "$dev" unit s print)
    awk -F: -v a="$((skip*2048))" -v b="$(((skip+boot)*2048))" -v c="$p3" -v t="$total" '
        NR==2 && $2==t"s" && $6=="msdos" {d=1}
        NR==3 && $1==1 && $2==a"s" && $3==(b-1)"s" && $5=="fat32" {p=1}
        NR==4 && $1==2 && $2==b"s" && $3==(c-1)"s" && $5=="btrfs" {q=1}
        END {exit !(NR==4 && d && p && q)}' <<<"$table" || fail 'unexpected on-disk partition table'
    echo "N1 USB: $dev, $total sectors, ROOTFS2 at $p3, SHARED at $p4"
    parted -s "$dev" mkpart primary btrfs "${p3}s" "$((p4-1))s"
    parted -s "$dev" mkpart primary btrfs "${p4}s" "$((total-1))s"
    check_part 3 "$p3" "$((root*2048))"
    check_part 4 "$p4" "$((total-p4))"
    for i in 3 4; do
        label=ROOTFS2
        [[ $i == 3 ]] || label=SHARED
        mkfs.btrfs -f -L "$label" "$dev$i"
        mkdir -p "/mnt/$disk$i"
        options=defaults
        [[ $i == 4 ]] || options=compress=zstd:1
        mount -t btrfs -o "$options" "$dev$i" "/mnt/$disk$i"
    done
elif ((${#parts[@]} == 4)); then
    check_part 3 "$p3" "$((root*2048))"
    check_part 4 "$p4" "$((total-p4))"
    for i in 3 4; do
        [[ $(blkid -s TYPE -o value "$dev$i") == btrfs ]] || fail "incomplete filesystem on partition $i"
    done
    echo 'N1 USB: already expanded, no changes'
else
    fail 'unexpected or partial layout, no changes'
fi
sed -i '\|^/etc/first_run[.]sh >/root/first_run[.]log 2>&1$|d' /etc/rc.local
echo 'N1 USB: expansion complete'
