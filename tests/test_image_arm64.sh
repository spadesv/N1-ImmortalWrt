#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-only
# Run in a private mount and PID namespace on the ARM64 Actions runner.
set -Eeuo pipefail
[[ $EUID == 0 && $$ == 1 && $(uname -m) == aarch64 ]]
export LC_ALL=C
shopt -s nullglob
images=(dist/release/*.img.gz)
[[ ${#images[@]} == 1 && -s dist/migration.tar ]]
(cd dist/release && sha256sum -c SHA256SUMS)
work=$(mktemp -d)
loops=()
cleanup() {
    cd /
    if findmnt -rn -o TARGET | grep "^$work/" >/dev/null; then
        while read -r path; do
            umount "$path" || return 1
        done < <(findmnt -rn -o TARGET | grep "^$work/" | sort -r)
    fi
    for device in "${loops[@]}"; do losetup -d "$device" || return 1; done
    rm -rf -- "$work"
}
trap cleanup EXIT
gzip -dc "${images[0]}" > "$work/disk"
source_disk=$(losetup -rPf --show "$work/disk")
loops+=("$source_disk")
live=$work/live
mkdir "$live" "$work/image" "$work/result"
mount -t btrfs -o ro,rescue=nologreplay,subvolid=5 "${source_disk}p2" "$work/image"
[[ $(cat "$work/image/etc/n1-build/source-commit") == "$1" ]]
cmp dist/build-revision.txt "$work/image/etc/n1-build/build-revision"
(cd "$work/image/.factory"; sha256sum -c SHA256SUMS)
# Test defaults in a separate copy, with no live host devices or kernel mounts.
preset=$work/preset
mkdir -p "$preset"/{tmp,dev,fixture}
ln -s tmp "$preset/var"
ln -s lib "$preset/lib64"
tar -xzpf "$work/image/.factory/rootfs.tar.gz" -C "$preset"
mknod -m 666 "$preset/dev/null" c 1 3
mknod -m 666 "$preset/dev/urandom" c 1 9
cp tests/check_firstboot.sh "$preset/fixture/firstboot-test"
cp tests/check_restore_arm64.sh "$preset/fixture/restore-test"
env -i PATH=/usr/sbin:/usr/bin:/sbin:/bin HOME=/root LC_ALL=C chroot "$preset" /bin/sh /fixture/firstboot-test

tar -xzpf "$work/image/.factory/rootfs.tar.gz" -C "$live"
mkdir -p "$live"/{boot,tmp/lock,dev,sys,proc,run,mnt,image,stage,fixture}
chmod 1777 "$live/tmp"
ln -s tmp "$live/var"
ln -s lib "$live/lib64"
mount --bind "$work/image" "$live/image"
mount --bind /sys "$live/sys"
mount -o remount,bind,ro "$live/sys"
mount -t proc proc "$live/proc"
ln -s /proc/self/fd "$live/dev/fd"
for dev in null zero random urandom; do
    touch "$live/dev/$dev"
    mount --bind "/dev/$dev" "$live/dev/$dev"
done
tar -xf dist/migration.tar -C "$live/fixture"
cp tests/prepare_migration.sh "$live/fixture/"
# Expose only the disposable loop devices. No host disks or boot partition.
read -r boot_mb root_mb < <(python3 -c 'from scripts.n1_layout import EMMC_BOOT, ROOT; print(EMMC_BOOT, ROOT)')
for slot in boot a b shared; do
    size=${root_mb}M
    [[ $slot != boot ]] || size=${boot_mb}M
    [[ $slot != shared ]] || size=4G
    truncate -s "$size" "$work/$slot"
    device=$(losetup -f --show "$work/$slot")
    loops+=("$device")
    touch "$live$device"
    mount --bind "$device" "$live$device"
done
boot=${loops[1]}
a=${loops[2]}
b=${loops[3]}
# BusyBox df resolves paths against the mounts visible inside the chroot.
# Use a disposable shared filesystem for both package and upgrade staging.
shared=${loops[4]}
mkfs.btrfs -q -m single "$shared"
mount -t btrfs "$shared" "$live/stage"
mkfs.vfat -F32 -n EMMC_BOOT "$boot"
mount -t vfat "$boot" "$live/boot"
mkfs.btrfs -q -m single "$a"
tar --no-same-owner --no-same-permissions -xzf "$work/image/.factory/boot.tar.gz" -C "$live/boot"
for ext in ini cmd scr; do mv "$live/boot/boot-emmc.$ext" "$live/boot/boot.$ext"; done
if [[ $(cat "$work/image/.factory/boot-mode") == 1 ]]; then
    cp "$live/boot/u-boot.ext" "$live/boot/u-boot.emmc"
fi
sed -i -E "s/root=UUID=[^[:space:]]+/root=UUID=$(blkid -s UUID -o value "$a")/" "$live/boot/uEnv.txt"
# Use the packaged functions, without the CLI entry point or device reboot.
sed -e '/^main "\$@"/d' -e 's|/sbin/reboot|:|g' "$live/usr/libexec/n1/upgrade" > "$live/test-upgrade"
run_inside() {
    env -i PATH=/usr/sbin:/usr/bin:/sbin:/bin HOME=/root LC_ALL=C chroot "$live" /bin/bash -seu -- "$@"
}
# Only emulate hardware identity and the reboot. All target writes go to
# the two disposable loops, with the real transaction and partition writer.
cat >"$live/fixture/slots" <<'ARM'
stage=/stage/.n1-upgrade
shared=/stage
mkdir -p "$stage"
stage_id=$(stat -c '%d:%i' "$stage")
upload=$stage/firmware.img.gz
root=$1
target=$2
active=$3
inactive=$((5-active))
disk=test
[[ "$root" =~ ^/dev/loop[0-9]+$ && "$target" =~ ^/dev/loop[0-9]+$ && "$root" != "$target" ]]
n1_load_engine
n1_load_engine() { :; }
n1_runtime_observe() {
    n1_running_root=$root
    n1_running_slot=$active
    n1_shared=$shared
    n1_running_uuid=$(blkid -s UUID -o value "$root")
    n1_running_commit=$(cat /etc/n1-build/source-commit)
    n1_running_revision=$(cat /etc/n1-build/build-revision)
    n1_running_kernel=$(sed -n 's/^KERNEL_RELEASE=//p' /etc/n1-build/build.env)
    n1_running_release=$(sed -n "s/^DISTRIB_RELEASE='\([0-9.]*\)'$/\1/p" /etc/openwrt_release)
    n1_running_bootid=$fixture_bootid
}
n1_upgrade_open_guard() { [[ "$root" != "$target" ]]; }
n1_device_guard() {
    [[ "$1" == "$target" && "$1" != "$root" && "$2" == "$inactive" && "$3" == "$stage/new-root" ]] &&
    [[ $(blkid -s UUID -o value "$root") == "$n1_running_uuid" ]] &&
    n1_boot_validate_selector /boot/uEnv.txt "$active" "$n1_running_uuid" 1 >/dev/null
}
n1_tx_runtime_ready() { :; }
fixture_bootid=$(cat /proc/sys/kernel/random/uuid)
if [[ -e "$stage/awaiting-uuid" ]]; then
    n1_runtime_observe
    tx=$shared/.n1-transactions/current
    store=$shared/.n1-factory
    [[ $(cat "$tx/phase") == awaiting-boot-confirmation ]]
    n1_runtime_confirm_transaction "$tx" /boot "$store" /etc
    n1_runtime_finish_status "$stage" "$n1_running_uuid" awaiting-boot-confirmation
    [[ $(cat "$stage/state") == done && $(cat "$tx/phase") == confirmed ]]
fi
ARM
run_inside "$a" "$b" 2 <<'ARM'
source /test-upgrade
trap 'echo "ARM64 test failed: $BASH_COMMAND (line $LINENO)" >&2' ERR
source /usr/libexec/n1/packages.sh
echo 'Checking signed package migration on ARM64'
cd /fixture
bash /fixture/prepare_migration.sh /fixture
mkdir -p live/etc/apk /stage/work
df -Pk /stage/work /stage /boot
printf 'base\nextra-app\n' > live/etc/apk/world
n1_extract_package_root /fixture/image/.factory /stage/work
n1_prepare_packages /fixture/live /stage/work/prepared-root /stage/work "" /fixture/image/.factory
[[ $(cat "$prepared_root/usr/bin/extra-app") == app ]]
[[ $(cat "$prepared_root/usr/lib/extra-dep/data") == dependency ]]
grep -Fx extra-app "$prepared_root/etc/apk/world"
apk --root "$prepared_root" --no-network info -e extra-app
apk --root "$prepared_root" --no-network info -e extra-dep
cd /
echo 'Checking upgrade with HomeProxy settings'
source /fixture/slots
mkdir -p /etc/homeproxy/rules
echo keep > /etc/homeproxy/rules/n1-test
chmod 600 /etc/homeproxy/rules/n1-test
setfattr -n user.n1-test -v rule /etc/homeproxy/rules/n1-test
echo shared >/stage/n1-user-test
# The runner already mounted the candidate read-only.
reuse_image() {
    image_root=/image
    payload=/image/.factory
    validate_payload
    n1_upgrade_target_identity
}
# The bind mount is owned by the test harness for the entire run.
close_image() { image_root=''; }
guard_live_packages check
exec 7>&-
install keep fixture
[[ $(cat "$stage/state") == awaiting ]]
ARM
check_slot() {
    mount -t btrfs -o ro "$1" "$work/result"
    local uuid
    uuid=$(blkid -s UUID -o value "$1")
    grep -F "root=UUID=$uuid" "$live/boot/uEnv.txt"
    grep -Fx "UUID=$uuid / btrfs compress=zstd:1 0 1" "$work/result/etc/fstab"
    local ref
    ref=$(cat "$work/result/etc/n1-build/factory.ref")
    [[ "$ref" == "$(sha256sum "$work/image/.factory/SHA256SUMS" | cut -d' ' -f1)" ]]
    cmp "$live/stage/.n1-factory/$ref/SHA256SUMS" "$work/image/.factory/SHA256SUMS"
    [[ $(readlink "$work/result/etc/rc.d/S99n1-boot-confirm") == ../init.d/n1-boot-confirm ]]
    grep -Fx "LINUX=/n1-slots/p$2/zImage" "$live/boot/uEnv.txt"
    [[ $(btrfs property get -ts "$work/result/.snapshots/etc-001" ro) == ro=true ]]
    [[ ! -e "$live/stage/.n1-upgrade/boot-backup/pending" ]]
}
check_slot "$b" 3
sample=etc/homeproxy/rules/n1-test
[[ $(cat "$work/result/$sample") == keep && $(stat -c %a "$work/result/$sample") == 600 ]]
[[ $(getfattr --only-values -n user.n1-test "$work/result/$sample") == rule ]]
cp "$work/result/etc/n1-build/factory.ref" "$live/etc/n1-build/"
umount "$work/result"
run_inside "$b" "$a" 3 <<'ARM'
source /test-upgrade
trap 'echo "ARM64 test failed: $BASH_COMMAND (line $LINENO)" >&2' ERR
echo 'Checking factory reset from the retained archive'
source /fixture/slots
install clean reset
[[ $(cat "$stage/state") == awaiting ]]
ARM
check_slot "$a" 2
[[ ! -e "$work/result/$sample" && -f "$work/result/etc/uci-defaults/zz-spadesv-n1" ]]
cmp "$work/result/etc/n1-build/factory.ref" "$live/etc/n1-build/factory.ref"
[[ $(find "$live/stage/.n1-factory" -mindepth 1 -maxdepth 1 -type d | wc -l) == 1 ]]
run_inside "$a" "$b" 2 <<'ARM'
source /test-upgrade
source /fixture/slots
[[ $(cat "$stage/state") == done && $(cat /stage/n1-user-test) == shared ]]
ARM
echo 'ARM64 package migration, Btrfs upgrade, FAT32 boot switch, modeled boot confirmation and reset passed.'
