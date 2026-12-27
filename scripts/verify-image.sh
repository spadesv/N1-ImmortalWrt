#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-only
# SPDX-FileCopyrightText: 2026 SpadesV
# Run as root on the build host. Mount the newly built file read-only.
set -Eeuo pipefail
project=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
source "$project/scripts/lib.sh"
image=${1:?Pass the packaged N1 .img.gz}
temp=$(mktemp -d)
loop=''
cleanup() {
    mountpoint -q "$temp/root" && umount "$temp/root" || true
    mountpoint -q "$temp/boot" && umount "$temp/boot" || true
    [[ -z "$loop" ]] || losetup -d "$loop"
    rm -rf -- "$temp"
}
trap cleanup EXIT
gzip -dc "$image" > "$temp/n1.img"
loop=$(losetup --read-only --partscan --find --show "$temp/n1.img")
mkdir "$temp/root" "$temp/boot"
if ! mount -t btrfs -o ro,rescue=nologreplay,subvolid=5 "${loop}p2" "$temp/root"; then
    echo 'Read-only image mount failed. Partition and kernel diagnostics follow:' >&2
    lsblk -f "$loop" >&2 || true
    blkid "${loop}p1" "${loop}p2" >&2 || true
    btrfs inspect-internal dump-super "${loop}p2" >&2 || true
    dmesg | tail -n 45 >&2 || true
    exit 1
fi
mount -o ro "${loop}p1" "$temp/boot"
root="$temp/root"
python3 "$project/scripts/n1_layout.py" "$temp/n1.img" "$root"
python3 "$project/scripts/audit_autoload.py" "$root" "$KERNEL_RELEASE" "$project/dist/autoload-audit.json"
# The USB installer must use verified factory content, not the live USB root.
cmp "$project/files/common/usr/libexec/n1/install-checks.sh" "$root/usr/libexec/n1/install-checks.sh"
source "$project/files/common/usr/libexec/n1/install-checks.sh"
n1_factory_verify "$root/.factory" "$root" "$KERNEL_RELEASE"
(cd "$temp/boot"; sha256sum -c "$root/.factory/boot-files.sha256")
python3 - "$root/.factory/rootfs.tar.gz" "$root/.factory/boot.tar.gz" "$temp/boot" "$root" "$KERNEL_RELEASE" "$project/dist/kernel-audit.json" "$project/scripts" <<'PYFACTORY'
import hashlib,json,sys,tarfile
from pathlib import Path
if not __debug__:
    raise RuntimeError("Image verification requires Python assertions")
