#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Offline checks for N1 CLI and LuCI catalogs."""
import ast
import json
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import cli_i18n

# Verified against immortalwrt/luci openwrt-25.12 modules/luci-base/po/zh_Hans/base.po
# Git blob 6b263be4936326713e2c3eb69442772cc3be9c1f. Keep these in the stock catalog.
NATIVE = {
    'Local Time',
    'Actions', 'Apply backup?', 'Backup', 'Backup file list', 'Cancel', 'Checking image…',
    'Click "Generate archive" to download a tar archive of the current configuration files.',
    'Close', 'Configuration', 'Continue', 'Dismiss', 'Download backup', 'Firmware Version',
    'Flash image...', 'Flash image?', 'Flash new firmware image', 'Flash operations',
    'Flashing…', 'Generate archive', 'Image', 'Image check failed:',
    'Keep settings and retain the current configuration', 'Open list...', 'Perform reset',
    'Rebooting…', 'Reset to defaults', 'Restore', 'Restore backup', 'Save',
    'Show current backup file list', 'Upload archive...', 'Upload has been cancelled',
    'Verifying the uploaded image file.',
    'The uploaded backup archive appears to be valid and contains the files listed below. '
    'Press "Continue" to restore the backup and reboot, or "Cancel" to abort the operation.',
}


def unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f'Duplicate translation: {key!r}')
        if not key.strip() or not isinstance(value, str) or not value.strip():
            raise ValueError(f'Empty translation: {key!r}')
        result[key] = value
    return result


def luci_sources():
    for path in (ROOT / 'files').rglob('*.js'):
        yield path.read_text()
    # Decode Python literals so escaped indentation in embedded views is real whitespace.
    for script in ('integrate-native-flash.py', 'customize-status.py'):
        tree = ast.parse((ROOT / 'scripts' / script).read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                yield node.value


class Translations(unittest.TestCase):
    def test_luci(self):
        catalog = json.loads((ROOT / 'config/i18n/zh-cn.json').read_text(), object_pairs_hook=unique)
        self.assertEqual(NATIVE.intersection(catalog), set())
        calls = re.compile(r"""\b_\(\s*('(?:\\.|[^'\\])*'|"(?:\\.|[^"\\])*")\s*\)""")
        used = {ast.literal_eval(token) for src in luci_sources() for token in calls.findall(src)}
        self.assertEqual(used - NATIVE, set(catalog))
        for key, value in catalog.items():
            self.assertEqual(re.findall(r'%[A-Za-z]', key), re.findall(r'%[A-Za-z]', value), key)

    def test_cli(self):
        catalog = json.loads((ROOT / 'config/cli-i18n.json').read_text(), object_pairs_hook=unique)
        for key, value in catalog.items():
            with self.subTest(message=key):
                self.assertEqual(cli_i18n.PARAM.findall(key), cli_i18n.PARAM.findall(value))
                self.assertEqual(re.findall(r'%[A-Za-z]', key), re.findall(r'%[A-Za-z]', value))
        # The two Flippy scripts are generated and checked by test_finalize.py.
        for name in cli_i18n.FILES:
            if name in ('usr/sbin/openwrt-install-amlogic', 'usr/sbin/openwrt-backup'):
                continue
            with self.subTest(script=name):
                cli_i18n.localize((ROOT / 'files/common' / name).read_text(), catalog)


if __name__ == '__main__':
    unittest.main()
