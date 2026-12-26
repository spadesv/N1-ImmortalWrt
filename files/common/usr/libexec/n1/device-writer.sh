# SPDX-License-Identifier: GPL-2.0-only
# Shared inactive-device writer. The caller owns the transaction lock and
# supplies a guard that independently validates the actual device identity.
# The guard must not be replaced by a default-success implementation.
n1_device_mount_matches() {
    local dev=$1 mp=$2 mode=$3
    awk -v dev="$dev" -v mp="$mp" -v mode="$mode" '
        $2==mp {n++; if ($1==dev && $3=="btrfs" && $4 ~ ("(^|,)"mode"(,|$)")) ok++}
        END {exit !(n==1 && ok==1)}
    ' /proc/mounts
}
n1_device_paths_safe() {
    local dev=$1 mp=$2
    command -v mountpoint >/dev/null && command -v realpath >/dev/null || return 1
    [[ -b "$dev" && ! -L "$dev" && "$dev" == /dev/* ]] || return 1
    [[ "$mp" == /* && "$mp" != / && "$mp" != /boot && -d "$mp" && ! -L "$mp" ]] || return 1
    [[ $(realpath "$mp") == "$mp" ]] || return 1
    declare -F n1_device_guard >/dev/null
}
n1_device_write() (
    set -o pipefail
    local dev=$1 mp=$2 allowed=$3 slot=$4 uuid=$5 archive=$6 digest=$7 mode=$8 prepared=$9
    shift 9
    local stage=$1 mounts owned=0 entries
    n1_device_paths_safe "$dev" "$mp" || exit 1
    [[ "$slot" == 2 || "$slot" == 3 ]] || exit 1
    n1_tx_uuid "$uuid" && [[ "$digest" =~ ^[0-9a-f]{64}$ ]] || exit 1
    [[ "$mode" == clean || "$mode" == keep ]] || exit 1
    n1_device_guard "$dev" "$slot" "$mp" || exit 1
    trap 'rc=$?; if (( owned )); then umount "$mp" || rc=1; fi; exit "$rc"' EXIT
    trap 'exit 1' HUP INT TERM
    mounts=$(n1_mountpoints "$dev") || exit 1
    if [[ -n "$mounts" ]]; then
        # Exactly one recognized automount may be removed. In particular,
        # refuse any nested or second mount rather than unmounting it.
        [[ -n "$allowed" && "$mounts" == "$allowed" ]] || exit 1
        n1_device_mount_matches "$dev" "$allowed" rw || exit 1
        umount "$allowed" || exit 1
    fi
    mounts=$(n1_mountpoints "$dev") || exit 1
    [[ -z "$mounts" ]] || exit 1
    local mount_rc=0
    mountpoint -q "$mp" || mount_rc=$?
    # util-linux returns 32 only for a confirmed non-mountpoint. Other errors stop.
    [[ $mount_rc == 32 ]] || exit 1
    entries=$(find "$mp" -mindepth 1 -maxdepth 1 -print) || exit 1
    [[ -z "$entries" ]] || exit 1
    # Immediately before mkfs, independently revalidate the device and
    # mount table. The N1 adapter must also suppress hotplug automount.
    n1_device_guard "$dev" "$slot" "$mp" || exit 1
    mounts=$(n1_mountpoints "$dev") || exit 1
    [[ -z "$mounts" ]] || exit 1
    mkfs.btrfs -f -U "$uuid" -L "EMMC_ROOTFS$((slot-1))" -m single "$dev" >&2 || exit 1
    mount -t btrfs -o compress=zstd:1 "$dev" "$mp" || exit 1
    owned=1
    n1_device_mount_matches "$dev" "$mp" rw || exit 1
    [[ $(blkid -s UUID -o value "$dev") == "$uuid" ]] || exit 1
    n1_root_populate "$mp" "$archive" "$uuid" "$digest" "$mode" "$prepared" "$stage" || exit 1
    sync && umount "$mp" || exit 1
    owned=0
    mounts=$(n1_mountpoints "$dev") || exit 1
    [[ -z "$mounts" ]]
)
n1_device_verify() (
    set -o pipefail
    local dev=$1 mp=$2 slot=$3 uuid=$4 digest=$5 owned=0 mounts entries
    n1_device_paths_safe "$dev" "$mp" && n1_device_guard "$dev" "$slot" "$mp" || exit 1
    n1_tx_uuid "$uuid" && [[ "$digest" =~ ^[0-9a-f]{64}$ ]] || exit 1
    mounts=$(n1_mountpoints "$dev") || exit 1
    [[ -z "$mounts" && $(blkid -s UUID -o value "$dev") == "$uuid" ]] || exit 1
    local mount_rc=0
    mountpoint -q "$mp" || mount_rc=$?
    # util-linux returns 32 only for a confirmed non-mountpoint. Other errors stop.
    [[ $mount_rc == 32 ]] || exit 1
    entries=$(find "$mp" -mindepth 1 -maxdepth 1 -print) || exit 1
    [[ -z "$entries" ]] || exit 1
    trap 'rc=$?; if (( owned )); then umount "$mp" || rc=1; fi; exit "$rc"' EXIT
    trap 'exit 1' HUP INT TERM
    mount -t btrfs -o ro,rescue=nologreplay,subvolid=5 "$dev" "$mp" || exit 1
    owned=1
    n1_device_mount_matches "$dev" "$mp" ro || exit 1
    n1_root_verify "$mp" "$uuid" "$digest" || exit 1
    btrfs device stats -c "$mp" >&2 || exit 1
    umount "$mp" || exit 1
    owned=0
    mounts=$(n1_mountpoints "$dev") || exit 1
    [[ -z "$mounts" ]]
)