with tarfile.open(sys.argv[1]) as archive:
    names=set(archive.getnames())
    assert {'etc/shadow','etc/rc.local.orig','usr/sbin/emmc','usr/bin/sing-box'} <= names
    assert archive.extractfile('etc/shadow').read().splitlines()[0].split(b':')[1] == b''
    shutdown = archive.getmember('etc/rc.d/K90umount')
    assert shutdown.issym() and shutdown.linkname == '../init.d/umount'
    assert (Path(sys.argv[4]) / shutdown.name).readlink() == Path(shutdown.linkname)
    files = ('etc/fstab', 'etc/config/fstab', 'etc/init.d/umount', 'etc/apk/world', 'etc/n1-build/build.env', 'etc/uci-defaults/zz-spadesv-n1', 'etc/rc.common',
             'usr/share/ucode/luci/template/header.ut', 'usr/lib/lua/luci/i18n/n1.zh-cn.lmo',
             'etc/n1-build/luci-upstream.json', 'www/luci-static/resources/view/system/flash.js',
             'www/luci-static/resources/ui.js')
    # APK resolves generic packages. Both boot paths must use the Flippy payload.
    release = sys.argv[5]
    config = (Path(sys.argv[3]) / f'config-{release}').read_text().splitlines()
    root = Path(sys.argv[4])
    sys.path.insert(0, sys.argv[7])
    import luci_assets
    generated = luci_assets.inventory(root)
    sums = (root/'.factory/system-files.sha256').read_text().splitlines()
    for path in generated:
        assert hashlib.sha256((root/path).read_bytes()).hexdigest() + '  ' + path in sums, path
    files += tuple(generated) + tuple(luci_assets.fingerprint(root))
    mounts = [line.split() for line in (root / 'etc/fstab').read_text().splitlines()
              if line.strip() and not line.lstrip().startswith('#')]
    assert [row[2:4] for row in mounts if row[1] == '/'] == [['btrfs', 'compress=zstd:1']], 'etc/fstab'
    # A matching option on a different mount must not satisfy the root check.
    sections = []
    for line in (root / 'etc/config/fstab').read_text().splitlines():
        fields = line.split()
        if fields[:1] == ['config']:
            sections.append(fields[1:])
        elif sections and fields[:1] == ['option']:
            sections[-1].append(fields[1:])
    options = [row[1:] for section in sections if section[0] == 'mount'
               and ['target', "'/rom'"] in section
               for row in section[1:] if row[:1] == ['options']]
    assert options == [["'compress=zstd:1'"]], 'etc/config/fstab'
    modules = {
        'CONFIG_NETFILTER_NETLINK': 'net/netfilter/nfnetlink',
        'CONFIG_NETFILTER_NETLINK_QUEUE': 'net/netfilter/nfnetlink_queue',
        'CONFIG_NFT_QUEUE': 'net/netfilter/nft_queue',
        'CONFIG_NFT_SOCKET': 'net/netfilter/nft_socket',
        'CONFIG_NFT_TPROXY': 'net/netfilter/nft_tproxy',
        'CONFIG_NF_SOCKET_IPV4': 'net/ipv4/netfilter/nf_socket_ipv4',
        'CONFIG_NF_SOCKET_IPV6': 'net/ipv6/netfilter/nf_socket_ipv6',
        'CONFIG_NF_TPROXY_IPV4': 'net/ipv4/netfilter/nf_tproxy_ipv4',
        'CONFIG_NF_TPROXY_IPV6': 'net/ipv6/netfilter/nf_tproxy_ipv6',
        'CONFIG_TUN': 'drivers/net/tun',
        'CONFIG_DUMMY': 'drivers/net/dummy',
    }
    for symbol, module in modules.items():
        if f'{symbol}=y' in config:
            continue
        assert f'{symbol}=m' in config, f'Missing kernel facility: {symbol}'
        path = f'lib/modules/{release}/kernel/{module}.ko'
        assert f'vermagic={release} '.encode() in (root / path).read_bytes(), path
        files += (path,)
    # Verify every enabled module and its dependencies against Flippy's
    # original bytes. Also compare the factory / upgrade copy below.
    audit = json.loads(Path(sys.argv[6]).read_text())
    assert audit['kernel'] == release
    expected = dict(audit['core']['module_sha256'])
    for group in ('wireguard', 'dae', 'docker'):
        feature = audit['network'][group]
        assert not feature['issues'], feature['issues']
        expected.update(feature['module_sha256'])
    folder = root / 'lib/modules' / release / 'kernel'
    for module in folder.rglob('*.ko'):
        if module.name in expected:
            assert not module.is_symlink(), module
            assert hashlib.sha256(module.read_bytes()).hexdigest() == expected.pop(module.name), module
            files += (str(module.relative_to(root)),)
    assert not expected, f'Missing Flippy network modules: {list(expected)}'
    autoload = {
        'nfnetlink-queue': {'nfnetlink_queue'},
        'nft-queue': {'nft_queue'},
        'nf-socket': {'nf_socket_ipv4', 'nf_socket_ipv6'},
        'nft-socket': {'nft_socket'},
        '34-dummy': {'dummy numdummies=0'},
    }
    for name, entries in autoload.items():
        path = 'etc/modules.d/' + name
        assert set((root / path).read_text().splitlines()) == entries, path
        files += (path,)
    for item in sorted(map(archive.getmember, files), key=lambda member: member.offset):
        assert archive.extractfile(item).read() == (root / item.name).read_bytes(), item.name
    assert not any(n.startswith(('root/.ssh','root/.ash_history','etc/dropbear/dropbear_','etc/ssh/ssh_host_')) for n in names)
    wrong = [(m.name, m.uid, m.gid) for m in archive if m.uid != 0 or m.gid != 0]
    assert not wrong, 'Unexpected factory file owners: ' + repr(wrong[:10])
