#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
# SPDX-FileCopyrightText: 2026 SpadesV
"""Execute the complete finalizer on temporary files, without disk operations."""
import json
import os
import runpy
import select
import shutil
import signal
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

project = Path(__file__).resolve().parents[1]
packit = Path(sys.argv[1]).resolve()


def check_confirmation(shell, source, end, env, cancelled):
    # Only execute the confirmation guard. Replace all privileged steps with a marker.
    start = source.index('printf ', source.index('set -eu'))
    guard = source[start:source.index(end, start)]
    assert '[yes/no]' in guard and 'read -r answer' in guard
    command = [shell, '-c', cli['HELPER'] + 'set -eu\n' + guard + 'echo ACCEPTED\n']
    for answer in ('', '\n', 'no\n', 'y\n', 'YES\n', 'yes', 'no\nyes\n', 'yes\n'):
        result = subprocess.run(command, input=answer, env=env, text=True,
                                capture_output=True, timeout=5)
        accepted = answer == 'yes\n'
        assert result.returncode == (0 if accepted else 1), (answer, result)
        assert result.stdout.endswith(('ACCEPTED' if accepted else cancelled) + '\n'), result
        assert ('ACCEPTED' in result.stdout) == accepted and not result.stderr, result

    # Hang up while waiting for a reply. Synchronize on the actual prompt.
    with subprocess.Popen(command, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as proc:
        try:
            assert select.select([proc.stdout], [], [], 5)[0], 'No confirmation prompt'
            prompt = os.read(proc.stdout.fileno(), 4096)
            assert b'[yes/no]' in prompt and b'ACCEPTED' not in prompt, prompt
            proc.send_signal(signal.SIGHUP)
            assert proc.wait(timeout=5) == -signal.SIGHUP
            assert b'ACCEPTED' not in proc.stdout.read()
        finally:
            if proc.poll() is None:
                proc.kill()


def check_progress(installer, env):
    # Replay only individual display lines, never the commands between them.
    stages = ('校验固件并检查安装空间…', '固件校验通过，安装空间充足。',
              '备份原有引导程序…', '引导程序备份完成。', '重建 eMMC 分区（原有分区：$p）…',
              '分区表写入完成。', '创建文件系统…', '格式化启动分区及两个系统分区。',
              '  BOOT     · FAT32', '  ROOTFS1  · Btrfs', '  ROOTFS2  · Btrfs',
              '安装启动文件…', '正在写入启动文件…', '正在配置启动参数…', '启动文件安装完成。',
              '安装系统文件…', '正在初始化根文件系统…', '正在写入系统文件…', '系统文件写入完成。',
              '正在配置挂载点…', '正在创建初始只读快照…', '系统分区安装完成。',
              '创建共享分区并保存出厂文件…', '正在保存并校验出厂文件…',
              '安装完成。请执行 poweroff 关机，等待系统停止后断电，移除 U 盘，再重新上电。')
    lines = installer.splitlines()
    positions = []
    for stage in stages:
        hits = [i for i, line in enumerate(lines) if stage in line]
        assert len(hits) == 1, (stage, hits)
        positions.append(hits[0])
    assert positions == sorted(positions), positions
    assert installer.index('umount /mnt/${EMMC_NAME}p4 ||') < installer.index(stages[-1])
    display = [lines[i].strip() for i in positions]
    # Only simple echo commands are allowed in the replay.
    catalog = json.loads((project / 'config/cli-i18n.json').read_text())
    assert catalog['格式化启动分区及两个系统分区。'] == 'Formatting the boot partition and both system partitions.'
    for stage, line in zip(stages, display):
        source = f'#!/bin/bash\necho "{stage}"'
        assert line == cli['localize'](source, catalog).splitlines()[-1], line
    output = subprocess.check_output(['bash', '-c', cli['HELPER'] + '\n'.join(display)],
                                     env=dict(env, p='4'), text=True, timeout=5)
    expected = [catalog.get(stage, stage) if env['N1_LANG'] == 'en_US' else stage
                for stage in stages]
    assert output == ''.join(line.replace('$p', '4') + '\n' for line in expected), output


cli = runpy.run_path(str(project / 'scripts/cli_i18n.py'))
with tempfile.TemporaryDirectory() as directory:
    fixture = Path(directory)
    for name in ('mk_s905d_n1.sh', 'public_funcs', 'files/first_run.sh'):
        destination = fixture / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(packit / name, destination)
    subprocess.run(['python3', str(project / 'scripts/prepare-flippy.py'), str(fixture)], check=True)
    first_run = fixture / 'files/first_run.sh'
    subprocess.run(['bash', '-n', str(first_run)], check=True)
    expansion = first_run.read_text()
    start = expansion.index('# N1 USB expansion guard')
    end = expansion.index('echo "Root disk name:')
    assert start < end < expansion.index('parted ---pretend-input-tty')
    guard = expansion[start:end].replace('/sys/class/block', str(fixture / 'block'))
    rc_file = fixture / 'rc.local'
    guard = guard.replace('/etc/rc.local', str(rc_file))
    hook = '/etc/first_run.sh >/root/first_run.log 2>&1\n'
    for disk, root_name, parts, allowed in [
        ('sda', 'sda2', (1, 2), True), ('sdb', 'sdb2', (1, 2, 3), False),
        ('sdc', 'sdc2', (1, 2, 3, 4), False), ('sdd', 'sdd2', (2, 4), False),
        ('mmcblk2', 'mmcblk2p2', (1, 2), False), ('sde', 'sde3', (1, 2), False),
    ]:
        rc_file.write_text(hook + '# preserve user edits\n')
        for part in parts:
            (fixture / 'block' / disk / (disk + str(part))).mkdir(parents=True)
        result = subprocess.run(['bash', '-c', 'n1_expand_fail() { exit 42; }\n' + guard + 'exit 0'],
                                env={**os.environ, 'DISK_NAME': disk, 'ROOT_PTNAME': root_name})
        assert result.returncode == (0 if allowed else 42), (disk, parts)
        assert rc_file.read_text() == ('' if 3 in parts or 4 in parts else hook) + '# preserve user edits\n'
    helpers = (fixture / 'public_funcs').read_text()
    # Generate USB mount files with the actual adapted Flippy function.
    usb = fixture / 'usb'
    (usb / 'etc/config').mkdir(parents=True)
    level, = [line for line in helpers.splitlines() if line.startswith('export ZSTD_LEVEL=')]
    assert level == 'export ZSTD_LEVEL=1'
    start = helpers.index('function create_fstab_config() {')
    function = helpers[start:helpers.index('\n}', start) + 2]
    subprocess.run(['bash', '-ec', level + '\n' + function + '\ncreate_fstab_config'],
                   env={'TGT_ROOT': str(usb), 'ROOTFS_UUID': 'usb', 'PLATFORM': 'amlogic',
                        'BOOT_LABEL': 'BOOT'}, check=True, capture_output=True)
    assert 'UUID=usb / btrfs compress=zstd:1 0 1' in (usb / 'etc/fstab').read_text()
    assert "option options 'compress=zstd:1'" in (usb / 'etc/config/fstab').read_text()
    mk = (fixture / 'mk_s905d_n1.sh').read_text()
    assert 'rootflags=compress=zstd:${ZSTD_LEVEL} ' in mk
    assert 'mount_fs "${TGT_DEV}p2" "${TGT_ROOT}" "btrfs" "compress=zstd:${ZSTD_LEVEL}"' in mk
    for variable in ('FMW_HOME', 'BOARD_FIRMWARE_HOME'):
        assert 'cp -a --no-preserve=ownership ${' + variable + '}/* lib/firmware/' in helpers
for mode in (0, 1):
    with tempfile.TemporaryDirectory() as directory:
        base = Path(directory)
        fixture = base / 'project'
        root = base / 'root'
        boot = base / 'boot'
        work = base / 'custom-work' if mode else fixture / '.work/immortalwrt'
        original = work / 'rootfs-audit'
        for name in ['scripts', 'files', 'config']:
            shutil.copytree(project / name, fixture / name)
        (fixture / 'dist').mkdir()
        def write(path, data):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        for name in ('usr/sbin/n1-install', 'usr/libexec/n1/backup', 'usr/libexec/n1/upgrade',
                     'usr/libexec/n1/upgrade-device.sh','usr/libexec/n1/packages.sh'):
            write(root / name, (project / 'files/common' / name).read_bytes())
        write(root / 'etc/config/homeproxy', b'fixture\n')
        write(root / 'etc/n1-build/fixture', b'')
        write(root / 'etc/fstab', b'fixture-uuid\n')
        write(root / 'etc/shadow', b'root::0:0:99999:7:::\n')
        write(root / 'etc/first_run.sh', b'#!/bin/sh\nexit 0\n')
        write(root / 'etc/init.d/n1-hardware', b'#!/bin/sh\nexit 0\n')
        stock_rc = '''#!/bin/sh
initscript=$1
action=${2:-help}
shift 2
case "$action" in enable|disable) : > /var/lock/procd_cron.lock || exit 1 ;; esac
if [ "$action" = disable ]; then rm -f "$TEST_RC"/K??"${initscript##*/}"; fi
'''
        write(root / 'etc/rc.common', stock_rc.encode())
        for name in ['etc/rc.local', 'etc/rc.local.orig']:
            write(root / name, b'#!/bin/sh\nexit 0\n')
        names = ['etc/banner', 'etc/profile', 'etc/passwd', 'usr/libexec/login.sh',
                 'sbin/cpuinfo', 'usr/share/rpcd/ucode/luci',
                 'www/luci-static/resources/view/status/include/10_system.js']
        for name in names:
            write(root / name, b'unchanged presentation fixture\n')
            write(original / name, b'unchanged presentation fixture\n')
        write(boot / 'dtb/amlogic/meson-gxl-s905d-phicomm-n1.dtb', b'fixture')
        write(boot / 'dtb/amlogic/meson-gxl-s905d-phicomm-n1-thresh.dtb', b'unused')
        write(boot / 'dtb/amlogic/other-board.dtbo', b'unused overlay')
        write(boot / 'dtb/rockchip/other-board.dtb', b'unused platform')
        write(boot / 'dtb/README', b'unused')
        outside = base / 'outside'
        write(outside / 'sentinel', b'keep outside tree')
        (boot / 'dtb/linked').symlink_to(outside, target_is_directory=True)
        write(boot / 'uEnv.txt', b'LINUX=/zImage\nINITRD=/uInitrd\n'
              b'FDT=/dtb/amlogic/meson-gxl-s905d-phicomm-n1.dtb\n'
              b'#FDT=/dtb/amlogic/meson-gxl-s905d-phicomm-n1-thresh.dtb\n'
              b'APPEND=root=UUID=fixture-uuid rootfstype=btrfs\n')
        write(boot / 'zImage', b'\0'*8 + (bytes.fromhex('00000801') if mode == 0 else b'\0'*4))
        overload = (packit / 'files/meson_btld/without_fip/u-boot-n1.bin').read_bytes()
        write(boot / 'u-boot-n1.bin', overload)
        if mode:
            write(boot / 'u-boot.ext', overload)
        write(root / 'lib/u-boot/u-boot-2015-phicomm-n1.bin',
              (packit / 'files/s905d/u-boot-2015-phicomm-n1.bin').read_bytes())
        # Ownership needs root on CI; mock only chown in this unprivileged file test.
        with patch.dict(os.environ, {'N1_PROJECT': str(fixture), 'N1_WORK_DIR': str(work) if mode else ''}), \
             patch.object(sys, 'argv', ['finalize', str(root), str(boot), str(packit), 'fixture-uuid']), \
             patch('os.chown'):
            runpy.run_path(str(fixture / 'scripts/finalize-flippy.py'), run_name='__main__')
        # Exercise finalized scripts without accessing a device or starting a reset.
        for lang, usage, cancel in [('zh-cn', '用法：emmc', '已取消。'),
                                    ('en_US', 'Usage: emmc', 'Cancelled.')]:
            env = dict(os.environ, N1_LANG=lang)
            invalid = subprocess.run(['sh', str(root / 'usr/sbin/n1-install'), '--invalid'],
                                     env=env, text=True, capture_output=True)
            assert invalid.returncode and usage in invalid.stderr, invalid.stderr
            wrapper = (root / 'usr/libexec/n1/backup').read_text()
            result = subprocess.run(['bash', '-c', 'id() { echo 0; }\n' + wrapper],
                                    env=env, text=True, capture_output=True)
            assert result.returncode and usage.replace('emmc', 'backup') in result.stderr, result
            # Run only the generated backup function with discovery disabled.
            vendor = (root / 'usr/sbin/openwrt-backup').read_text()
            helper = vendor[:vendor.index('VERSION=')]
            help_fn = vendor[vendor.index('print_help() {'):vendor.index('\nmenu() {')]
            help_text = subprocess.check_output(['bash', '-c', helper + help_fn + '\nprint_help'],
                                                env=env, text=True)
            options = dict(line.split(None, 1) for line in help_text.splitlines()[1:])
            assert set(options) == {'-' + opt for opt in 'brgplcRmsdhq'}
            assert options['-s'] == ('查看快照帮助' if lang == 'zh-cn' else 'Show snapshot help')
            assert options['-R'] == ('恢复快照' if lang == 'zh-cn' else 'Restore a snapshot')
            assert options['-m'] == ('迁移快照' if lang == 'zh-cn' else 'Migrate a snapshot')
            functions = vendor[vendor.index('backup() {'):vendor.index('restore() {')]
            functions = functions.replace('/usr/libexec/n1/backup discover', 'false')
            result = subprocess.run(['bash', '-c', helper + functions + '\nbackup'],
                                    env=dict(env, BACKUP_DIR=str(base), BACKUP_FILE=str(base/'test.tar.gz')),
                                    text=True, capture_output=True)
            expected = '正在备份配置…' if lang == 'zh-cn' else 'Backing up configuration…'
            assert result.returncode and result.stdout.strip() == expected, result
            firstboot = (root / 'sbin/firstboot').read_text()
            check_confirmation('bash', firstboot, '# The upgrade helper', env, cancel)
            check_confirmation('sh', (root / 'usr/sbin/n1-install').read_text(),
                               'export N1_WRITE_VENDOR_BOOTLOADER=', env,
                               '已取消安装。' if lang == 'zh-cn' else 'Installation cancelled.')
            stub = base / 'reset-stub'
            stub.write_text("""#!/bin/sh
if [ "$1" = reset ]; then
    if [ "$MODE" = early ]; then echo 'N1_ERROR: early failure' >&2; exit 1; fi
    echo 192.0.2.1
else
    if [ "$MODE" = unknown ]; then echo unexpected; exit 0; fi
    echo failed
    if [ "$MODE" = late ]; then echo 'N1_ERROR: late failure'; echo 'internal detail'; fi
fi
""")
            stub.chmod(0o755)
            reset = firstboot.replace('/usr/libexec/n1/upgrade', str(stub))
            result = subprocess.run(['bash', '-c', 'id() { echo 0; }\n' + reset],
                                    input='no\n', env=dict(env, MODE='early'),
                                    text=True, capture_output=True, timeout=5)
            assert result.returncode and cancel in result.stdout and not result.stderr, result
            for failure, msg in [('early', 'early failure'), ('late', 'late failure'),
                                 ('unknown', '无法确认重置状态，请查看更新日志。' if lang == 'zh-cn'
                                  else 'Cannot determine the reset status. Check the upgrade log.'),
                                 ('empty', '重置未完成，请通过 SSH 查看日志。' if lang == 'zh-cn'
                                  else 'Factory reset could not finish. Check the log via SSH.')]:
                result = subprocess.run(['bash', '-c', 'id() { echo 0; }\n' + reset],
                                        input='yes\n', env=dict(env, MODE=failure),
                                        text=True, capture_output=True)
                assert result.returncode and result.stderr.strip() == msg, result
            installer = (root / 'usr/sbin/openwrt-install-amlogic').read_text()
            model = installer[installer.index('if [[ -n "${SPECIFY_ID}" ]]'):installer.index('if [[ "${boxtype}" -eq "99" ]]')]
            script = helper + 'display_database() { echo models; }\n' + model + 'echo "$boxtype"'
            assert subprocess.check_output(['bash','-c',script],env=dict(env,SPECIFY_ID='11'),text=True) == '11\n'
            manual = subprocess.check_output(['bash','-c',script],env=dict(env,SPECIFY_ID=''),input='11\n',text=True)
            assert manual.startswith('models\n' + ('请选择设备型号：' if lang == 'zh-cn' else 'Select the device model: '))
            check_progress(installer, env)
        for name in ['S18n1-hardware', 'K89n1-hardware']:
            link = root / 'etc/rc.d' / name
            assert link.is_symlink() and link.resolve() == root / 'etc/init.d/n1-hardware'

        # Emulate the old upgrader's chroot with /var -> /tmp and no lock dir.
        legacy_root = base / 'legacy-root'
        (legacy_root / 'tmp').mkdir(parents=True)
        (legacy_root / 'var').symlink_to('tmp')
        lockdir = legacy_root / 'var/lock'
        patched_rc = (root / 'etc/rc.common').read_text()
        for action in ('enable', 'disable'):
            args = ['sh', '-c', stock_rc.replace('/var/lock', str(lockdir)),
                    'offline-rc', '/etc/init.d/cron', action]
            env = {**os.environ, 'IPKG_INSTROOT': '/'}
            assert subprocess.run(args, env=env, capture_output=True).returncode != 0
            args[2] = patched_rc.replace('/var/lock', str(lockdir))
            subprocess.run(args, env=env, capture_output=True, check=True)
            assert (lockdir / 'procd_cron.lock').is_file()
            shutil.rmtree(lockdir)
        args[-1] = 'start'
        subprocess.run(args, env={**os.environ, 'IPKG_INSTROOT': ''}, check=True)
        assert not lockdir.exists()

        # Replay r24's actual offline command against a target with etc-000.
        # Old helpers emit 'disable' even when K90umount exists.
        snap = legacy_root / '.snapshots/etc-000'
        snap.mkdir(parents=True)
        links = legacy_root / 'etc/rc.d'
        links.mkdir(parents=True)
        guard = patched_rc.replace('/var/lock', str(lockdir)).replace(
            '/.snapshots/etc-000', str(snap)).replace('/etc/rc.d/K90umount', str(links / 'K90umount'))
        for service, offline, protocol, expected in [
            ('umount', '/', '', True), ('cron', '/', '', False),
            ('umount', '/', '2', False), ('umount', '', '', False),
        ]:
            link = links / ('K90' + service)
            link.unlink(missing_ok=True)
            link.symlink_to('../init.d/' + service)
            lockdir.mkdir(exist_ok=True)
            subprocess.run(['sh', '-c', guard, 'rc.common', '/etc/init.d/' + service, 'disable'],
                           env={**os.environ, 'IPKG_INSTROOT': offline, 'N1_SERVICE_STATE': protocol,
                                'TEST_RC': str(links)}, check=True)
            assert link.is_symlink() == expected, (service, offline, protocol)

        assert f"K510='{mode}'" in (root / 'etc/flippy-openwrt-release').read_text()
        assert sorted(str(p.relative_to(boot / 'dtb')) for p in (boot / 'dtb').rglob('*')) == [
            'amlogic', 'amlogic/meson-gxl-s905d-phicomm-n1.dtb']
        assert (boot / 'dtb/amlogic/meson-gxl-s905d-phicomm-n1.dtb').read_bytes() == b'fixture'
        assert (outside / 'sentinel').read_bytes() == b'keep outside tree'
        assert 'thresh' not in (boot / 'uEnv.txt').read_text()
        assert './etc/homeproxy/certs/' in (root / 'etc/amlogic_backup_list.conf').read_text()
        assert (root / 'etc/amlogic_backup_list.conf').read_bytes() == (project / 'files/common/etc/amlogic_backup_list.conf').read_bytes()
        assert (fixture / 'dist/native-audit.json').is_file()
        assert not (root / 'usr/sbin/openwrt-update-amlogic').exists()
        assert not (root / 'usr/sbin/openwrt-ddbr').exists()
        # Run the actual offload functions with fake ethtool, never host NICs.
        helper = (root / 'usr/sbin/balethirq.pl').read_text()
        upstream_helper = (packit / 'files/balethirq.pl').read_text()
        boundary = 'sub get_eth_offload_status'
        variable = 'my $value = exists $ENV{N1_RFS_FLOWS} ? 0 + $ENV{N1_RFS_FLOWS} : 32768;'
        assert helper.count(variable) == 1
        assert helper.split(boundary)[0].replace(variable, 'my $value = 32768;') == upstream_helper.split(boundary)[0]
        tools = base / 'tools'
        tools.mkdir()
        calls = base / 'ethtool.calls'
        ethtool = tools / 'ethtool'
        ethtool.write_text('''#!/bin/sh
if [ "$1" = -k ]; then
    printf 'scatter-gather: %s\\ntcp-segmentation-offload: %s\\nrx-udp-gro-forwarding: %s\\n' "$TEST_FEATURE_STATE" "$TEST_FEATURE_STATE" "$TEST_FEATURE_STATE"
else
    printf '%s\\n' "$*" >> "$TEST_ETHTOOL_CALLS"
fi
''')
        ethtool.chmod(0o755)
        offloads = base / 'offloads.pl'
        offloads.write_text('use strict;\n' + boundary + helper.split(boundary, 1)[1] +
                            '\noptimize_eth_parameters("eth0", "eth1");\n')
        for state in ('off', 'on'):
            calls.unlink(missing_ok=True)
            subprocess.run(['perl', str(offloads)], check=True, capture_output=True,
                env={**os.environ, 'PATH': str(tools) + ':' + os.environ['PATH'],
                     'TEST_FEATURE_STATE': state, 'TEST_ETHTOOL_CALLS': str(calls)})
            actual = calls.read_text().splitlines() if calls.exists() else []
            expected = [] if state == 'on' else [
                '-K eth0 scatter-gather on', '-K eth0 rx-udp-gro-forwarding on',
                '-K eth1 scatter-gather on', '-K eth1 tcp-segmentation-offload on',
                '-K eth1 rx-udp-gro-forwarding on']
            assert actual == expected, actual
print('Complete finalizer passed for both boot modes; real disk/runtime checks remain in CI.')
