#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-only
# N1 eMMC adapter. The existing RPC worker owns fd 9 throughout the operation.
# No device identities are taken from the uploaded image or the browser.
n1_upgrade_context() {
    n1_runtime_observe /proc/mounts /sys/block /etc /proc/sys/kernel/random/boot_id /proc/device-tree/model ||
        die '共享分区未正确挂载'
    [[ "$n1_running_root" == "$root" && "$n1_running_slot" == "$active" && "$n1_shared" == "$shared" ]] ||
        die '分区边界无效，已停止更新。'
    [[ ! -L "$shared" && ! -L "$stage" && "$(stat -c '%d:%i' "$stage")" == "$stage_id" ]] ||
        die '升级目录不能是符号链接'
    txhome=$shared/.n1-transactions
    store=$shared/.n1-factory
    history=$txhome/history
    tx=$txhome/current
    local dir
    for dir in "$txhome" "$history" "$store"; do
        [[ ! -L "$dir" ]] || die '升级目录不能是符号链接'
        if [[ ! -e "$dir" ]]; then mkdir -m 700 "$dir"; fi
        [[ -d "$dir" && $(stat -c '%u:%a' "$dir") == "$EUID:700" && $(stat -c %d "$dir") == "$(stat -c %d "$shared")" ]] ||
            die '共享分区未正确挂载'
    done
    if [[ ! -e /etc/n1-build/factory.ref && -f /etc/n1-build/factory.sha256 ]]; then
        n1_import_legacy "$stage/factory-$active" /etc/n1-build "$store" "$n1_running_commit" \
            "$n1_running_revision" "$n1_running_kernel" "$n1_running_release" ||
            die '出厂文件不完整。'
    fi
    if [[ -e "$tx" || -L "$tx" ]]; then
        local -a n1_tx_meta
        n1_tx_read "$tx" || die '上次启动文件处理尚未完成校验。请保持设备运行，通过 SSH 检查更新日志。'
        case "$(cat "$tx/phase")" in
            confirmed) ;;
            preparing)
                # A pre-switch failure may be retired only while the original
                # slot, selector and boot bytes are independently still intact.
                local prefix
                [[ "$active" == "${n1_tx_meta[2]}" && "$n1_running_uuid" == "${n1_tx_meta[3]}" &&
                   ! -e "$tx/boot" && ! -L "$tx/boot" && ! -e /boot/uEnv.next ]] ||
                    die '上次启动文件处理尚未完成校验。请保持设备运行，通过 SSH 检查更新日志。'
                prefix=$(n1_boot_validate_selector /boot/uEnv.txt "$active" "$n1_running_uuid" 1) ||
                    die '启动配置指向其他系统分区，请先确认启动状态。'
                cmp -s /boot/uEnv.txt "$tx/original.uEnv" &&
                    (cd "/boot$prefix" && sha256sum -c "$tx/original.sha256" >&2) ||
                    die '上次启动文件处理尚未完成校验。请保持设备运行，通过 SSH 检查更新日志。'
                [[ ! -e "$history/aborted-${n1_tx_meta[5]}" && ! -L "$history/aborted-${n1_tx_meta[5]}" ]] ||
                    die '上次启动文件处理尚未完成校验。请保持设备运行，通过 SSH 检查更新日志。'
                mv -T -- "$tx" "$history/aborted-${n1_tx_meta[5]}" && sync ||
                    die '更新临时文件清理失败，请通过 SSH 查看更新日志。'
                ;;
            *) die '上次启动文件处理尚未完成校验。请保持设备运行，通过 SSH 检查更新日志。' ;;
        esac
    fi
}
n1_upgrade_target_identity() {
    incoming_revision=$(cat "$image_root/etc/n1-build/build-revision")
    incoming_kernel=$(sed -n 's/^KERNEL_RELEASE=//p' "$image_root/etc/n1-build/build.env")
    n1_tx_identity "$commit" "$incoming_revision" "$incoming_kernel" ||
        die '固件版本信息不正确'
    # Incoming images are mounted read-only and noexec. Test stored mode bits,
    # not access(X_OK), which also depends on the mount's execution policy.
    [[ $(cat "$image_root/etc/n1-build/transaction-abi") == 1 ]] ||
        die '上传的固件不支持此更新方式。'
    local script mode
    for script in usr/libexec/n1/boot-confirm etc/init.d/n1-boot-confirm; do
        script="$image_root/$script"
        [[ -f "$script" && ! -L "$script" && $(stat -c '%u:%g' "$script") == 0:0 ]] ||
            die '上传的固件不支持此更新方式。'
        mode=$(stat -c '%a' "$script")
        [[ "$mode" =~ ^[0-7]{3,4}$ ]] && (( (8#$mode & 0100) != 0 )) ||
            die '上传的固件不支持此更新方式。'
    done
    [[ -L "$image_root/etc/rc.d/S99n1-boot-confirm" &&
       $(readlink "$image_root/etc/rc.d/S99n1-boot-confirm") == ../init.d/n1-boot-confirm ]] ||
        die '上传的固件不支持此更新方式。'
}
n1_upgrade_boot_free() {
    df -Pk /boot | awk 'NR==2 {printf "%.0f",$4*1024}'
}
n1_upgrade_open_guard() {
    upgrade_guard=/var/lock/n1-upgrade.target
    [[ "$target" == "/dev/${disk}p${inactive}" && "$target" != "$root" ]] ||
        die '分区边界无效，已停止更新。'
    [[ ! -e "$upgrade_guard" && ! -L "$upgrade_guard" ]] ||
        die '更新任务正在运行，请稍候或查看日志。'
    (set -o noclobber; printf '%s\n' "${target##*/}" >"$upgrade_guard") ||
        die '更新任务正在运行，请稍候或查看日志。'
    upgrade_guard_owned=1
    grep -Fq '/var/lock/n1-upgrade.target' /etc/hotplug.d/block/10-mount ||
        die '备用分区有额外挂载，请先卸载。'
}
n1_upgrade_close_guard() {
    [[ ${upgrade_guard_owned:-0} == 1 ]] || return 0
    [[ -f "$upgrade_guard" && ! -L "$upgrade_guard" &&
       $(cat "$upgrade_guard") == "${target##*/}" ]] || return 1
    rm -- "$upgrade_guard" || return 1
    upgrade_guard_owned=0
}
n1_device_guard() {
    local dev=$1 slot=$2 mp=$3
    [[ "$dev" == "$target" && "$slot" == "$inactive" && "$mp" == "$stage/new-root" &&
       "$dev" == "/dev/${disk}p${inactive}" && "$dev" != "$root" &&
       ${upgrade_guard_owned:-0} == 1 && -f "$upgrade_guard" && ! -L "$upgrade_guard" &&
       $(cat "$upgrade_guard") == "${dev##*/}" ]] || return 1
    (
        local old_root=$root old_disk=$disk old_target=$target old_stage=$stage
        layout start &&
        [[ "$root:$disk:$target:$stage" == "$old_root:$old_disk:$old_target:$old_stage" &&
           "$(stat -c '%d:%i' "$stage")" == "$stage_id" ]] &&
        n1_runtime_mount /proc/mounts / "$root" btrfs &&
        n1_runtime_mount /proc/mounts /boot "$bootdev" vfat &&
        n1_runtime_mount /proc/mounts "$shared" "/dev/${disk}p4" btrfs &&
        [[ $(cat "/sys/block/$disk/device/type") == MMC &&
           $(blkid -s UUID -o value "$root") == "$n1_running_uuid" &&
           $(cat /proc/sys/kernel/random/boot_id) == "$n1_running_bootid" ]] &&
        n1_boot_validate_selector /boot/uEnv.txt "$active" "$n1_running_uuid" 1 >/dev/null
    )
}
n1_engine_write_root() {
    local archive=$1 slot=$2 uuid=$3 mode=$4 digest=$5
    mkdir -p "$stage/new-root" || return 1
    n1_device_write "$target" "$stage/new-root" "/mnt/${disk}p${inactive}" "$slot" "$uuid" \
        "$archive" "$digest" "$mode" "${prepared_root:-}" "$stage"
}
n1_engine_verify_root() {
    n1_device_verify "$target" "$stage/new-root" "$1" "$2" "$3"
}
n1_upgrade_retire_confirmed() {
    if [[ -e "$tx" || -L "$tx" ]]; then
        n1_engine_archive_confirmed "$tx" "$history" /boot "$store" /etc/n1-build/factory.ref \
            "$active" "$n1_running_uuid" "$n1_running_commit" "$n1_running_revision" \
            "$n1_running_kernel" "$n1_running_bootid" "$n1_running_release" ||
            die '上次启动文件处理尚未完成校验。请保持设备运行，通过 SSH 检查更新日志。'
    fi
    # Only prune when both slot references can be independently read. An empty
    # or unrecognized inactive root deliberately prevents deletion.
    n1_upgrade_prune || echo '暂缓清理出厂归档。' >&2
    stage_idle || die '更新临时文件清理失败，请通过 SSH 查看更新日志。'
}
n1_upgrade_prune() (
    local mp=$stage/prune-root mounts current previous entries
    [[ ! -e "$tx" && ! -L "$tx" ]] || exit 1
    current=$(n1_engine_ref /etc/n1-build/factory.ref) || exit 1
    mkdir -p "$mp" || exit 1
    # Guard the same target with the normal writer mountpoint contract.
    n1_device_guard "$target" "$inactive" "$stage/new-root" || exit 1
    mounts=$(n1_mountpoints "$target") || exit 1
    if [[ -n "$mounts" ]]; then
        [[ "$mounts" == "/mnt/${disk}p${inactive}" ]] || exit 1
        n1_device_mount_matches "$target" "$mounts" rw || exit 1
        umount "$mounts" || exit 1
    fi
    mounts=$(n1_mountpoints "$target") || exit 1
    [[ -z "$mounts" && ! -L "$mp" && $(realpath "$mp") == "$mp" ]] || exit 1
    entries=$(find "$mp" -mindepth 1 -maxdepth 1 -print) || exit 1
    [[ -z "$entries" ]] || exit 1
    mount -t btrfs -o ro,rescue=nologreplay,subvolid=5 "$target" "$mp" || exit 1
    trap 'umount "$mp" || exit 1' EXIT
    n1_device_mount_matches "$target" "$mp" ro || exit 1
    [[ ! -L "$mp/etc" && ! -L "$mp/etc/n1-build" ]] || exit 1
    previous=$(n1_engine_ref "$mp/etc/n1-build/factory.ref") || exit 1
    n1_factory_prune "$store" "$current" "$previous" || exit 1
)