expected = 'dtb/amlogic/meson-gxl-s905d-phicomm-n1.dtb'
boot = Path(sys.argv[3])
assert sorted(str(p.relative_to(boot)) for p in (boot / 'dtb').rglob('*') if not p.is_dir()) == [expected], 'Unexpected BOOT device-tree files'
with tarfile.open(sys.argv[2]) as archive:
    env = (boot / 'uEnv.txt').read_bytes()
    assert archive.extractfile('./uEnv.txt').read() == env, 'uEnv.txt'
    flags = [arg for line in env.decode().splitlines() if line.startswith('APPEND=')
             for arg in line[7:].split() if arg.startswith('rootflags=')]
    assert flags == ['rootflags=compress=zstd:1'], 'uEnv.txt rootflags'
    required = {'zImage', 'uInitrd', expected, f'config-{release}'}
    assert set(audit['boot_sha256']) == required
    for name, digest in audit['boot_sha256'].items():
        assert hashlib.sha256((boot / name).read_bytes()).hexdigest() == digest, name
        assert hashlib.sha256(archive.extractfile('./' + name).read()).hexdigest() == digest, name
    trees = [m.name.removeprefix('./') for m in archive
             if not m.isdir() and m.name.removeprefix('./').startswith('dtb/')]
    assert trees == [expected], 'Unexpected factory device-tree files'
PYFACTORY
# Btrfs firstboot recovery requires this initial read-only Btrfs snapshot.
btrfs subvolume list "$root" | grep -Eq 'path \.snapshots/etc-000$'
btrfs property get -ts "$root/.snapshots/etc-000" ro | grep -qx 'ro=true'
[[ -d "$root/lib/modules/$KERNEL_RELEASE" ]]
[[ -f "$temp/boot/config-$KERNEL_RELEASE" ]]
grep -q "DISTRIB_RELEASE='$FIRMWARE_VERSION'" "$root/etc/openwrt_release"
for file in "etc/init.d/$PROXY_SERVICE" www/cgi-bin/luci etc/uci-defaults/zz-spadesv-n1 usr/libexec/n1/proxy-preset.sh \
    etc/init.d/n1-hardware usr/sbin/n1-install usr/sbin/emmc usr/libexec/n1/poweroff usr/libexec/n1/upgrade usr/libexec/n1/backup usr/libexec/n1/packages.sh usr/libexec/n1/mounts.sh usr/sbin/openwrt-install-amlogic; do
    [[ -x "$root/$file" && $(stat -c %u:%g "$root/$file") == 0:0 ]]
done
cmp "$project/files/common/etc/hotplug.d/block/10-mount" "$root/etc/hotplug.d/block/10-mount"
[[ $(cat "$root/etc/n1-build/upgrade-abi") == 1 ]]
[[ $(cat "$root/etc/n1-build/transaction-abi") == 1 ]]
[[ $(readlink "$root/etc/rc.d/S99n1-boot-confirm") == ../init.d/n1-boot-confirm ]]
[[ -x "$root/etc/init.d/n1-boot-confirm" && -x "$root/usr/libexec/n1/boot-confirm" ]]
for lib in boot-slots transaction engine factory-store runtime-confirm device-writer root-populate upgrade-device; do
    bash -n "$root/usr/libexec/n1/$lib.sh"
