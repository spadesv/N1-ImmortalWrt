# SPDX-License-Identifier: GPL-2.0-only
# SPDX-FileCopyrightText: 2026 SpadesV
import importlib.util
import tarfile
import tempfile
import unittest
from pathlib import Path

spec = importlib.util.spec_from_file_location('autoload', Path(__file__).resolve().parents[1] / 'scripts/audit_autoload.py')
autoload = importlib.util.module_from_spec(spec)
spec.loader.exec_module(autoload)


class AutoloadTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.release = '6.18.68-flippy-95+'
        self.base = self.root / 'lib/modules' / self.release
        (self.base / 'kernel').mkdir(parents=True)
        for name in ('example', 'dependency'):
            (self.base / 'kernel' / (name + '.ko')).write_bytes(b'\0vermagic=' + self.release.encode() + b' SMP\0')
        (self.base / 'modules.dep').write_text('kernel/example.ko: kernel/dependency.ko\nkernel/dependency.ko:\n')
        (self.base / 'modules.builtin').write_text('kernel/built-in.ko\n')
        self.entries = self.root / 'etc/modules.d'
        self.entries.mkdir(parents=True)
        (self.entries / '10-example').write_text('example arg=1\nbuilt-in\n')
        boot = self.root / 'etc/modules-boot.d'
        boot.mkdir()
        (boot / '10-example').symlink_to('../modules.d/10-example')

    def test_closure(self):
        result = autoload.audit(self.root, self.release)
        self.assertEqual(result['dependency_closure'], ['built_in', 'dependency', 'example'])
        self.assertEqual(len(result['autoload']), 2)

    def test_missing_autoload(self):
        (self.entries / '99-missing').write_text('unknown\n')
        with self.assertRaisesRegex(ValueError, 'unknown'):
            autoload.audit(self.root, self.release)

    def test_wrong_abi(self):
        (self.base / 'kernel/dependency.ko').write_bytes(b'\0vermagic=wrong SMP\0')
        with self.assertRaisesRegex(ValueError, 'ABI mismatch'):
            autoload.audit(self.root, self.release)

    def test_unsafe_dependency(self):
        (self.base / 'modules.dep').write_text('../outside.ko:\n')
        with self.assertRaisesRegex(ValueError, 'Unsafe dependency'):
            autoload.audit(self.root, self.release)

    def test_broken_symlink(self):
        (self.entries / '99-invalid').symlink_to('../missing')
        with self.assertRaisesRegex(ValueError, 'Invalid autoload'):
            autoload.audit(self.root, self.release)

    def test_builtin_overlap_checks_loadable(self):
        with (self.base / 'modules.builtin').open('a') as out:
            out.write('kernel/other/example.ko\n')
        result = autoload.audit(self.root, self.release)
        self.assertEqual(result['builtin_name_overlaps'], {'example': 'kernel/example.ko'})
        (self.base / 'kernel/example.ko').write_bytes(b'invalid')
        with self.assertRaisesRegex(ValueError, 'ABI mismatch'):
            autoload.audit(self.root, self.release)

    def test_same_file_alias(self):
        (self.base / 'example.ko').symlink_to('kernel/example.ko')
        with (self.base / 'modules.dep').open('a') as out:
            out.write('example.ko: kernel/dependency.ko\n')
        self.assertEqual(autoload.audit(self.root, self.release)['indexed_modules'], 2)

    def test_distinct_module_conflict(self):
        (self.base / 'example.ko').write_bytes(b'different')
        with (self.base / 'modules.dep').open('a') as out:
            out.write('example.ko: kernel/dependency.ko\n')
        with self.assertRaisesRegex(ValueError, 'Ambiguous module'):
            autoload.audit(self.root, self.release)

    def test_adapt_reviewed_entries(self):
        (self.base / 'modules.builtin').write_text('kernel/built-in.ko\nkernel/crypto/sha512.ko\nkernel/crypto/crc32-cryptoapi.ko\n')
        (self.entries / '12-amazon-ena').write_text('ena\n')
        (self.entries / '09-crypto-sha512').write_text('0\n09\nsha512_generic\nsha512-arm64\n')
        (self.entries / '04-crypto-crc32').write_text('crc32_generic\n')
        result = autoload.adapt_autoload(self.root, self.release)
        self.assertEqual(len(result['adaptations']), 6)
        self.assertEqual((self.entries / '12-amazon-ena').read_text(), '')
        self.assertEqual((self.entries / '09-crypto-sha512').read_text(), 'sha512\n')
        self.assertEqual((self.entries / '04-crypto-crc32').read_text(), 'crc32_cryptoapi\n')

    def test_lib_xor_arm64_rename(self):
        entry = self.entries / 'lib-xor'
        entry.write_text('xor-neon\nxor\n')
        with (self.base / 'modules.builtin').open('a') as out:
            out.write('kernel/crypto/xor.ko\nkernel/arch/arm64/lib/xor-neon-arm64.ko\n')
        result = autoload.adapt_autoload(self.root, self.release)
        self.assertEqual(entry.read_text(), 'xor_neon_arm64\nxor\n')
        self.assertIn('xor_neon_arm64', result['dependency_closure'])
        self.assertEqual(autoload.adapt_autoload(self.root, self.release)['adaptations'], [])

    def test_lib_xor_keep_original(self):
        entry = self.entries / 'lib-xor'
        entry.write_text('xor-neon\nxor\n')
        with (self.base / 'modules.builtin').open('a') as out:
            out.write('kernel/crypto/xor.ko\nkernel/arch/arm64/lib/xor-neon.ko\n')
        self.assertEqual(autoload.adapt_autoload(self.root, self.release)['adaptations'], [])
        self.assertEqual(entry.read_text(), 'xor-neon\nxor\n')

    def test_lib_xor_missing_neon(self):
        (self.entries / 'lib-xor').write_text('xor_neon\nxor\n')
        with (self.base / 'modules.builtin').open('a') as out:
            out.write('kernel/crypto/xor.ko\n')
        with self.assertRaisesRegex(ValueError, 'Missing Linux 6.18 replacement: xor_neon -> xor_neon_arm64'):
            autoload.adapt_autoload(self.root, self.release)

    def test_adapt_reject_unknown_missing(self):
        (self.entries / '99-missing').write_text('unknown\n')
        with self.assertRaisesRegex(ValueError, 'unknown'):
            autoload.adapt_autoload(self.root, self.release)

    def test_adapt_require_replacement(self):
        (self.entries / '04-crypto-crc32').write_text('crc32_generic\n')
        with self.assertRaisesRegex(ValueError, 'Missing Linux 6.18 replacement'):
            autoload.adapt_autoload(self.root, self.release)

    def test_archive_and_failed_preparation(self):
        # A rejected dependency must leave all source entries unchanged.
        entry = self.entries / '12-amazon-ena'
        entry.write_text('ena\n')
        bad = self.entries / '99-missing'
        bad.write_text('unavailable\n')
        archive = self.root / 'modules.tar'
        with tarfile.open(archive, 'w') as out:
            out.add(self.base, arcname=self.release)
        with tarfile.open(archive) as source:
            records = {m.name: m for m in source if m.isfile()}
            with self.assertRaisesRegex(ValueError, 'unavailable'):
                autoload.prepare(self.root, self.release, source, records)
            self.assertEqual(entry.read_text(), 'ena\n')
            bad.unlink()
            report = autoload.prepare(self.root, self.release, source, records)
        self.assertEqual(entry.read_text(), '')
        self.assertTrue(report.pop('adaptations'))
        self.assertEqual(report, autoload.audit(self.root, self.release))
        with (self.base / 'kernel/dependency.ko').open('ab') as obj:
            obj.write(b'changed')
        self.assertNotEqual(report, autoload.audit(self.root, self.release))

    def test_optional_uas_requires_builtin_storage(self):
        entry = self.entries / 'usb-storage-uas'
        entry.write_text('uas\n')
        with self.assertRaisesRegex(ValueError, 'uas'):
            autoload.adapt_autoload(self.root, self.release)
        with (self.base / 'modules.builtin').open('a') as out:
            out.write('kernel/usb-storage.ko\n')
        autoload.adapt_autoload(self.root, self.release)
        self.assertEqual(entry.read_text(), '')
        entry.write_text('uas flag=1\n')
        with self.assertRaisesRegex(ValueError, 'uas'):
            autoload.adapt_autoload(self.root, self.release)
        with (self.base / 'modules.builtin').open('a') as out:
            out.write('kernel/uas.ko\n')
        autoload.adapt_autoload(self.root, self.release)
        self.assertEqual(entry.read_text(), 'uas flag=1\n')


if __name__ == '__main__':
    unittest.main()
