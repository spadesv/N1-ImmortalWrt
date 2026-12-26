#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
# SPDX-FileCopyrightText: 2026 SpadesV
"""Test validation and upgrade failures with temporary files and fake devices."""
import gzip
import hashlib
import io
import json
import os
import re
import runpy
import shutil
import subprocess
import tarfile
import tempfile
import time
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
read_settings = runpy.run_path(str(PROJECT / 'scripts/build_metadata.py'))['read_settings']
default_ip = read_settings(PROJECT / 'config/common.env')['N1_DEFAULT_LAN_IP']
COMMIT = 'a' * 40
localize = runpy.run_path(str(PROJECT / 'scripts/cli_i18n.py'))['localize']
messages = json.loads((PROJECT / 'config/cli-i18n.json').read_text())
SOURCE = localize((PROJECT / 'files/common/usr/libexec/n1/upgrade').read_text(), messages)


def write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)


def archive(path, files):
    with tarfile.open(path, 'w:gz') as stream:
        for name, content in files.items():
            data = content.encode()
            info = tarfile.TarInfo(name)
            info.size = len(data)
            if name.startswith('etc/init.d/'):
                info.mode = 0o755
            stream.addfile(info, io.BytesIO(data))


def checksum(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


with tempfile.TemporaryDirectory() as temporary:
    work = Path(temporary)
    stage = work / 'stage'
    stage.mkdir()
    upload = stage / 'firmware.img.gz'
    image_root = work / 'source-root'
    factory = image_root / '.factory'
    factory.mkdir(parents=True)
    identity = json.loads((PROJECT / 'files/common/etc/n1-build/identity.json').read_text())
    rootfiles = {
        'etc/n1-build/identity.json': json.dumps(identity),
        'etc/n1-build/upgrade-abi': '1\n',
        'etc/n1-build/source-commit': COMMIT + '\n',
        'etc/n1-build/build-revision': 'r11 · aaaaaaa\n',
        'etc/openwrt_release': "DISTRIB_RELEASE='25.12.2'\n",
        'etc/config/system': 'fixture\n',
        'etc/rc.common': 'new service helper\n',
        'etc/init.d/cron': '#!/bin/sh\nUSE_PROCD=1\n',
        'etc/apk/world': 'base\n',
        'etc/apk/keys/official.pem': 'new key',
        'etc/shadow': 'root::0:0:99999:7:::\nsing-box:!:1:0:99999:7:::\n',
        'www/luci-static/resources/n1/upgrade.js': 'new upgrade view\n',
        'usr/lib/lua/luci/i18n/n1.zh-cn.lmo': 'new translations\n',
    }
    for name, content in rootfiles.items():
        write(image_root / name, content)
    (image_root / 'etc/init.d/cron').chmod(0o755)
    bootfiles = {f'./{name}': 'fixture' for name in [
        'zImage', 'uInitrd', 'dtb/amlogic/meson-gxl-s905d-phicomm-n1.dtb',
        'boot-emmc.ini', 'boot-emmc.cmd', 'boot-emmc.scr',
    ]}
    bootfiles['./uEnv.txt'] = 'APPEND=root=UUID=old-root\n'

    def reset():
        archive(factory / 'rootfs.tar.gz', rootfiles)
        archive(factory / 'boot.tar.gz', bootfiles)
        write(factory / 'boot-mode', '0\n')
        write(factory / 'system-files.sha256',
              hashlib.sha256((COMMIT + '\n').encode()).hexdigest() + '  etc/n1-build/source-commit\n')
        write(factory / 'boot-files.sha256',
              hashlib.sha256(bootfiles['./zImage'].encode()).hexdigest() + '  zImage\n')
        update_sums()
        # The mock loop device supplies the filesystem above. Only the image
        # size thresholds are scaled down for exercising real gzip I/O here.
        with gzip.open(upload, 'wb') as stream:
            stream.write(b'\0' * 1048576)

    def update_sums():
        names = ['rootfs.tar.gz', 'boot.tar.gz', 'boot-mode',
                 'system-files.sha256', 'boot-files.sha256']
        write(factory / 'SHA256SUMS', ''.join(checksum(factory / n) + '  ' + n + '\n' for n in names))

    helper = work / 'helper'
    source = SOURCE.removesuffix('main "$@"\n')
    source = source.replace('536870912', '1048576').replace('2147483648', '8388608')
    mountinfo = work / 'mountinfo'
    idle_mounts = '1 0 8:1 / / rw - btrfs /dev/sda1 rw\n'
    mountinfo.write_text(idle_mounts)
    mounts_helper = work / 'mounts.sh'
    mounts_helper.write_text((PROJECT / 'files/common/usr/libexec/n1/mounts.sh').read_text().replace('/proc/self/mountinfo', str(mountinfo)))
    source = source.replace('source /usr/libexec/n1/mounts.sh', 'source "' + str(mounts_helper) + '"')
    source = source.replace('/proc/self/mountinfo', str(mountinfo))
    boot_id = work / 'boot-id'
    boot_id.write_text('boot-id-1\n')
    source = source.replace('/proc/sys/kernel/random/boot_id', str(boot_id))
    interrupted = work / 'restore-incomplete'
    source = source.replace('/.reserved/.n1-restore', str(interrupted))
    helper.write_text(source)
    binary = work / 'bin'
    binary.mkdir()
    parser = binary / 'jsonfilter'
    write(parser, '''#!/usr/bin/env python3
import json, sys
args = sys.argv
print(json.load(open(args[args.index('-i') + 1]))[args[args.index('-e') + 1][2:]])
''')
    parser.chmod(0o755)
    env = {**os.environ, 'PATH': str(binary) + ':' + os.environ['PATH']}
    mocks = r'''
source "$1"
# The live runtime is an ImmortalWrt 25.12.2 system in this fixture.
sed() {
    if [[ "${@: -1}" == /etc/openwrt_release ]]; then
        printf '25.12.2\n'
    else
        command sed "$@"
    fi
}
stage=$2; upload=$stage/firmware.img.gz; target=fixture; source_root=$4
sleep() { :; }
df() { printf 'Filesystem 1024-blocks Used Available Capacity Mounted on\nfixture 4194304 0 4194304 0%% /fixture\n'; }
lsblk() {
    if [[ "$*" == *PATH,MAJ:MIN* ]]; then printf '%s\n' '/dev/loop999999 7:999  ' '/dev/loop999999p1 7:1000  ' '/dev/loop999999p2 7:1001  ';
    elif [[ "$*" == *UUID* ]]; then echo running-root-uuid;
    elif [[ "$*" != *MOUNTPOINTS* ]]; then echo 2147483648; fi
}
losetup() {
    if [[ "$1" == -j ]]; then return 0;
    elif [[ "$1" == --read-only && "$*" == *--partscan* ]]; then echo /dev/loop999999;
    elif [[ "$1" != -d || "$2" != /dev/loop999999 ]]; then return 90; fi
}
mount() {
    local last=${@: -1}
    if [[ "$last" == "$stage/new-root" ]]; then echo "$*" >>"$stage/calls"; fi
    if [[ "$last" == "$stage/image-root" ]]; then cp -a "$source_root/." "$last/"; fi
}
umount() { [[ "$1" == "$stage/"* ]]; }
'''

    def run(script, expected=''):
        return subprocess.run(['bash', '-c', mocks + '\n' + script, 'test',
                               str(helper), str(stage), expected, str(image_root)],
                              capture_output=True, text=True, env=env)

    reset()
    result = run('inspect "$3"; close_image', checksum(upload))
    assert result.returncode == 0, result.stderr
    preset_path = 'etc/uci-defaults/zz-spadesv-n1'
    build_env_path = 'etc/n1-build/build.env'
    rootfiles[build_env_path] = (PROJECT / 'config/common.env').read_text()
    rootfiles[preset_path] = (PROJECT / 'files/common' / preset_path).read_text()
    check_worker = '''
layout() { lock=$stage/lock; root=old-root; }
check_software() { package_count=0; }
'''
    interrupted.mkdir()
    for operation in ('prepare','reset yes','start keep'):
        result = run(check_worker + 'main ' + operation)
        assert result.returncode and '配置恢复未完成' in result.stderr, result.stderr
    interrupted.rmdir()
    for mode, address in [('clean', default_ip), ('keep', '')]:
        reset()
        result = run(check_worker + f'main check {mode}; wait "$!"')
        assert result.returncode == 0, result.stderr
        assert (stage / 'info').read_text().splitlines()[4] == address
    rootfiles[build_env_path] = 'FIRMWARE_VERSION=25.12.2\n'
    rootfiles[preset_path] = "set network.lan.ipaddr='192.168.2.2'\n"
    reset()
    result = run(check_worker + 'main check clean; wait "$!"')
    assert result.returncode == 0, result.stderr
    assert (stage / 'info').read_text().splitlines()[4] == '192.168.2.2'
    assert run('expand_image() { return 91; }; reuse_image "$3"; close_image', checksum(upload)).returncode == 0
    result = run(check_worker + 'expand_image() { return 91; }; main check keep "$3"; wait "$!"', checksum(upload))
    assert result.returncode == 0, result.stderr
    assert (stage / 'check-mode').read_text().strip() == 'keep'
    result = run('lsblk() { echo 1024; }; reuse_image "$3"', checksum(upload))
    assert result.returncode != 0, 'Reuse must recheck target capacity'
    # At exactly 256 MiB reserve plus 1 MiB used on BOOT, only a
    # hard-linked reset fits. A staged copy should not be counted twice.
    budget = r"""
df() { printf 'header\nfixture 4194304 1024 263168 1%% /fixture\n'; }
rootbytes=1024; bootbytes=0; payload=$source_root/.factory
"""
    result = run(budget + 'N1_LANG=en; check_capacity upgrade')
    assert result.returncode and 'Required: 258 MiB. Available: 257 MiB.' in result.stderr, result.stderr
    assert run(budget + 'check_capacity reset').returncode == 0
    result = run(budget + 'require_shared_space $((768*1024*1024))')
    assert result.returncode and '至少需要 768 MiB' in result.stderr
    result = run(budget + 'check_capacity upgrade')
    assert result.returncode != 0 and '当前可用 257 MiB' in result.stderr
    assert run(budget + 'bootbytes=1048576; check_capacity staged').returncode == 0
    assert run(budget + 'bootbytes=1; check_capacity reset').returncode != 0
    assert run(budget + 'df() { return 1; }; check_capacity reset').returncode != 0
    boot_id.write_text('boot-id-2\n')
    assert run('reuse_image "$3"', checksum(upload)).returncode != 0, 'Reboot invalidates staged image'
    boot_id.write_text('boot-id-1\n')
    write(stage / 'image.img', 'modified staged image')
    assert run('reuse_image "$3"', checksum(upload)).returncode != 0
    assert run('inspect "$3"; close_image', checksum(upload)).returncode == 0
    old_digest = checksum(upload)
    upload.write_bytes(upload.read_bytes() + b'replacement')
    assert run('reuse_image "$3"', old_digest).returncode != 0
    reset()
    assert run(check_worker + 'main check clean; wait "$!"').returncode == 0
    discard = 'layout() { lock=$stage/lock; }; main discard "" '
    assert run(discard + '"$3"', '0' * 64).returncode == 0
    assert (stage / 'image.img').exists(), 'Discard must match the checked firmware'
    assert run(discard + '"$3"', checksum(upload)).returncode == 0
    assert not upload.exists() and not (stage / 'image.img').exists()
    rootfiles[build_env_path] = (PROJECT / 'config/common.env').read_text()
    rootfiles[preset_path] = (PROJECT / 'files/common' / preset_path).read_text()
    # Stable 25.12.2 -> 25.12.3 is accepted when the N1 config ABI remains
    # compatible; downgrades and unvalidated major/minor branches are blocked.
    for future, allowed in [('25.12.3', True), ('25.12.1', False),
                            ('25.13.0', False), ('26.01.0', False)]:
        rootfiles['etc/openwrt_release'] = f"DISTRIB_RELEASE='{future}'\n"
        write(image_root / 'etc/openwrt_release', rootfiles['etc/openwrt_release'])
        reset()
        attempt = run('inspect "$3"; close_image', checksum(upload))
        assert (attempt.returncode == 0) == allowed, (future, attempt.stderr)
    rootfiles['etc/openwrt_release'] = "DISTRIB_RELEASE='25.12.2'\n"
    write(image_root / 'etc/openwrt_release', rootfiles['etc/openwrt_release'])
    reset()
    assert run('inspect "$3"', '0' * 64).returncode != 0
    assert run('lsblk() { echo 1024; }; inspect').returncode != 0
    raw = upload.read_bytes()
    corrupt = bytearray(raw)
    corrupt[-8] ^= 1
    upload.write_bytes(corrupt)
    assert run('inspect').returncode != 0
    with gzip.open(upload, 'wb') as stream:
        stream.write(b'\0' * 4194304)
    oversized = upload.read_bytes()
    upload.write_bytes(oversized[:-4] + (1048576).to_bytes(4, 'little'))
    assert run('inspect').returncode != 0
    upload.write_bytes(raw[:-8] + b'\0' * 8)
    assert run('inspect').returncode != 0
    reset()
    bad_identity = dict(identity, project='other/project')
    write(image_root / 'etc/n1-build/identity.json', json.dumps(bad_identity))
    assert run('inspect').returncode != 0
    write(image_root / 'etc/n1-build/identity.json', json.dumps(identity))
    archive(factory / 'rootfs.tar.gz', {'../outside': 'must reject'})
    update_sums()
    assert run('inspect').returncode != 0
    reset()
    (factory / 'rootfs.tar.gz').write_bytes(b'corrupt')
    assert run('inspect').returncode != 0
    reset()
    write(image_root / 'etc/n1-build/source-commit', 'b' * 40)
    assert run('inspect').returncode != 0
    write(image_root / 'etc/n1-build/source-commit', COMMIT + '\n')
    mountinfo.write_text('10 1 7:1000 / /mnt/space\\040dir rw - vfat /dev/loop999999p1 rw\n'
                        '11 1 7:1000 / /mnt/nested/deeper rw - vfat /dev/loop999999p1 rw\n'
                        '13 1 0:40 / /mnt/btrfs rw - btrfs /dev/loop999999p2 rw\n'
                        '12 1 8:1 / /untouched rw - ext4 /dev/sda1 rw\n')
    result = run('''image_loop=/dev/loop999999
umount() {
    printf '%s\\n' "$1"
    python3 - "''' + str(mountinfo) + '''" "$1" <<'PY'
from pathlib import Path
import sys
p=Path(sys.argv[1]);target=sys.argv[2].replace(' ',chr(92)+'040')
p.write_text(''.join(line for line in p.read_text().splitlines(True) if line.split()[4]!=target))
PY
}
unmount_loop_auto
''')
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ['/mnt/nested/deeper', '/mnt/space dir', '/mnt/btrfs']
    assert '/dev/sda1' in mountinfo.read_text()
    mountinfo.write_text(idle_mounts)

    live_boot = work / 'live-boot'
    oldroot = work / 'old-root'
    runtime = work / 'runtime-helper'
    runtime_source = re.sub(r'(?<![\w/])/boot(?=[/;\s"\'])', str(live_boot), source)
    runtime_source = runtime_source.replace("local image_root='' manifest=/etc", 'local image_root=$source_root manifest=$source_root/etc')
    runtime_source = runtime_source.replace('[[ -s /etc/n1-build/factory.sha256', '[[ -s "$source_root"/etc/n1-build/factory.sha256')
    runtime_source = runtime_source.replace("IP=//p' /etc/n1-build/build.env", "IP=//p' $source_root/etc/n1-build/build.env")
    runtime_source = runtime_source.replace('/sbin/reboot', 'fixture_reboot')
    runtime_source = runtime_source.replace('/usr/libexec/n1/packages.sh', str(PROJECT / 'files/common/usr/libexec/n1/packages.sh'))
    runtime_source = runtime_source.replace('n1_prepare_packages / ', 'n1_prepare_packages "$oldroot" ')
    start, end = runtime_source.index('preserve() {'), runtime_source.index('\ninstall()')
    selection = re.sub(r'(?<![\w$])/\$(path|file)', r'$oldroot/$\1', runtime_source[start:end])
    selection = selection.replace('file=${file#/}', 'file=${file#"$oldroot/"}')
    selection = selection.replace('/lib/apk/packages/', '"$oldroot"/lib/apk/packages/')
    selection = selection.replace('/etc/sysupgrade.conf /lib/upgrade/keep.d/*',
                                  '"$oldroot"/etc/sysupgrade.conf "$oldroot"/lib/upgrade/keep.d/*')
    selection = selection.replace('paths+=("${path#/}")', 'paths+=("${path#"$oldroot/"}")')
    selection = selection.replace('n1_save_services / ', 'n1_save_services "$oldroot" ')
    selection = selection.replace('n1_is_base_key / ', 'n1_is_base_key "$oldroot" ')
    selection = selection.replace('/etc/shadow', '"$oldroot"/etc/shadow').replace('-C / --', '-C "$oldroot" --')
    selection = selection.replace('-C / -T', '-C "$oldroot" -T')
    runtime.write_text(runtime_source[:start] + selection + runtime_source[end:])
    homeproxy_files = [
        'etc/homeproxy/certs/client.key', 'etc/homeproxy/ruleset/local.srs',
        'etc/homeproxy/rules/custom.json', 'etc/homeproxy/userlist',
        'etc/homeproxy/userlist.txt', 'etc/homeproxy/resources/proxy_list.txt',
    ]
    for path in homeproxy_files:
        write(oldroot / path, 'original ' + path)
    for name, content in {
        'etc/config/network': 'custom network\n',
        'etc/config/homeproxy': 'custom DNS\n',
        'etc/config/fstab': 'stale boot and root mounts\n',
        'etc/modules.d/old-module': 'old-module\n',
        'etc/sysupgrade.conf': '/etc/modules.d/old-module\n/etc/n1-build/build.env\n/etc/rc.common\n'
                               './etc/rc.common\n./etc/custom-prefs\n',
        'lib/upgrade/keep.d/optional': '/etc/dnsmasq.d/\n/www/luci-static/carbon/custom/\n/etc/extra-prefs/\n/etc/not-set-*/\n',
        'etc/extra-prefs/local': 'keep directory settings\n',
        'etc/custom-prefs': 'keep user preferences\n',
        'etc/rc.common': 'old service helper\n',
        'etc/n1-build/build.env': 'KERNEL_RELEASE=6.18.67-flippy-95+\n',
        'etc/config/extra-app': 'extra settings\n',
        'etc/extra-app.conf': 'registered settings\n',
        'lib/apk/packages/extra.conffiles_static': (
            '/etc/extra-app.conf hash\n/etc/n1-build/source-commit hash\n/etc/n1-build/build-revision hash\n'
            '/www/luci-static/resources/n1/upgrade.js hash\n/usr/lib/lua/luci/i18n/n1.zh-cn.lmo hash\n'
        ),
        'etc/n1-build/source-commit': 'b' * 40 + '\n',
        'etc/n1-build/build-revision': 'r10 · bbbbbbb\n',
        'etc/apk/world': 'base\n',
        'etc/apk/keys/official.pem': 'old key',
        'etc/n1-build/apk-keys.sha256': hashlib.sha256(b'old key').hexdigest() + '  etc/apk/keys/official.pem\n',
        'etc/dropbear/authorized_keys': 'custom SSH key\n',
        'etc/apk/repositories.d/customfeeds.list': 'https://old.example/feed\n',
        'etc/hosts': 'custom host\n',
        'etc/homeproxy/resources/direct_list.txt': 'custom rule\n',
        'etc/shadow': 'root:custom-password:1:0:99999:7:::\n',
        'etc/init.d/old-init': 'must not migrate',
        'etc/init.d/cron': '#!/bin/sh\nUSE_PROCD=1\n',
        'usr/bin/old-program': 'must not migrate',
        'www/luci-static/resources/n1/upgrade.js': 'old upgrade view\n',
        'usr/lib/lua/luci/i18n/n1.zh-cn.lmo': 'old translations\n',
    }.items():
        write(oldroot / name, content)
    (oldroot / 'etc/init.d/cron').chmod(0o755)
    (oldroot / 'etc/rc.d').mkdir()
    (oldroot / 'etc/rc.d/S50cron').symlink_to('../init.d/cron')
    base_env = rootfiles[build_env_path]
    for mode in ['clean', 'reset', 'reset-corrupt', 'reset-mismatch', 'keep', 'keep-612', 'keep-package', 'keep-downgrade', 'keep-feed-conflict', 'keep-scan-error',
                 'package-failure', 'owner-failure', 'backup-failure',
                 'reset-full', 'late-full', 'copy-failure', 'backup-verify',
                 'root-failure', 'fs-failure', 'boot-failure', 'boot-verify-failure', 'boot-term', 'boot-int', 'delete-failure',
                 'restore-failure', 'pending-restore', 'pending-reboot', 'reboot-failure', 'duplicate-root']:
        shutil.rmtree(live_boot, ignore_errors=True)
        live_boot.mkdir()
        write(live_boot / 'old-boot', 'original')
        write(live_boot / 'zImage', 'running kernel')
        write(live_boot / 'uInitrd', 'running ramdisk')
        old_uuid = 'other-root-uuid' if mode == 'pending-reboot' else 'running-root-uuid'
        write(live_boot / 'uEnv.txt', f'APPEND=root=UUID={old_uuid} rootfstype=btrfs\n')
        for name in ['new-root', 'new-boot', 'boot-backup']:
            shutil.rmtree(stage / name, ignore_errors=True)
        if mode in ['backup-failure', 'backup-verify', 'reset-full', 'late-full', 'copy-failure']:
            write(stage / 'boot-backup/boot.tar', 'last backup')
            (stage / 'factory-3/SHA256SUMS').unlink(missing_ok=True)
            write(stage / 'factory-3/SHA256SUMS', 'last manifest')
        if mode == 'pending-restore':
            write(stage / 'boot-backup/pending', '')
            write(stage / 'boot-backup/boot.tar', 'existing recovery archive')
        # Model a same-line rebuild and a 6.18 -> 6.12 switch with distinct payloads.
        kernel = '6.12.121-flippy-95+o' if mode == 'keep-612' else '6.18.68-flippy-95+'
        bootfiles['./zImage'] = kernel
        extra = ' root=UUID=conflict' if mode == 'duplicate-root' else ''
        bootfiles['./uEnv.txt'] = 'APPEND=root=UUID=old-root rootflags=compress=zstd:1 resume=UUID=other' + extra + '\n'
        rootfiles[build_env_path] = base_env + f'\nKERNEL_RELEASE={kernel}\n'
        write(image_root / build_env_path, rootfiles[build_env_path])
        reset()
        target_feed = image_root / 'etc/apk/repositories.d/customfeeds.list'
        if mode == 'keep-feed-conflict':
            write(target_feed, 'https://new.example/feed\n')
        else:
            target_feed.unlink(missing_ok=True)
        script = mocks.replace('source "$1"', 'source "$5"') + r'''
inactive=3; disk=fixture; root=old-root; lock=$stage/lock
mkdir -p "$lock"
oldroot=$6; mode=$7
apk() {
    case "$1 $2" in
        'version -c') return 0 ;;
        'version -t') if [[ $mode == keep-downgrade ]]; then echo '>'; else echo '='; fi ;;
        '--root '*) printf 'Name: base-files\nVersion: 1\nName: sing-box\nVersion: 1\nName: luci-app-homeproxy\nVersion: 1\n' ;;
        *) return 1 ;;
    esac
}
if [[ "$mode" == reset-full || "$mode" == late-full ]]; then
    df() {
        local available=4194304
        if [[ "$mode" == reset-full || -f "$stage/next/factory/SHA256SUMS" ]]; then available=262144; fi
        printf 'header\nfixture 4194304 1024 %s 1%% /fixture\n' "$available"
    }
fi
uuidgen() { echo new-root-uuid; }
find() {
    if [[ "$mode" == keep-scan-error && "$1" == "$oldroot/etc/config" ]]; then
        printf '%s\0' "$oldroot/etc/config/network"
        return 23
    fi
    command find "$@"
}
mkfs.btrfs() { echo formatted >>"$stage/calls"; }
stat() {
    if [[ "$2" == '%u:%g' ]]; then
        if [[ "$mode" == owner-failure ]]; then echo 4242:0; else echo 0:0; fi
    else command stat "$@"; fi
}
setfattr() { echo attributes >>"$stage/calls"; }
sync() { :; }
btrfs() {
    if [[ "$1 $2" == 'subvolume create' ]]; then mkdir -p "$3";
    elif [[ "$1 $2" == 'subvolume snapshot' ]]; then cp -a "$4" "$5";
    elif [[ "$1" == property ]]; then echo ro=true;
    elif [[ "$1 $2" == 'device stats' ]]; then [[ "$mode" != fs-failure ]];
    else return 90; fi
}
fixture_reboot() {
    [[ "$mode" != reboot-failure ]] || return 20
    echo reboot >>"$stage/calls"
}
chroot() {
    [[ "$IPKG_INSTROOT" == / && "$4" == /etc/init.d/cron && "$5" == enable ]] || return 90
    : >"$1/var/lock/procd_cron.lock" || return 1
    echo 'cron enable' >>"$stage/calls"
}
tar() {
    if [[ "$mode" == backup-verify && "$1" == -df && "$2" == */next/boot-backup/boot.tar ]]; then return 16; fi
    if [[ "$mode" == backup-failure && "$1" == -cpf && "$2" == */boot-backup/boot.tar ]]; then return 16; fi
    if [[ "$mode" == root-failure && "$1" == -xzpf && "$2" == "$payload/rootfs.tar.gz" ]]; then return 17; fi
    if [[ "$mode" == restore-failure && "$1" == -xpf && "$2" == */boot-backup/boot.tar ]]; then
        echo 'tar: input/output error' >&2
        return 19
    fi
    command tar "$@"
}
cp() {
    if [[ "$mode" == copy-failure && "$2" == */next/factory/rootfs.tar.gz ]]; then return 22; fi
    if [[ "$1" == -R ]]; then
        if [[ "$mode" == boot-failure || "$mode" == restore-failure ]]; then return 18; fi
        if [[ "$mode" == boot-term || "$mode" == boot-int ]]; then
            command cp "$@" || return 1
            local sig=${mode#boot-}
            kill -"${sig^^}" "$BASHPID"
            return 0
        fi
        if [[ "$mode" == boot-verify-failure ]]; then
            command cp "$@"
            echo corrupt >"${@: -1}/zImage"
            return
        fi
    fi
    command cp "$@"
}
rm() {
    if [[ "$mode" == delete-failure && "${@: -1}" == */live-boot/old-boot ]]; then return 19; fi
    command rm "$@"
}
if [[ "$mode" == package-failure ]]; then
    prepare_software() { die 'package unavailable'; }
elif [[ "$mode" == keep-package ]]; then
    prepare_software() {
        prepared_root=$stage/prepared-root
        mkdir -p "$prepared_root"/{root,etc,bin,sbin,lib,opt,usr,www}
        cp -a "$image_root/etc/." "$prepared_root/etc/"
        cp -a "$image_root/www/." "$prepared_root/www/"
        cp -a "$image_root/usr/." "$prepared_root/usr/"
        mkdir -p "$prepared_root/usr/bin"
        echo restored >"$prepared_root/usr/bin/extra-app"
        echo defaults >"$prepared_root/etc/config/extra-app"
        : >"$stage/package-xattrs"
        . "''' + str(PROJECT / 'files/common/usr/libexec/n1/packages.sh') + r'''"
    }
fi
rm -f "$stage/error"
worker_error=$stage/error
trap finish EXIT
if [[ "$mode" == reset* ]]; then
    active=2
    cp "$source_root/.factory/SHA256SUMS" "$source_root/etc/n1-build/factory.sha256"
    mkdir -p "$stage/factory-2"
    rm -f "$stage/factory-2/"*
    cp "$source_root/.factory/"* "$stage/factory-2/"
    echo userdata >"$stage/../user-file"
    if [[ "$mode" == reset-corrupt ]]; then echo broken >>"$stage/factory-2/rootfs.tar.gz"; fi
    if [[ "$mode" == reset-mismatch ]]; then echo stale >"$source_root/etc/n1-build/factory.sha256"; fi
    trap - EXIT
    rmdir "$lock"
    layout() { :; }
    main reset yes
    wait "$!"
    cat "$stage/upgrade.log" >&2
    [[ $(cat "$stage/state") == done ]]
    exit
fi
inspect "$3"
close_image
expand_image() { return 91; }
if [[ "$mode" == keep* || "$mode" == owner-failure ]]; then install keep "$3"; else install clean "$3"; fi
'''
        (stage / 'calls').unlink(missing_ok=True)
        result = subprocess.run(['bash', '-c', script, 'test', str(helper), str(stage),
                                 checksum(upload), str(image_root), str(runtime), str(oldroot), mode],
                                capture_output=True, text=True, env=env)
        if mode.startswith('reset'):
            assert result.stdout.strip() == default_ip, result.stderr
            assert (work / 'user-file').read_text() == 'userdata\n'
        assert not (stage / 'next').exists()
        if mode in ['backup-failure', 'backup-verify', 'reset-full', 'late-full', 'copy-failure']:
            assert (stage / 'boot-backup/boot.tar').read_text() == 'last backup'
            assert (stage / 'factory-3/SHA256SUMS').read_text() == 'last manifest'
            if mode in ['late-full', 'reset-full']:
                assert '共享分区空间不足' in (stage / 'error').read_text(), result.stderr
        if mode in ['reset-full', 'late-full', 'copy-failure', 'backup-verify',
                    'reset-corrupt', 'reset-mismatch', 'keep-downgrade', 'package-failure', 'owner-failure', 'keep-feed-conflict', 'keep-scan-error', 'backup-failure',
                    'pending-restore', 'pending-reboot']:
            assert result.returncode != 0
            assert not (stage / 'calls').exists(), 'Preflight failure must precede formatting'
            assert (live_boot / 'old-boot').read_text() == 'original'
            if mode == 'keep-downgrade':
                assert '降级' in result.stderr, result.stderr
            if mode == 'keep-scan-error':
                assert '配置文件清单读取失败' in result.stderr
                assert not (stage / 'settings.scan').exists()
            if mode == 'pending-restore':
                assert (stage / 'boot-backup/boot.tar').read_text() == 'existing recovery archive'
                assert '尚未完成核验' in result.stderr
            if mode == 'pending-reboot':
                assert '指向其他系统分区' in result.stderr
            shutil.rmtree(stage / 'lock', ignore_errors=True)
            continue
        assert (stage / 'calls').exists(), result.stderr
        calls = (stage / 'calls').read_text()
        installed = stage / 'new-root'
        if mode in ['clean', 'reset', 'keep', 'keep-612', 'keep-package']:
            assert result.returncode == 0, result.stderr
            assert (installed / 'etc/n1-build/source-commit').read_text() == COMMIT + '\n'
            assert (installed / 'etc/n1-build/build-revision').read_text() == 'r11 · aaaaaaa\n'
            assert (installed / 'etc/n1-build/factory.sha256').read_bytes() == (stage / 'factory-3/SHA256SUMS').read_bytes()
            if mode == 'reset':
                assert (stage / 'factory-2/rootfs.tar.gz').samefile(stage / 'factory-3/rootfs.tar.gz')
            assert 'reboot' in calls
            phases = ('validating', 'preparing', 'writing', 'verifying', 'boot', 'finishing', 'rebooting')
            assert tuple(line.split('] ', 1)[1] for line in result.stderr.splitlines()
                         if re.match(r'^\[\d{4}-', line))[-7:] == phases
            assert (live_boot / 'boot.ini').read_text() == 'fixture'
            assert (live_boot / 'zImage').read_text() == kernel
            assert (installed / build_env_path).read_text() == rootfiles[build_env_path]
            assert '-t btrfs -o compress=zstd:1 ' in calls
            assert 'UUID=new-root-uuid / btrfs compress=zstd:1 0 1' in (installed / 'etc/fstab').read_text()
            assert "option options 'compress=zstd:1'" in (installed / 'etc/config/fstab').read_text()
            assert 'new-root-uuid' in (installed / 'etc/config/fstab').read_text()
            assert not (installed / 'etc/modules.d/old-module').exists()
            assert not (stage / 'boot-backup/pending').exists()
            with tarfile.open(stage / 'boot-backup/boot.tar') as boot_archive:
                assert boot_archive.extractfile('./zImage').read() == b'running kernel'
            assert (live_boot / 'uEnv.txt').read_text() == 'APPEND=root=UUID=new-root-uuid rootflags=compress=zstd:1 resume=UUID=other\n'
            if mode.startswith('keep'):
                assert 'cron enable' in calls
                assert (installed / 'etc/rc.common').read_text() == 'new service helper\n'
                assert (installed / 'etc/extra-prefs/local').read_text() == 'keep directory settings\n'
                assert not (installed / 'etc/dnsmasq.d').exists()
                assert (installed / 'etc/custom-prefs').read_text() == 'keep user preferences\n'
                assert (installed / 'tmp/lock/procd_cron.lock').is_file()
                assert (installed / 'etc/config/network').read_text() == 'custom network\n'
                assert (installed / 'etc/config/homeproxy').read_text() == 'custom DNS\n'
                assert not (installed / preset_path).exists(), 'Preserved LAN settings must not be reset at first boot'
                assert (installed / 'etc/config/extra-app').read_text() == 'extra settings\n'
                assert (installed / 'etc/extra-app.conf').read_text() == 'registered settings\n'
                for path in homeproxy_files:
                    assert (installed / path).read_text() == 'original ' + path
                assert (installed / 'etc/homeproxy/resources/direct_list.txt').read_text() == 'custom rule\n'
                assert (installed / 'etc/hosts').read_text() == 'custom host\n'
                assert (installed / 'etc/apk/keys/official.pem').read_text() == 'new key'
                assert 'root:custom-password:' in (installed / 'etc/shadow').read_text()
                assert 'sing-box:!:' in (installed / 'etc/shadow').read_text()
                assert 'root::' in (installed / '.snapshots/etc-000/shadow').read_text()
                assert not (installed / 'etc/init.d/old-init').exists()
                assert not (installed / 'usr/bin/old-program').exists()
                assert (installed / 'www/luci-static/resources/n1/upgrade.js').read_text() == 'new upgrade view\n'
                assert (installed / 'usr/lib/lua/luci/i18n/n1.zh-cn.lmo').read_text() == 'new translations\n'
                if mode == 'keep-package':
                    assert (installed / 'usr/bin/extra-app').read_text() == 'restored\n'
                    assert 'attributes' in calls
            else:
                for path in homeproxy_files:
                    assert not (installed / path).exists()
                assert 'cron enable' not in calls
                assert 'root::' in (installed / 'etc/shadow').read_text()
                assert (installed / preset_path).is_file(), 'Clean upgrades run the new first-boot preset'
        else:
            assert result.returncode != 0, mode
            assert 'reboot' not in calls
            retry = run('layout() { lock=$stage/lock; }; main status')
            message = (stage / 'error').read_text().strip()
            assert retry.stdout.splitlines() == ['failed', 'N1_ERROR: ' + message], retry.stdout
            assert 'tar:' not in retry.stdout
            if mode == 'restore-failure':
                assert '恢复未通过核验' in message and 'tar: input/output error' in result.stderr
                assert (stage / 'boot-backup/pending').is_file()
                with tarfile.open(stage / 'boot-backup/boot.tar') as boot_archive:
                    assert boot_archive.extractfile('./old-boot').read() == b'original'
            elif mode == 'reboot-failure':
                assert '自动重启失败，请手动重启' in message
                assert 'root=UUID=new-root-uuid' in (live_boot / 'uEnv.txt').read_text()
            else:
                assert (live_boot / 'old-boot').read_text() == 'original'
                if mode == 'duplicate-root':
                    assert '启动配置指向其他系统分区' in message
                    assert not (stage/'boot-backup/pending').exists()
                if mode in ['boot-failure', 'boot-verify-failure', 'boot-term', 'boot-int']:
                    assert (live_boot / 'zImage').read_text() == 'running kernel'
                    assert 'root=UUID=running-root-uuid' in (live_boot / 'uEnv.txt').read_text()
                    assert '原启动文件已恢复并通过核验' in message
                    assert not (stage / 'boot-backup/pending').exists()
                elif mode == 'delete-failure':
                    assert (stage / 'boot-backup/pending').is_file()
        shutil.rmtree(stage / 'lock', ignore_errors=True)

    # Exercise the actual async entry points. No device setup or host mounts.
    job = r'''
layout() { root=old-root; lock=$stage/lock; }
check_image() { echo checked >"$stage/state"; }
install() { echo done >"$stage/state"; }
'''
    def job_run(script):
        return run(job + script, 'b' * 64)

    for action in ('check', 'start'):
        write(stage / 'image-cache', 'b' * 64 + '\n')
        write(stage / 'state', 'checked\n')
        write(stage / 'check-mode', 'keep\n')
        result = job_run(r'''
layout() {
    lock=$stage/lock
    root=old-root
    if [[ -n "${worker_error:-}" ]]; then die 'worker layout failure'; fi
}
main ''' + action + ' keep "$3"; wait "$!"')
        assert result.returncode != 0, action
        assert (stage / 'state').read_text().strip() == 'failed', (stage/'upgrade.log').read_text()
        assert 'worker layout failure' in (stage / 'error').read_text()
        assert not (stage/'lock').exists()
        assert job_run('main check keep; wait "$!"').returncode == 0
    log = stage/'upgrade.log'
    log.unlink()
    log.mkdir()
    assert job_run('main check keep').returncode != 0
    assert (stage/'state').read_text().strip() == 'failed'
    log.rmdir()
    for signal in ['TERM','KILL']:
        result=job_run('check_image() { kill -' + signal + ' "$BASHPID"; }; main check keep; wait "$!"')
        assert result.returncode, signal
        assert job_run('main status').stdout.splitlines()[0] == 'failed', signal
        assert (stage/'state').read_text().strip() == 'failed'
        assert job_run('main check keep; wait "$!"').returncode == 0
    # SIGKILL cannot run rollback. Keep the marker and warn instead of
    # reporting a generic failure or authorizing another boot switch.
    write(stage / "image-cache", "b" * 64 + "\n")
    write(stage / "check-mode", "keep\n")
    result = job_run('install() { touch "$stage/boot-backup/pending"; kill -KILL "$BASHPID"; }; '
                     'main start keep "$3"; wait "$!"')
    assert result.returncode
    status = job_run('main status').stdout
    assert status.startswith('failed\nN1_ERROR: ') and '请保持设备运行' in status, status
    assert '尚未完成核验' in job_run('main prepare').stderr
    (stage/'boot-backup/pending').unlink()
    # Parent has exited. The child must still exclude a second caller.
    ready, resume = stage/'ready', stage/'resume'
    result=job_run(r'''
check_image() {
    touch "$stage/ready"
    for i in {1..300}; do
        if [[ -e "$stage/resume" ]]; then echo checked >"$stage/state"; return; fi
        command sleep 0.05
    done
    exit 1
}
main check keep
''')
    assert result.returncode == 0, result.stderr
    try:
        for i in range(200):
            if ready.exists(): break
            time.sleep(0.02)
        assert ready.exists(), log.read_text()
        assert job_run('main status').stdout.startswith('checking\n')
        assert job_run('main reset yes').returncode != 0
        assert job_run('main check keep').returncode != 0
        assert job_run('main discard keep "$3"').returncode != 0
        assert (stage/'state').read_text().strip() == 'checking'
    finally:
        resume.touch()
    for i in range(200):
        if job_run('main status').stdout.startswith('checked\n'): break
        time.sleep(0.02)
    else: raise AssertionError(log.read_text())

    # Unknown safety stops and untracked mounts/loop references are never
    # cleared by retries, even after the original task has disappeared.
    lock=stage/'lock'
    lock.mkdir()
    assert job_run('main check keep').returncode and lock.is_dir()
    lock.rmdir()
    for problem in ('nested', 'attached', 'query-failed'):
        backing=stage/'image.img'
        backing.write_bytes(b'keep')
        scratch=stage/'prepared-root/marker'
        write(scratch,'preserved')
        pre=''
        if problem=='nested':
            mountinfo.write_text(idle_mounts+f'10 1 0:3 / {scratch.parent}/mnt rw - btrfs /dev/test rw\n')
        elif problem=='attached':
            pre='losetup() { echo attached; }; '
        else:
            pre='losetup() { return 1; }; '
        assert job_run(pre+'main check keep').returncode != 0
        assert lock.is_dir() and backing.read_bytes()==b'keep' and scratch.exists()
        assert job_run('main status').returncode == 0 and lock.exists()
        mountinfo.write_text(idle_mounts)
        lock.rmdir()
    print('Upgrade workers: startup, layout, TERM/KILL, active lock, mounted scratch and loop safety passed.')

    # Failed workers must clean temporary files, while preserving BOOT recovery.
    write(stage / 'image.img', 'temporary disk image')
    write(stage / 'prepared-root/scratch', 'temporary packages')
    write(stage / 'new-boot/scratch', 'temporary boot files')
    write(stage / 'boot-backup/boot.tar', 'recovery backup')
    cleanup = subprocess.run(['bash', '-c', '''
source "$1"
stage=$2
lock=$stage/lock
losetup() { [[ "$1" == -j ]]; }
trap finish EXIT
exit 19
''', 'test', str(helper), str(stage)], capture_output=True, text=True)
    assert cleanup.returncode == 19, cleanup.stderr
    for name in ['image.img', 'prepared-root', 'new-boot', 'lock']:
        assert not (stage / name).exists(), f'Stale upgrade scratch: {name}'
    assert (stage / 'boot-backup/boot.tar').exists()
    assert (stage / 'state').read_text().strip() == 'failed'

    # Detach failure must keep the backing image and lock to block unsafe retry.
    write(stage / 'image.img', 'still attached')
    unsafe = subprocess.run(['bash', '-c', '''
source "$1"
stage=$2
lock=$stage/lock
image_loop=/dev/loop999999
unmount_loop_auto() { return 1; }
trap finish EXIT
exit 0
''', 'test', str(helper), str(stage)], capture_output=True, text=True)
    assert unsafe.returncode != 0
    assert (stage / 'image.img').exists()
    assert (stage / 'lock').is_dir()
    (stage / 'image.img').unlink()
    (stage / 'lock').rmdir()

    fixture = work / 'layout'
    for name, content in {
        'proc/device-tree/model': 'Phicomm N1\0',
        'etc/n1-build/source-commit': COMMIT,
        'etc/n1-build/upgrade-abi': '1\n',
        'sys/class/block/mmcblk2/size': '16384000',
    }.items():
        write(fixture / name, content)
    (fixture / 'sys/block/mmcblk2boot0').mkdir(parents=True)
    (fixture / 'mnt/mmcblk2p4').mkdir(parents=True)
    for part, begin, count in [(1, 131072, 1048576), (2, 1638400, 2621440),
                               (3, 4259840, 2621440), (4, 6881280, 8000000)]:
        directory = fixture / f'sys/class/block/mmcblk2p{part}'
        write(directory / 'start', str(begin))
        write(directory / 'size', str(count))
    layout_source = source
    for prefix in ['/proc/', '/sys/', '/etc/n1-build/', '/var/lock']:
        layout_source = layout_source.replace(prefix, str(fixture) + prefix)
    layout_source = layout_source.replace('shared=/mnt/', f'shared={fixture}/mnt/')
    # No real block devices are created in this test.
    layout_source = layout_source.replace('[[ -b "$target" &&', '[[ 1 == 1 &&')
    layout_helper = work / 'layout-helper'
    layout_helper.write_text(layout_source)

    def layout(root='/dev/mmcblk2p2', boot='/dev/mmcblk2p1', action='prepare', fstype='btrfs'):
        write(fixture / 'proc/mounts',
              f'{root} / btrfs rw 0 0\n{boot} /boot vfat rw 0 0\n'
              f'/dev/mmcblk2p4 {fixture}/mnt/mmcblk2p4 btrfs rw 0 0\n')
        return subprocess.run(['bash', '-c', '''source "$1"
id() { echo 0; }
fstype=$3
lsblk() {
    case "$*" in
        *LABEL*) echo EMMC_BOOT ;;
        */dev/mmcblk2p3) printf '%s\n' "$fstype" ;;
        *) echo btrfs ;;
    esac
}
layout "$2"
echo "$target"
''', 'test', str(layout_helper), action, fstype], capture_output=True, text=True)

    for active, inactive in [(2, 3), (3, 2)]:
        result = layout(f'/dev/mmcblk2p{active}')
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == f'/dev/mmcblk2p{inactive}'
    assert layout(action='status', fstype='').returncode == 0
    assert layout(fstype='').returncode != 0
    assert layout('/dev/sda2').returncode != 0
    assert layout(boot='/dev/mmcblk1p1').returncode != 0
    write(fixture / 'sys/class/block/mmcblk2p3/start', '2000000')
    assert layout().returncode != 0
    write(fixture / 'sys/class/block/mmcblk2p3/start', '4259840')
    write(fixture / 'etc/n1-build/upgrade-abi', '2')
    assert layout().returncode != 0

print('Image validation, layout guards, configuration migration and upgrade failure tests passed.')