done
cmp "$project/files/common/etc/n1-build/identity.json" "$root/etc/n1-build/identity.json"
cmp "$project/NOTICE" "$root/usr/share/n1/NOTICE"
[[ ! -e "$root/usr/sbin/openwrt-update-amlogic" && ! -e "$root/usr/sbin/openwrt-ddbr" ]]
modules=(nf_flow_table nf_flow_table_inet nft_flow_offload)
for module in "${modules[@]}"; do
    grep -qx "CONFIG_${module^^}=y" "$temp/boot/config-$KERNEL_RELEASE" && continue
    found=$(find "$root/lib/modules/$KERNEL_RELEASE/kernel" -type f -name "$module.ko" -print -quit)
    [[ -n "$found" ]]
done
# Do not ship generic ImageBuilder kernel modules beside the pinned Flippy tree.
mapfile -t module_releases < <(find "$root/lib/modules" -mindepth 1 -maxdepth 1 -type d -printf '%f\n')
[[ ${#module_releases[@]} -eq 1 && ${module_releases[0]} == "$KERNEL_RELEASE" ]]
grep -Eq '^CONFIG_BTRFS_FS=[ym]$' "$temp/boot/config-$KERNEL_RELEASE"
if grep -q '^CONFIG_BTRFS_FS=m$' "$temp/boot/config-$KERNEL_RELEASE"; then
    found=$(find "$root/lib/modules/$KERNEL_RELEASE/kernel" -type f -name 'btrfs.ko' -print -quit)
    [[ -n "$found" ]]
fi
cmp "$project/files/common/etc/uci-defaults/zz-spadesv-n1" "$root/etc/uci-defaults/zz-spadesv-n1"
cmp "$project/dist/build.env" "$root/etc/n1-build/build.env"
cmp "$project/dist/build-revision.txt" "$root/etc/n1-build/build-revision"
grep -Fxq "KERNEL_RELEASE=$KERNEL_RELEASE" "$root/etc/n1-build/build.env"
grep -Fxq "PACKIT_COMMIT=$PACKIT_COMMIT" "$root/etc/n1-build/build.env"
grep -Fxq "N1_DEFAULT_LAN_IP=$N1_DEFAULT_LAN_IP" "$root/etc/n1-build/build.env"
cmp "$project/files/common/etc/sysctl.d/99-n1-bypass.conf" "$root/etc/sysctl.d/99-n1-bypass.conf"
cmp "$project/files/$N1_SYSTEM/usr/libexec/n1/proxy-preset.sh" "$root/usr/libexec/n1/proxy-preset.sh"
python3 "$project/scripts/check-rootfs.py" "$root" "$temp/rootfs-audit.json"
cmp "$project/files/common/usr/libexec/platform/packet-steering.sh" "$root/usr/libexec/platform/packet-steering.sh"
[[ -x "$root/usr/libexec/platform/packet-steering.sh" ]]
[[ -x "$root/usr/bin/perl" && -x "$root/usr/sbin/balethirq.pl" ]]
[[ -f "$root/etc/balance_irq" ]]
for script in usr/sbin/openwrt-install-amlogic \
    usr/sbin/openwrt-backup sbin/firstboot; do
    [[ -x "$root/$script" ]]
    bash -n "$root/$script"
done
# No optional application provisioning may remain in the eMMC installer.
if grep -Eiq 'docker|adguard' "$root/usr/sbin/openwrt-install-amlogic" \
    "$root/etc/first_run.sh"; then
    echo 'Unwanted application setup remains in eMMC installer' >&2
    exit 1
fi
# Execute version queries only under userspace emulation, never target disk tools.
qemu-aarch64 -L "$root" "$root/sbin/kmod" --version > "$project/dist/kmod-version.txt"
qemu-aarch64 -L "$root" "$root/usr/bin/sing-box" version > "$project/dist/sing-box-version.txt"
[[ -s "$temp/boot/dtb/amlogic/meson-gxl-s905d-phicomm-n1.dtb" ]]
[[ -s "$temp/boot/u-boot-n1.bin" ]]
[[ $(stat -c %s "$root/lib/u-boot/u-boot-2015-phicomm-n1.bin") == 4194304 ]]
grep -Fq 'meson-gxl-s905d-phicomm-n1.dtb' "$temp/boot/uEnv.txt"
backup_paths=(etc/homeproxy/certs/ etc/homeproxy/ruleset/
              etc/homeproxy/rules etc/homeproxy/userlist etc/homeproxy/userlist.txt
              etc/homeproxy/resources/direct_list.txt etc/homeproxy/resources/proxy_list.txt)
cmp "$project/files/common/etc/amlogic_backup_list.conf" "$root/etc/amlogic_backup_list.conf"
if grep -Eiq 'docker|adguardhome|openclash|transmission' "$root/usr/sbin/openwrt-backup"; then
    echo 'Generic application backup defaults remain in N1 image' >&2
    exit 1
fi

for path in "${backup_paths[@]}"; do
    grep -Fxq "./$path" "$root/etc/amlogic_backup_list.conf"
done
grep -Fxq '/usr/libexec/platform/packet-steering.sh >/dev/null 2>&1' "$root/etc/rc.local"
# Presentation and hardware defaults were finalized before the etc snapshot.
[[ ! -e "$root/etc/profile.d/30-sysinfo.sh" ]]
[[ ! -e "$root/usr/share/luci/menu.d/luci-app-amlogic.json" ]]
[[ -L "$root/etc/rc.d/S18n1-hardware" ]]
[[ -x "$root/usr/sbin/n1-install" && -x "$root/etc/init.d/n1-hardware" ]]
cmp "$project/files/common/etc/init.d/n1-hardware" "$root/etc/init.d/n1-hardware"
cmp "$root/etc/banner" "$root/.snapshots/etc-000/banner"
cmp "$root/etc/rc.local.orig" "$root/.snapshots/etc-000/rc.local.orig"
cmp "$project/files/common/etc/uci-defaults/zz-spadesv-led" "$root/etc/uci-defaults/zz-spadesv-led"
[[ -L "$root/etc/rc.d/S96led" && -x "$root/etc/init.d/led" ]]
if grep -Fq 'n1:white:status' "$root/etc/rc.local" "$root/etc/rc.local.orig"; then
    echo 'rc.local must not override LuCI LED settings' >&2
    exit 1
fi
[[ $(wc -l < "$root/etc/model_database.txt") -eq 1 ]]
cp "$root/etc/n1-build/native-audit.json" "$project/dist/native-audit.json"
(cd "$root"; sha256sum usr/sbin/balethirq.pl etc/balance_irq \
    usr/libexec/platform/packet-steering.sh etc/rc.local) \
    > "$project/dist/network-steering-sha256sums.txt"
{
    echo 'Packaged N1 image: static audit passed'
    echo "$DISTRIBUTION: $FIRMWARE_VERSION"
    echo "Kernel: $KERNEL_RELEASE"
    echo "Flippy packit commit: $PACKIT_COMMIT"
    echo "Project commit: $(git -c safe.directory="$project" -C "$project" rev-parse HEAD)"
    echo 'Ownership: CGI, init script, preset uid/gid 0:0'
    echo 'N1 preset and sysctl: identical to project sources'
    echo 'Kernel module files: present for selected release'
    echo 'Module directory: only the pinned Flippy release'
    echo 'Btrfs: kernel support and target userspace tools present'
    echo 'Initial etc snapshot: .snapshots/etc-000 exists and is read-only'
    echo 'Network steering: one platform entry for netifd and rc.local'
    echo 'Runtime USB, network, DNS, proxy and reboot acceptance: PENDING'
} > "$project/dist/image-audit.txt"
chmod 0644 "$project/dist/image-audit.txt" "$project/dist/network-steering-sha256sums.txt"
