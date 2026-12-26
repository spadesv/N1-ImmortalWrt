#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
from pathlib import Path
import sys
import tempfile
import unittest

project = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(project/'scripts'))
from runtime_tools import COMMANDS, audit_tools


class RuntimeTools(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.bin = self.root/'bin'
        self.bin.mkdir()
        (self.bin/'busybox').touch(mode=0o755)
        for command in COMMANDS:
            (self.bin/command).symlink_to('busybox')
        (self.root/'lib/apk/packages').mkdir(parents=True)
        (self.root/'lib/libz.so.1').touch()

    def test_preflight(self):
        source = (project/'scripts/build-rootfs.sh').read_text()
        branch = source.split('    tree=${targets[0]}')[1].split('\nelse')[0]
        self.assertIn('python3 "$project/scripts/runtime_tools.py" "$tree"', branch)
        for name in ('apk','uci','ubus','ip','sing-box','fw4','sysctl','swapoff','logger','reboot'):
            link = self.bin/name
            link.unlink()
            with self.assertRaisesRegex(AssertionError, name):
                audit_tools(self.root, preflight=True)
            link.symlink_to('/bin/busybox')

    def test_alternatives(self):
        (self.bin/'stat').unlink()
        meta = self.root/'lib/apk/packages/stat.alternatives'
        meta.write_text('100:/bin/stat:/bin/busybox 300:/bin/stat:/bin/provider')
        for mode in (None, 0o644):
            if mode:
                (self.bin/'provider').touch(mode=mode)
            with self.assertRaisesRegex(AssertionError, 'executable: stat'):
                audit_tools(self.root, preflight=True)
        (self.bin/'provider').chmod(0o755)
        self.assertEqual(audit_tools(self.root, preflight=True)['stat'], 'bin/provider')
        with self.assertRaisesRegex(AssertionError, 'executable: stat'):
            audit_tools(self.root)
        (self.bin/'stat').symlink_to('/bin/provider')
        self.assertEqual(audit_tools(self.root)['stat'], 'bin/provider')

    def test_host_path(self):
        (self.bin/'bash').unlink()
        (self.bin/'bash').symlink_to('../../../../usr/bin/bash')
        for mode in (True, False):
            with self.assertRaisesRegex(AssertionError, 'executable: bash'):
                audit_tools(self.root, preflight=mode)


unittest.main()
