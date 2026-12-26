#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Use sparse regular files only. Never attach, mount or probe a host disk."""
import os
from pathlib import Path
import re
import runpy
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest

project = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(project/'scripts'))
import n1_layout as layout
clean = runpy.run_path(str(project/'scripts/clean-installer.py'))['clean']
upstream = Path(sys.argv.pop(1)).resolve()
original = (upstream/'files/openwrt-install-amlogic').read_text()
checks = project/'files/common/usr/libexec/n1/install-checks.sh'


class Layout(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)

    def test_adaptation(self):
        changed = re.sub('(?m)^(ROOT[12]|BOOT|BLANK[1-4]|ZSTD_LEVEL)="[0-9]+"', r'\1="99"', original)
        self.assertEqual(clean(original), clean(changed))
        zstd = next(line for line in original.splitlines() if line.startswith('ZSTD_LEVEL='))
        for anchor in ('n\np\n1\n$start1', zstd, 'fdisk /dev/', '#Mainline U-BOOT detection'):
            with self.assertRaises((AssertionError, ValueError)):
                clean(original.replace(anchor, 'incompatible'))
        def run(bad):
            for name in ('mk_s905d_n1.sh', 'public_funcs', 'files/first_run.sh'):
                path = self.base/name
                path.parent.mkdir(exist_ok=True)
                data = re.sub('(?m)^((?:export )?(?:ZSTD_LEVEL|SKIP_MB|BOOT_MB|ROOTFS_MB))=[0-9]+',
                              r'\1=99', (upstream/name).read_text())
                if bad:
                    data = data.replace(bad, 'incompatible')
                path.write_text(data)
            proc = subprocess.run([sys.executable, project/'scripts/prepare-flippy.py', self.base],
                                  capture_output=True)
            self.assertEqual(proc.returncode == 0, not bad, proc.stderr)
        run(None)
        self.assertIn('SKIP_MB=4\nBOOT_MB=384\nROOTFS_MB=1536', (self.base/'mk_s905d_n1.sh').read_text())
        self.assertIn('export ZSTD_LEVEL=1\n', (self.base/'public_funcs').read_text())
        for bad in ('create_partition "$TGT_DEV"', 'rootflags=compress=', 'export ZSTD_LEVEL=', '>/root/first_run.log'):
            run(bad)

    def test_boot_chain(self):
        vendor = upstream/'files/s905d/u-boot-2015-phicomm-n1.bin'
        self.assertIn(layout.VENDOR_SHA, checks.read_text())
        boot = upstream/'files/bootfiles/amlogic'
        layout.check_boot(boot, vendor)
        for name in ('boot-emmc.ini','boot-emmc.cmd','boot-emmc.scr'):
            shutil.copy(boot/name, self.base/name)
        for name in ('boot-emmc.ini','boot-emmc.cmd','boot-emmc.scr'):
            path = self.base/name
            original = path.read_bytes()
            path.write_bytes(original.replace(b'${LINUX}', b'/zImage'))
            with self.assertRaises(AssertionError):
                layout.check_boot(self.base, vendor)
            path.write_bytes(original)

    def test_image(self):
        path = self.base/'image'
        sector = bytearray(512)
        sector[510:] = b'\x55\xaa'
        for off, typ, start, count in ((446,12,4,384),(462,131,388,1536)):
            sector[off+4] = typ
            struct.pack_into('<II', sector, off+8, start*2048, count*2048)
        def make(size=1924):
            with path.open('wb') as out:
                out.write(sector)
                out.truncate(size << 20)
        make()
        layout.audit(path)
        for size in (1923, 2049):
            make(size)
            with self.assertRaises(ValueError):
                layout.audit(path)
        for pos in (450,454,458,470,474,478,511):
            sector[pos] ^= 1
            make()
            with self.assertRaises(ValueError):
                layout.audit(path)
            sector[pos] ^= 1

    def test_usb(self):
        root = self.base
        script = (layout.expansion().replace('/sys/class/block', str(root)).replace('/etc/', str(root)+'/')
                  .replace('/proc/mounts', str(root/'mounts')).replace('/var/lock/', str(root)+'/')
                  .replace('-b "$dev$1"', '-f "$path/partition"'))
        # Mock every device operation, including formatting and mounts.
        mocks = '''
realpath() { echo /devices/usb1/sda; }
lsblk() { echo dos; }
blkid() { echo btrfs; }
logger() { :; }
parted() {
    if [[ $1 == -ms ]]; then
        printf 'BYT;\\n/dev/sda:%ss:scsi:512:512:msdos:N1:;\\n1:8192s:794623s:786432s:fat32::;\\n2:794624s:3940351s:3145728s:btrfs::;\\n' "$total"
    else
        echo "$*" >>calls
        n=3; [[ ! -e sda/sda3 ]] || n=4
        command mkdir sda/sda$n
        echo "$n" >sda/sda$n/partition
        echo "${6%s}" >sda/sda$n/start
        echo "$(( ${7%s} - ${6%s} + 1 ))" >sda/sda$n/size
    fi
}
mkfs.btrfs() { echo "$*" >>calls; }
mount() { :; }
mkdir() { :; }
'''
        (root/'sda/queue').mkdir(parents=True)
        (root/'sda/queue/logical_block_size').write_text('512')
        (root/'mounts').write_text('/dev/sda2 / btrfs rw 0 0\n/dev/sda1 /boot vfat rw 0 0\n')
        for i, start, size in [(1,4,384),(2,388,1536)]:
            part = root/f'sda/sda{i}'
            part.mkdir()
            for name, value in [('start', start*2048), ('size', size*2048), ('partition',i)]:
                (part/name).write_text(str(value))
        hook = f'{root}/first_run.sh >/root/first_run.log 2>&1\n'
        def run(ok, writes=False, mb=7456, fields='4 384 1536'):
            (root/'sda/size').write_text(str(mb*2048))
            (root/'part_size').write_text(fields)
            (root/'rc.local').write_text(hook+'# keep\n')
            calls = root/'calls'
            calls.unlink(missing_ok=True)
            result = subprocess.run(['bash','-c',mocks+script], cwd=root, text=True, capture_output=True)
            self.assertEqual(result.returncode == 0, ok, result.stderr)
            self.assertEqual(calls.exists(), writes)
            if writes:
                self.assertEqual(len(calls.read_text().splitlines()), 4)
            self.assertIn('# keep', (root/'rc.local').read_text())
        run(False, mb=3460)
        run(False, fields='4 384 2048')
        run(False, fields='4 384 1536\n4 384 1536')
        for path in ('mounts','sda/sda1/start','sda/sda2/size','sda/queue/logical_block_size'):
            p = root/path
            old = p.read_text()
            p.write_text('0')
            run(False)
            p.write_text(old)
        run(True, True)
        run(True)
        shutil.rmtree(root/'sda/sda4')
        run(False)
        shutil.rmtree(root/'sda/sda3')
        run(True, True, mb=16000)

    def kernel_table(self, disk, entries):
        root = self.base/'sys'
        if root.exists():
            shutil.rmtree(root)
        (root/disk.name).mkdir(parents=True)
        (root/disk.name/'size').write_text(str(disk.stat().st_size // 512))
        for i, (start, count) in entries.items():
            node = root/f'{disk.name}p{i}'
            node.mkdir()
            for key, value in [('partition', i), ('start', start), ('size', count)]:
                (node/key).write_text(str(value))

    def test_old_boundaries(self):
        disk = self.base/'mmcblk2'
        plan = """source "$1"
lsblk() {
    if [[ $3 == NAME ]]; then echo mmcblk2; echo mmcblk2p1; echo mmcblk2p3; else echo dos; fi
}
n1_disk_plan "$2" 1048576 "$3"
"""
        def run(start, count, valid=False, change=None):
            sector = bytearray(512)
            sector[510:] = bytes.fromhex('55aa')
            entries = {1: (start, count), 3: (1, 100)}
            for i, geometry in entries.items():
                off = 446 + 16*(i-1)
                sector[off+4] = 131
                struct.pack_into('<II', sector, off+8, *geometry)
            with disk.open('wb') as out:
                out.write(sector)
                out.truncate(1048576)
            self.kernel_table(disk, entries)
            if change:
                key, value = change
                file = self.base/'sys'/key
                if value is None:
                    file.unlink()
                else:
                    file.write_text(value)
            proc = subprocess.run(['bash','-c',plan,'fixture',checks,disk,self.base/'sys'],
                                  capture_output=True, text=True)
            self.assertEqual(proc.returncode == 0, valid, (start,count,change,proc.stderr))
            self.assertEqual(proc.stdout, 'd\n3\nd\n' if valid else '')
        run(101,1947,True)
        for pair in [(2047,2),(0xffffffff,2),(101,0xffffffff),(0,1),(101,0),(100,1)]:
            run(*pair)
        for change in [('mmcblk2/size','2049'), ('mmcblk2p1/start','102'), ('mmcblk2p1/size','1946'),
                       ('mmcblk2p3/partition','2'), ('mmcblk2p3/start',' 1'), ('mmcblk2p3/size',None)]:
            run(101,1947,change=change)

    def test_disk_plan(self):
        disk = self.base/'mmcblk2'
        script = clean(original)
        commands = script.split('cat >>/var/lock/n1-install/fdisk.script <<EOF')[1].split('\n',1)[1].split('\nEOF')[0]
        command = script.split('if ! fdisk_output=$(')[1].split(' <')[0].replace('/dev/${EMMC_NAME}', str(disk))
        self.assertTrue(command.startswith('fdisk -B -w never -W never '), command)
        for table, ids, valid in [('',[],True), ('dos',[],True), ('dos',[1,3],True), ('dos',[4],True),
                                  ('dos',[1,2,3,4],True), ('gpt',[1],False), ('dos',[5],False),
                                  ('dos',[1,2],False), ('dos',[3,3],False), ('fail',[],False)]:
            sector = bytearray(512)
            sector[:444] = os.urandom(444)
            if table:
                sector[510:] = b'\x55\xaa'
            for i in set(ids):
                if i > 4:
                    continue
                off = 446+16*(i-1)
                sector[off+4] = 238 if table=='gpt' else (5 if ids==[1,2] else 131)
                struct.pack_into('<II',sector,off+8,i*65536,65536)
            with disk.open('wb') as out:
                out.write(sector)
                out.truncate((7456<<20)+512*57)
            self.kernel_table(disk, {i: (i*65536,65536) for i in ids})
            names = '\n'.join(['mmcblk2'] + [f'mmcblk2p{i}' for i in ids])
            plan = '''set -eo pipefail
source "$1"
lsblk() {
    [[ "$mock_table" != fail ]] || return 1
    if [[ $3 == NAME ]]; then echo "$mock_names"; else echo "$mock_table"; fi
}
EMMC_SIZE=$(stat -c %s "$2")
n1_disk_plan "$2" "$EMMC_SIZE" "$3"
''' + layout.emmc() + 'cat <<EOF\n' + commands + '\nEOF\n'
            proc = subprocess.run(['bash','-c',plan,'fixture',checks,disk,self.base/'sys'], text=True,
                                  env=dict(os.environ,mock_table=table,mock_names=names),capture_output=True)
            self.assertEqual(proc.returncode==0,valid,(table,ids,proc.stderr))
            if not valid:
                continue
            if ids == [1,3]:
                self.assertTrue(proc.stdout.startswith('d\n3\nd\nn\n'))
            result = subprocess.run(command.split(),input=proc.stdout,text=True,capture_output=True,timeout=10)
            self.assertEqual(result.returncode,0,result.stderr)
            with disk.open('rb') as inp:
                got = inp.read(512)
            self.assertEqual([j for j in range(444) if got[j]!=sector[j]],[],(table,ids))
            for i,(start,count) in enumerate([(68,512),(800,1536),(2336,1536),(3872,3584)]):
                self.assertEqual(struct.unpack_from('<II',got,454+16*i), (start*2048,count*2048),
                                 (table,ids,result.stdout[-500:]))
                self.assertEqual(got[450+16*i],12 if not i else 131)

unittest.main()
