# SPDX-License-Identifier: GPL-2.0-only
# runtime adapter; no formatting, mounting, or rebooting.
# The production wrapper passes only fixed kernel/system paths.
n1_runtime_mount() {
    local table=$1 path=$2 device=$3 fs=$4
    awk -v p="$path" -v d="$device" -v f="$fs" '
        $2==p { n++; if ($1==d && $3==f && $4 ~ /(^|,)rw(,|$)/) ok++ }
        END { exit !(n==1 && ok==1) }' "$table"
}

n1_runtime_observe() {
    local table=$1 sys=$2 etc=$3 bootid_file=$4 model=$5
    local disk type name
    [[ $(tr -d '\000' <"$model") == 'Phicomm N1' ]] || return 1
    n1_running_root=$(awk '$2=="/" {print $1}' "$table") || return 1
    [[ "$n1_running_root" =~ ^/dev/(mmcblk[0-9]+)p([23])$ ]] || return 1
    disk=${BASH_REMATCH[1]}; n1_running_slot=${BASH_REMATCH[2]}
    [[ $(cat "$sys/$disk/device/type") == MMC ]] || return 1
    n1_shared=/mnt/${disk}p4
    n1_runtime_mount "$table" / "$n1_running_root" btrfs &&
        n1_runtime_mount "$table" /boot "/dev/${disk}p1" vfat &&
        n1_runtime_mount "$table" "$n1_shared" "/dev/${disk}p4" btrfs || return 1
    [[ $(blkid -s LABEL -o value "/dev/${disk}p1") == EMMC_BOOT ]] || return 1
    n1_running_uuid=$(blkid -s UUID -o value "$n1_running_root") || return 1
    for name in identity.json source-commit build-revision upgrade-abi; do
        n1_tx_file "$etc/n1-build/$name" || return 1
    done
    [[ $(jsonfilter -i "$etc/n1-build/identity.json" -e '@.project') == spadesv/N1-ImmortalWrt &&
       $(jsonfilter -i "$etc/n1-build/identity.json" -e '@.board') == phicomm,n1 &&
       $(cat "$etc/n1-build/upgrade-abi") == 1 ]] || return 1
    n1_tx_file "$etc/openwrt_release" || return 1
    n1_running_release=$(sed -n "s/^DISTRIB_RELEASE='\([0-9.]*\)'$/\1/p" "$etc/openwrt_release") || return 1
    [[ "$n1_running_release" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || return 1
    [[ $(grep -c '^DISTRIB_RELEASE=' "$etc/openwrt_release") == 1 ]] || return 1
    n1_running_commit=$(cat "$etc/n1-build/source-commit") || return 1
    n1_running_revision=$(cat "$etc/n1-build/build-revision") || return 1
    n1_running_kernel=$(uname -r) || return 1
    n1_running_bootid=$(cat "$bootid_file") || return 1
    n1_tx_uuid "$n1_running_uuid" && n1_tx_uuid "$n1_running_bootid" &&
        n1_tx_identity "$n1_running_commit" "$n1_running_revision" "$n1_running_kernel"
}

n1_runtime_service_running() {
    local service=$1 status running
    status=$(ubus -t 3 call service list "$(printf '{"name":"%s"}' "$service")") || return 1
    running=$(printf '%s\n' "$status" | jsonfilter -e "@.$service.instances.*.running") || return 1
    grep -qx true <<<"$running"
}

n1_runtime_health() {
    local etc=$1 name link enabled
    for name in zz-spadesv-n1 zz-spadesv-led; do
        [[ ! -e "$etc/uci-defaults/$name" && ! -L "$etc/uci-defaults/$name" ]] || return 1
    done
    for name in network system; do n1_tx_file "$etc/config/$name" || return 1; done
    # A responding ubus and netifd are local health checks, not Internet tests.
    ubus -t 3 call system info >/dev/null &&
        ubus -t 3 call network.interface dump >/dev/null || return 1
    n1_runtime_service_running network || return 1
    # Honor deliberately disabled management services. Do not require a WAN,
    # LAN carrier, a particular address, proxy process or external server.
    for name in rpcd uhttpd dropbear; do
        enabled=0
        for link in "$etc/rc.d"/S[0-9][0-9]"$name"; do
            [[ -L "$link" ]] || continue
            enabled=1
        done
        [[ $enabled == 0 ]] || n1_runtime_service_running "$name" || return 1
    done
}

n1_tx_runtime_ready() {
    # Re-observe the same boot and mounts just before committing confirmation.
    local before="$n1_running_root:$n1_running_uuid:$n1_running_bootid:$n1_running_commit:$n1_running_revision:$n1_running_kernel:$n1_running_release:$n1_shared"
    n1_runtime_health /etc &&
        n1_runtime_observe /proc/mounts /sys/block /etc /proc/sys/kernel/random/boot_id /proc/device-tree/model &&
        [[ "$before" == "$n1_running_root:$n1_running_uuid:$n1_running_bootid:$n1_running_commit:$n1_running_revision:$n1_running_kernel:$n1_running_release:$n1_shared" ]]
}

# Only the engine can confirm a boot. Keep the confirmed transaction available
# for status until a later upgrade explicitly archives it under the same lock.
n1_runtime_confirm_transaction() {
    local tx=$1 boot=$2 store=$3 etc=$4
    n1_engine_confirm "$tx" "$boot" "$store" "$etc/n1-build/factory.ref" \
        "$n1_running_slot" "$n1_running_uuid" "$n1_running_commit" \
        "$n1_running_revision" "$n1_running_kernel" "$n1_running_bootid" "$n1_running_release" reboot
}

# Never let an older confirmed transaction overwrite a later check or failure.
n1_runtime_finish_status() {
    local dir=$1 uuid=$2 previous=$3
    [[ -d "$dir" && ! -L "$dir" ]] || return 0
    local tx=${4:-} state proof
    n1_tx_file "$dir/state" || return 0
    state=$(cat "$dir/state") || return 1
    if [[ $state == failed ]]; then
        local -a n1_tx_meta
        [[ -n "$tx" ]] && n1_tx_file "$dir/reboot-failed" && n1_tx_file "$dir/error" &&
            n1_tx_file "$dir/awaiting-uuid" && n1_tx_file "$dir/phase" &&
            [[ $(cat "$dir/phase") == rebooting ]] || return 0
        n1_tx_read "$tx" && [[ $(cat "$tx/phase") == confirmed && ${n1_tx_meta[5]} == "$uuid" ]] || return 1
        proof=$(sha256sum "$tx/record" "$dir/error") || return 1
        [[ $(cat "$dir/reboot-failed") == "$proof" ]] || return 0
    elif [[ $state != awaiting ]]; then
        return 0
    fi
    if [[ -e "$dir/awaiting-uuid" || -L "$dir/awaiting-uuid" ]]; then
        n1_tx_file "$dir/awaiting-uuid" && [[ $(cat "$dir/awaiting-uuid") == "$uuid" ]] || return 1
    else
        # r10.x writers did not record an awaiting UUID.
        [[ "$previous" == awaiting-boot-confirmation || "$previous" == switching ]] || return 0
    fi
    local tmp
    tmp=$(mktemp "$dir/.status.XXXXXX") || return 1
    printf '%s\n' done >"$tmp" && mv -fT -- "$tmp" "$dir/state" &&
        rm -f -- "$dir/awaiting-uuid" "$dir/reboot-failed" "$dir/error" && sync
}

# First confirmed boot only, under the maintenance lock. Re-read the other
# root without journal replay. A busy or unknown device defers collection.
n1_runtime_prune() (
    local tx=$1 store=$2 etc=$3 current previous dev mp
    local -a n1_tx_meta
    n1_tx_read "$tx" && [[ $(cat "$tx/phase") == confirmed ]] || exit 1
    [[ "$n1_running_root" == /dev/mmcblk*p"${n1_tx_meta[4]}" &&
       "$n1_running_uuid" == "${n1_tx_meta[5]}" ]] || exit 1
    current=$(n1_engine_ref "$etc/n1-build/factory.ref") || exit 1
    [[ "$current" == "$(n1_engine_ref "$tx/factory.ref")" ]] || exit 1
    dev=${n1_running_root%p?}p${n1_tx_meta[2]}
    [[ "$dev" != "$n1_running_root" && $(blkid -s UUID -o value "$dev") == "${n1_tx_meta[3]}" ]] || exit 1
    mp=$(mktemp -d) || exit 1
    mount -t btrfs -o ro,rescue=nologreplay,subvolid=5 "$dev" "$mp" || { rmdir "$mp"; exit 1; }
    trap 'umount "$mp" && rmdir "$mp" || exit 1' EXIT
    n1_device_mount_matches "$dev" "$mp" ro || exit 1
    [[ ! -L "$mp/etc" && ! -L "$mp/etc/n1-build" ]] || exit 1
    previous=$(n1_engine_ref "$mp/etc/n1-build/factory.ref") || exit 1
    n1_runtime_mount /proc/mounts "$n1_shared" "${dev%p?}p4" btrfs || exit 1
    n1_factory_prune "$store" "$current" "$previous"
)
