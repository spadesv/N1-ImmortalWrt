#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
# SPDX-FileCopyrightText: 2026 SpadesV
"""Exercise factory extraction and bootloader guards without disk access."""
import fcntl
import hashlib
import importlib.util
import os
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
project = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('clean_installer', project/'scripts/clean-installer.py')
module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
packit = Path(sys.argv[1]).parent
source = Path(sys.argv[1]).read_text(); sys.argv = [sys.argv[0]]

class FactoryInstall(unittest.TestCase):
    def test_root_compression(self):
        cleaned = module.clean(source)
        self.assertIn('ZSTD_LEVEL="1"', cleaned)
        self.assertIn('mount -t btrfs -o compress=zstd:${ZSTD_LEVEL} /dev/${EMMC_NAME}p2', cleaned)
        self.assertIn('rootflags=compress=zstd:${ZSTD_LEVEL}', cleaned)
        self.assertIn('UUID=${ROOTFS1_UUID} / btrfs compress=zstd:${ZSTD_LEVEL}', cleaned)
        self.assertIn("option options 'compress=zstd:${ZSTD_LEVEL}'", cleaned)
        shared = 'mount -t btrfs /dev/${EMMC_NAME}p4 /mnt/${EMMC_NAME}p4'
        self.assertIn(shared, source)
        self.assertIn(shared, cleaned)

    def test_hotplug_target_guard(self):
        handler=(project/'files/common/etc/hotplug.d/block/10-mount').read_text()
        with tempfile.TemporaryDirectory() as tmp:
            base=Path(tmp); marker=base/'target'; calls=base/'calls'
            marker.write_text('mmcblk2\n')
            block=base/'block'
            block.write_text('#!/bin/sh\nprintf "%s\\n" "$*" >> "$TEST_CALLS"\n')
            block.chmod(0o755)
            handler=handler.replace('/var/lock/n1-install/target',str(marker)).replace('/sbin/block',str(block))
            script=base/'10-mount'; script.write_text(handler)
            for action in ['add','remove']:
                for device,allowed in [('mmcblk2',False),('mmcblk2p1',False),
                                       ('mmcblk2p4',False),('sda1',True),('mmcblk1p1',True)]:
                    calls.unlink(missing_ok=True)
                    subprocess.run(['sh','-c','. "$1"','hotplug',str(script)],check=True,
                        env={**os.environ,'ACTION':action,'DEVNAME':device,'TEST_CALLS':str(calls)})
                    self.assertEqual(calls.exists(),allowed,(action,device))
            marker.unlink()
            subprocess.run(['sh','-c','. "$1"','hotplug',str(script)],check=True,
                env={**os.environ,'ACTION':'add','DEVNAME':'mmcblk2p1','TEST_CALLS':str(calls)})
            self.assertTrue(calls.exists())

    def test_install_lock_cleanup(self):
        frontend=(project/'files/common/usr/sbin/n1-install').read_text()
        a=frontend.index('mkdir -p /var/lock')
        b=frontend.index('# Force a new boot-area backup',a)
        tail=frontend[frontend.index('status=0\n'):]
        with tempfile.TemporaryDirectory() as tmp:
            base=Path(tmp); lock=base/'n1-install'; backend=base/'backend'
            backend.write_text('test "$(cat "$TEST_LOCK/target")" = mmcblk2 || exit 90\nexit "$TEST_RESULT"\n')
            script='set -eu\ntarget=/dev/mmcblk2\n'+frontend[a:b].replace('/var/lock',str(base)).replace('/.reserved',str(base))+tail.replace('/usr/sbin/openwrt-install-amlogic',str(backend))
            with (base/'n1-upgrade.guard').open('a') as guard:
                fcntl.flock(guard, fcntl.LOCK_EX)
                result=subprocess.run(['sh','-c',script],capture_output=True,text=True)
                self.assertEqual(result.returncode,1)
                self.assertIn('系统维护任务正在进行',result.stderr)
                self.assertFalse(lock.exists())
            marker=base/'.n1-restore'
            marker.mkdir()
            result=subprocess.run(['sh','-c',script],capture_output=True,text=True)
            self.assertIn('配置恢复未完成',result.stderr)
            self.assertNotEqual(result.returncode,0)
            marker.rmdir()
            for status in (0,7):
                result=subprocess.run(['sh','-c',script],env={**os.environ,
                    'TEST_LOCK':str(lock),'TEST_RESULT':str(status)})
                self.assertEqual(result.returncode,status)
                self.assertFalse(lock.exists())

    def test_luci_poweroff_guard(self):
        source = (project/'files/common/usr/libexec/n1/poweroff').read_text()
        self.assertEqual(source.count('/sbin/poweroff'), 1)
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            proof = base/'requested'
            mounts = base/'mounts'
            mounts.write_text('/dev/mmcblk2p3 / btrfs rw 0 0\n')
            script = (source.replace('/var/lock', tmp).replace('/.reserved', tmp).replace('/mnt/', tmp + '/')
                      .replace('/proc/mounts', str(mounts))
                      .replace('/sbin/poweroff', 'mock_shutdown')
                      .replace('sleep 10', 'true'))
            def run(expected, result=0):
                stub = '''mock_shutdown() {
    echo requested >>"$PROOF"
    # A second writer must still be refused during the shutdown command.
    if flock -n "$GUARD" true; then exit 90; fi
    return "$RESULT"
}
'''
                proc = subprocess.run(['sh','-c',stub + script], capture_output=True,
                                      env=dict(os.environ, PROOF=str(proof), RESULT=str(result),
                                               GUARD=str(base/'n1-upgrade.guard')))
                self.assertEqual(proc.returncode, expected, proc.stderr)
                if expected in (75, 76):
                    self.assertFalse(proof.exists())
            with (base/'n1-upgrade.guard').open('a') as guard:
                fcntl.flock(guard, fcntl.LOCK_EX)
                run(75)
            for path in ('n1-install', 'n1-upgrade', '.n1-restore', 'mmcblk2p4/.n1-upgrade/boot-backup/pending'):
                marker = base/path
                marker.parent.mkdir(parents=True, exist_ok=True)
                marker.touch()
                run(76)
                marker.unlink()
            phase=base/'mmcblk2p4/.n1-transactions/current/phase'
            phase.parent.mkdir(parents=True)
            for value in ('switching','awaiting-boot-confirmation','unknown'):
                phase.write_text(value)
                run(76)
            phase.write_text('confirmed')
            run(1, 1)
            run(0)
            mounts.write_text('/dev/sda2 / btrfs rw 0 0\n')
            run(0)
            self.assertEqual(proof.read_text().splitlines(), ['requested'] * 3)

    def test_fdisk_diagnostics(self):
        cleaned = module.clean(source)
        start = cleaned.index('if ! fdisk_output=')
        end = cleaned.index('n1_unmount_target\nstarts=(', start)
        block = cleaned[start:end].replace('/var/lock/n1-install/fdisk.script', '/dev/null')
        self.assertIn('dd if=/root/BackupOldBootloader.img', block)
        # Exercise the generated control flow with shell stubs and no disk access.
        script = """
EMMC_NAME=mock
fdisk() { echo prompt; echo diagnostic >&2; return "$status"; }
dd() { echo restore; }
sync() { :; }
""" + block + 'echo continue'
        for status in ('0', '1'):
            result = subprocess.run(['bash', '-uc', script], text=True, capture_output=True,
                                    env=dict(os.environ, status=status))
            self.assertEqual(result.returncode, int(status))
            if status == '0':
                self.assertEqual(result.stdout, 'continue\n')
                self.assertEqual(result.stderr, '')
            else:
                self.assertIn('diagnostic', result.stderr)
                self.assertIn('分区表写入失败', result.stdout)
                self.assertIn('restore', result.stdout)
                self.assertNotIn('continue', result.stdout)

    def test_install_progress(self):
        cleaned = module.clean(source)
        for part, message in [(1, '启动文件安装完成。'), (2, '系统分区安装完成。')]:
            self.assertEqual(cleaned.count(message), 1)
            self.assertLess(cleaned.index('umount /mnt/${EMMC_NAME}p%d ||' % part),
                            cleaned.index(message))
        self.assertIn('echo "正在创建初始只读快照…"', cleaned)
        self.assertIn('检查安装空间', cleaned)
        self.assertLess(cleaned.index('n1_factory_install_plan'), cleaned.index('dd if=/dev/$EMMC_NAME'))

    def test_unmount_before_destructive_operations(self):
        cleaned=module.clean(source)
        self.assertIn('n1_unmount_target\nstarts=(', cleaned)
        self.assertLess(cleaned.index('fdisk -B -w never -W never /dev/'), cleaned.index('starts=('))
        self.assertLess(cleaned.index('分区布局与预期不一致'), cleaned.index('dd if=/dev/zero'))
        lines=cleaned.splitlines()
        for i,line in enumerate(lines):
            if line.strip().startswith('mkfs.'):
                self.assertEqual(lines[i-1],'n1_unmount_target')
        a=cleaned.index('n1_unmount_target() {')
        b=cleaned.index('swapoff -a ||',a)
        with tempfile.TemporaryDirectory() as tmp:
            base=Path(tmp); mounts=base/'mountinfo'; reached=base/'writes'
            mounts.write_text('1 0 179:1 / /mnt/emmc rw - vfat /dev/mmcblk2p1 rw\n')
            helper=(project/'files/common/usr/libexec/n1/mounts.sh').read_text().replace('/proc/self/mountinfo',str(mounts))+cleaned[a:b]
            script='''error_msg() { exit 1; }
EMMC_NAME=mmcblk2
lsblk() { echo '/dev/mmcblk2p1 179:1  '; }
umount() { return 1; }
'''+helper+'n1_unmount_target\ntouch "'+str(reached)+'"\n'
            result=subprocess.run(['bash','-c',script])
            self.assertNotEqual(result.returncode,0)
            self.assertFalse(reached.exists())

    def test_real_mountinfo_and_padded_lsblk(self):
        with tempfile.TemporaryDirectory() as tmp:
            base=Path(tmp); mounts=base/'mountinfo'; calls=base/'calls'
            fixture=('40 31 179:1 / /mnt/mmcblk2p1 rw - vfat /dev/mmcblk2p1 rw\n'
                     '42 31 0:40 / /mnt/mmcblk2p2 rw - btrfs /dev/mmcblk2p2 rw\n'
                     '43 31 0:42 / /mnt/mmcblk2p3 rw - btrfs /dev/mmcblk2p3 rw\n'
                     '41 31 179:4 / /mnt/mmcblk2p4 rw - ext4 /dev/mmcblk2p4 rw\n'
                     '50 31 8:2 / / rw - btrfs /dev/sda2 rw\n'
                     '51 31 8:1 / /boot rw - vfat /dev/sda1 rw\n'
                     '52 31 179:1 /folder /mnt/deeper/space\\040dir rw - vfat /dev/mmcblk2p1 rw\n')
            helper=(project/'files/common/usr/libexec/n1/mounts.sh').read_text().replace('/proc/self/mountinfo',str(mounts))
            mocks='''lsblk() {
    printf '/dev/mmcblk2   179:0  \\n/dev/mmcblk2p1 179:1  \\n/dev/mmcblk2p2 179:2  \\n/dev/mmcblk2p3 179:3  \\n/dev/mmcblk2p4 179:4  \\n'
}
umount() {
    printf '%s\\n' "$1" >> "$TEST_CALLS"
    python3 - "$TEST_MOUNTS" "$1" <<'PY'
from pathlib import Path
import sys
p=Path(sys.argv[1]);target=sys.argv[2].replace(' ',chr(92)+'040')
p.write_text(''.join(line for line in p.read_text().splitlines(True) if line.split()[4]!=target))
PY
}
'''
            mounts.write_text(fixture)
            env={**os.environ,'TEST_MOUNTS':str(mounts),'TEST_CALLS':str(calls)}
            result=subprocess.run(['bash','-c',helper+mocks+'n1_mountpoints /dev/mmcblk2'],env=env,capture_output=True,text=True,check=True)
            self.assertEqual(set(result.stdout.splitlines()),{'/mnt/mmcblk2p1','/mnt/mmcblk2p2','/mnt/mmcblk2p3','/mnt/mmcblk2p4',r'/mnt/deeper/space\040dir'})
            subprocess.run(['bash','-c',helper+mocks+'n1_unmount_device /dev/mmcblk2'],env=env,check=True)
            self.assertEqual(calls.read_text().splitlines()[0],'/mnt/deeper/space dir')
            self.assertEqual(len(calls.read_text().splitlines()),5)
            self.assertIn('/dev/sda2',mounts.read_text())
            self.assertIn('/dev/sda1',mounts.read_text())
            self.assertNotIn('/dev/mmcblk2',mounts.read_text())
            # Even umount returning success must not hide a remaining mount.
            mounts.write_text(fixture)
            result=subprocess.run(['bash','-c',helper+mocks+'umount() { :; }; n1_unmount_device /dev/mmcblk2'],env=env)
            self.assertNotEqual(result.returncode,0)
            result=subprocess.run(['bash','-c',helper+'lsblk() { return 1; }; n1_unmount_device /dev/mmcblk2'])
            self.assertNotEqual(result.returncode,0)

    def test_mount_identity(self):
        cleaned = module.clean(source)
        for args in ['1 vfat', '2 btrfs', '4 btrfs']:
            self.assertIn('n1_mount_matches ' + args, cleaned)
        helper = cleaned[cleaned.index('n1_mount_matches() {'):cleaned.index('swapoff -a ||')]
        with tempfile.TemporaryDirectory() as tmp:
            mounts = Path(tmp) / 'mounts'
            script = 'EMMC_NAME=mmcblk2\n' + helper.replace('/proc/mounts', str(mounts))
            valid = '/dev/mmcblk2p2 /mnt/mmcblk2p2 btrfs rw,relatime 0 0\n'
            for line in ('', valid, valid.replace('/dev/mmcblk2p2', '/dev/sda2'),
                         valid.replace('rw,', 'ro,'), valid.replace('btrfs', 'vfat'),
                         valid.replace('/mnt/mmcblk2p2', '/mnt/mmcblk2p20'), valid + valid):
                mounts.write_text(line)
                result = subprocess.run(['bash', '-c', script + 'n1_mount_matches 2 btrfs'])
                self.assertEqual(result.returncode == 0, line == valid, line)

    def test_install_preflight_and_partition_readback(self):
        cleaned = module.clean(source)
        plan = cleaned[cleaned.index('# N1 installation preflight'):cleaned.index('# N1: preserve existing')]
        plan = plan.replace('/usr/libexec/n1/install-checks.sh', '"$lib"').replace(
            'n1_factory_install_plan /.factory / ', 'n1_factory_install_plan "$src" "$live" ')
        guard = cleaned[cleaned.index('starts=('):cleaned.index('echo "分区表写入完成。"')]
        guard = guard.replace('/sys/class/block', '$sys')
        script = """error_msg() { echo "$*" >&2; exit 1; }
lsblk() {
    case "$*" in
        "-bdnr -o LOG-SEC /dev/mock") echo "$sector"; return "$read_rc" ;;
        "-bdn -o LOG-SEC /dev/mock") printf '%7s\\n' "$sector" ;;
        *) return 1 ;;
    esac
}
uname() { echo 6.18.69-flippy-95+; }
""" + plan + 'echo BEFORE_FDISK\n' + guard + 'echo BEFORE_FORMAT\n'
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            live = base/'live'
            build = live/'etc/n1-build'
            build.mkdir(parents=True)
            (live/'etc/apk').mkdir()
            (live/'etc/apk/world').write_text('base-files\n')
            (live/'etc/openwrt_release').write_text("DISTRIB_RELEASE='25.12.2'\n")
            (build/'source-commit').write_text('a'*40)
            (build/'build-revision').write_text('r26 · aaaaaaa')
            (build/'identity.json').write_text('{}')
            (build/'upgrade-abi').write_text('1')
            (build/'transaction-abi').write_text('1')
            (build/'build.env').write_text('N1_SYSTEM=immortalwrt\nKERNEL_RELEASE=6.18.69-flippy-95+\n')
            with tarfile.open(base/'rootfs.tar.gz', 'w:gz') as tar:
                tar.add(live/'etc', arcname='etc')
            with tarfile.open(base/'boot.tar.gz', 'w:gz') as tar:
                tar.add(build/'build.env', arcname='zImage')
            for name in ['boot-mode', 'boot-files.sha256', 'system-files.sha256']:
                (base/name).write_text('0\n' if name == 'boot-mode' else '1\n')
            def write_manifest():
                (base/'SHA256SUMS').write_text(''.join(
                    hashlib.sha256(p.read_bytes()).hexdigest() + '  ' + p.name + '\n'
                    for p in base.iterdir() if p.is_file() and p.name != 'SHA256SUMS'))
            write_manifest()
            fields = []
            for i, (start, size) in enumerate([(68,512), (800,1536), (2336,1536), (3872,3584)], 1):
                part = base/f'mmcblk2p{i}'
                part.mkdir()
                for field, value in [('start', start), ('size', size)]:
                    (part/field).write_text(str(value*2048))
                    fields.append(part/field)

            def check(stage, **override):
                env = dict(os.environ, src=tmp, live=str(live), sys=tmp,
                           lib=str(project/'files/common/usr/libexec/n1/install-checks.sh'),
                           AMLOGIC_SOC='s905d', SHARED_FSTYPE='btrfs', EMMC_NAME='mmcblk2',
                           EMMC_DEVPATH='/dev/mock', EMMC_SIZE='7818182656', K510='0',
                           sector='512', read_rc='0')
                env.update(override)
                result = subprocess.run(['bash', '-uc', script], env=env, text=True, capture_output=True)
                self.assertEqual(result.returncode == 0, stage == 2, result.stderr)
                self.assertEqual('BEFORE_FDISK' in result.stdout, stage >= 1, result.stderr)
                self.assertEqual('BEFORE_FORMAT' in result.stdout, stage == 2, result.stderr)

            check(2)
            check(0, EMMC_SIZE=str((3872+256) << 20))
            check(0, K510='1')
            check(0, read_rc='1')
            for sector in ('4096', '', '512\n512', '512x'):
                check(0, sector=sector)
            for field in fields:
                original = field.read_text()
                field.write_text(str(int(original)+1))
                check(1)
                field.write_text(original)
            (build/'source-commit').write_text('b'*40)
            check(0)
            (build/'source-commit').write_text('a'*40)
            (base/'boot-mode').write_text('1\n')
            write_manifest()
            check(2, K510='1')
            (base/'boot.tar.gz').write_bytes(b'broken')
            check(0, K510='1')

    def test_shared_factory_store(self):
        cleaned = module.clean(source)
        start = cleaned.index('store=/mnt/${EMMC_NAME}p4/.n1-factory')
        block = cleaned[start:cleaned.index('sync || error_msg "最终写入同步失败"', start)]
        with tempfile.TemporaryDirectory() as tmp:
            shared = Path(tmp) / 'shared'
            shared.mkdir()
            (shared / 'user-file').write_text('keep')
            manifest = []
            for name in ['boot-files.sha256', 'boot-mode', 'boot.tar.gz', 'rootfs.tar.gz', 'system-files.sha256']:
                (Path(tmp) / name).write_text(name)
                manifest.append(hashlib.sha256(name.encode()).hexdigest() + '  ' + name)
            (Path(tmp) / 'SHA256SUMS').write_text('\n'.join(manifest) + '\n')
            block = block.replace('/mnt/${EMMC_NAME}p4', str(shared)).replace('/.factory/', tmp + '/')
            digest = hashlib.sha256((Path(tmp)/'SHA256SUMS').read_bytes()).hexdigest()
            subprocess.run(['bash', '-ec', block], check=True, env=dict(os.environ, n1_digest=digest))
            self.assertEqual((shared / '.n1-factory' / digest / 'rootfs.tar.gz').read_text(), 'rootfs.tar.gz')
            self.assertEqual((shared / 'user-file').read_text(), 'keep')

    def test_factory_extraction(self):
        cleaned=module.clean(source)
        a=cleaned.index('        echo "正在写入系统文件')
        b=cleaned.index('        echo "系统文件写入完成。"',a)
        block=cleaned[a:b]
        with tempfile.TemporaryDirectory() as tmp:
            base=Path(tmp); factory=base/'factory'; target=base/'target'
            factory.mkdir(); target.mkdir()
            for name in ['root','etc','bin','sbin','lib','opt','usr','www']:
                (factory/name).mkdir()
            (factory/'etc/shadow').write_text('root::0:0:99999:7:::\n')
            (factory/'etc/rc.local.orig').write_text('#!/bin/sh\nexit 0\n')
            (factory/'etc/first_run.sh').write_text('USB expansion')
            (factory/'etc/part_size').write_text('USB sizes')
            (factory/'usr/factory-file').write_text('factory')
            archive=base/'rootfs.tar.gz'
            with tarfile.open(archive,'w:gz') as tar:
                for p in factory.iterdir(): tar.add(p,arcname=p.name)
            # Live files must never be consulted, including boot files and /usr.
            live=base/'live'; (live/'usr').mkdir(parents=True)
            (live/'usr/user-installed-file').write_text('must not migrate')
            block=block.replace('/.factory/rootfs.tar.gz',str(archive))
            checks=base/'system-files.sha256'
            checks.write_text(hashlib.sha256((factory/'usr/factory-file').read_bytes()).hexdigest()+'  usr/factory-file\n')
            block=block.replace('/.factory/system-files.sha256',str(checks))
            (target/'etc/n1-build').mkdir(parents=True)
            block='n1_digest='+hashlib.sha256(checks.read_bytes()).hexdigest()+'\n'+block
            subprocess.run(['bash','-e','-o','pipefail','-c',
                'error_msg() { echo "$*" >&2; exit 1; };\n'+block],cwd=target,check=True,stdout=subprocess.DEVNULL)
            self.assertEqual((target/'etc/shadow').read_text().split(':')[1],'')
            self.assertTrue((target/'usr/factory-file').exists())
            self.assertFalse((target/'usr/user-installed-file').exists())
            self.assertFalse((target/'etc/first_run.sh').exists())
            self.assertFalse((target/'etc/part_size').exists())
            self.assertTrue((target/'etc/rc.local').exists())
            self.assertNotIn('(cd /boot &&',cleaned)
            self.assertIn('tar -xzpf /.factory/boot.tar.gz',cleaned)
            archive.write_bytes(b'corrupt')
            failed=subprocess.run(['bash','-c','error_msg() { exit 1; };\n'+block],cwd=target,capture_output=True)
            self.assertNotEqual(failed.returncode,0)

    def test_bootloader_preservation_guard(self):
        cleaned = module.clean(source)
        a = cleaned.index('# N1: preserve existing eMMC bootloader by default.')
        b = cleaned.index('n1_disk_plan ', a)
        self.assertLess(b, cleaned.index('dd if=/dev/$EMMC_NAME'))
        self.assertNotIn('dd if=${ANDROID_UBOOT}', cleaned)
        helper = project/'files/common/usr/libexec/n1/install-checks.sh'
        vendor = packit/'s905d/u-boot-2015-phicomm-n1.bin'
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            candidate, disk = base/'vendor', base/'disk'
            backup = os.urandom(4 << 20)
            disk.write_bytes(backup)
            guard = cleaned[a:b].replace('/lib/u-boot/u-boot-2015-phicomm-n1.bin', str(candidate))
            guard = guard.replace('/var/lock/n1-install', tmp)
            script = 'source "$1"; error_msg() { exit 1; }; ANDROID_UBOOT=$2; N1_WRITE_VENDOR_BOOTLOADER=$3\n' + guard
            script += 'if [[ -n $ANDROID_UBOOT ]]; then n1_write_vendor "$5/vendor.bin" "$4"; fi'
            def run(vendor_mode, ok):
                proc = subprocess.run(['bash','-c',script,'test',helper,candidate,str(vendor_mode),disk,base],
                                      capture_output=True)
                self.assertEqual(proc.returncode == 0, ok, proc.stderr)
            run(0, True)
            run(1, False)
            candidate.symlink_to(vendor.resolve())
            run(1, False)
            candidate.unlink()
            candidate.write_bytes(b'short')
            run(1, False)
            candidate.write_bytes(backup)
            run(1, False)
            self.assertEqual(disk.read_bytes(), backup)
            data = vendor.read_bytes()
            candidate.write_bytes(data)
            run(1, True)
            self.assertEqual(disk.read_bytes(), data[:444]+backup[444:512]+data[512:])
            broken = 'dd() { :; }; ' + script
            disk.write_bytes(backup)
            self.assertNotEqual(subprocess.run(['bash','-c',broken,'test',helper,candidate,'1',disk,base]).returncode,0)

unittest.main()
