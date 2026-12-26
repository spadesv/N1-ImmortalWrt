# SPDX-License-Identifier: GPL-2.0-only
"""Run the actual new install entry and engine, mocking device boundaries."""
import pathlib
import shlex
import tarfile
import unittest
import test_boot_slots as boot
import test_factory_store as factory
import test_transaction as tx
import test_engine

HERE=pathlib.Path(__file__).parent
SOURCE=(HERE.parent.parent/'files/common/usr/libexec/n1/upgrade').read_text()

class Entry(unittest.TestCase):
    def setUp(self):
        self.e=test_engine.Engine();self.e.setUp();self.addCleanup(self.e.doCleanups)
        e=self.e
        self.stage=e.base/'stage';self.stage.mkdir()
        (self.stage/'image.img').write_bytes(b'expanded disk fixture')
        self.live_ref=e.base/'live-ref'
        self.reboot=e.base/'rebooted'
        self.calls=e.base/'calls'
        for path in (e.boot/'u-boot.emmc',e.next/'u-boot.emmc'):
            path.unlink()
        # Reproduce the factory archive names used by the actual prepare_boot.
        with tarfile.open(e.src/'boot.tar.gz','w:gz') as t:
            for p in e.next.iterdir():
                name=p.name
                if name in ('boot.ini','boot.cmd','boot.scr'):
                    name=name.replace('boot.','boot-emmc.')
                t.add(p,arcname='./'+name)
        (e.src/'boot-mode').write_text('0\n')
        e.refresh_hashes()

    def run_entry(self,mode='clean',operation='upgrade',failure=''):
        e=self.e
        vals=dict(stage=str(self.stage),tx=str(e.tx),store=str(e.store),
                  payload=str(e.src),commit=tx.COMMIT,version=factory.RELEASE,
                  incoming_revision=tx.REV,incoming_kernel=tx.KERNEL,
                  n1_running_commit=tx.COMMIT,n1_running_revision=tx.REV,
                  n1_running_kernel=tx.KERNEL,n1_running_release=factory.RELEASE,
                  n1_running_uuid=boot.U2,n1_running_bootid=tx.BOOTID,
                  active='2',inactive='3',upload=str(self.stage/'firmware.img.gz'),
                  calls=str(self.calls),rebooted=str(self.reboot),failure=failure)
        env='\n'.join(k+'='+shlex.quote(v) for k,v in vals.items())
        code=SOURCE[SOURCE.index('valid_boot_root()'):SOURCE.index('record_failure()')]
        code=code.replace('/etc/n1-build/factory.ref',shlex.quote(str(self.live_ref)))
        # Rewrite standalone /boot paths only, not stage/new-boot.
        import re
        code=re.sub(r'(?<![\w/])/boot(?=[/$;\s"\'])',str(e.boot),code)
        code=code.replace('/sbin/reboot','fixture_reboot')
        code+=r'''
die(){ printf 'N1_ERROR: %s\n' "$*" >&2; exit 1; }
set_phase(){ printf '%s\n' "$1" >>"$calls"; }
n1_load_engine(){ :; }
blkid(){ printf '%s\n' "$n1_running_uuid"; }
root=fixture
check_capacity(){ :; }
n1_upgrade_context(){ :; }
reuse_image(){ [[ "$1" == fixture ]]; }
n1_upgrade_target_identity(){ :; }
guard_live_packages(){ [[ "$1" == start ]]; }
prepare_software(){
    [[ "$failure" != package ]] || die 'package unavailable'
    [[ ! -e "$stage/image.img" && "$payload" == "$stage/incoming-factory" ]] || die 'image or unstaged input retained during preparation'
    n1_factory_hashes "$payload" || die 'staged factory invalid'
    printf 'image released before package preparation\n' >>"$calls"
    prepared_root=''
}
preserve(){ printf 'preserve\n' >>"$calls"; }
uuidgen(){ printf '%s\n' '''+boot.U3+r'''; }
n1_upgrade_boot_free(){ echo 100000000; }
n1_upgrade_open_guard(){ [[ "$failure" != guard ]] || die 'guard failure'; }
n1_upgrade_close_guard(){ :; }
n1_upgrade_retire_confirmed(){ :; }
close_image(){ :; }
stage_idle(){ :; }
sleep(){ :; }
fixture_reboot(){ [[ "$failure" != reboot ]] || return 1; touch "$rebooted"; }
if [[ "$failure" == write ]]; then n1_engine_write_root(){ return 1; }; fi
if [[ "$failure" == verify ]]; then n1_engine_verify_root(){ return 1; }; fi
if [[ "$failure" == switch ]]; then
    mv(){ if [[ "$1" == -f && "$2" == */uEnv.next ]]; then return 1; fi; command mv "$@"; }
fi
'''
        return e.call('install',mode,'reset' if operation=='reset' else 'fixture',inject=env+'\n'+code)

    def assert_pending(self,mode):
        e=self.e
        self.assertEqual(e.phase(),'awaiting-boot-confirmation')
        self.assertEqual((self.stage/'state').read_text(),'awaiting\n')
        self.assertTrue(self.reboot.exists())
        self.assertEqual((e.root/'fixture').read_text().splitlines()[2],mode)
        self.assertEqual(e.prior.read_text(),'untouched')
        self.assertEqual(e.shared.read_text(),'untouched')
        self.assertIn('root=UUID='+boot.U3,(e.boot/'uEnv.txt').read_text())

    def test_clean_entry(self):
        self.e.ok(self.run_entry());self.assert_pending('clean')
    def test_keep_entry(self):
        self.e.ok(self.run_entry('keep'));self.assert_pending('keep')
        self.assertIn('preserve',self.calls.read_text())
        self.assertIn('image released before package preparation',self.calls.read_text())
        self.assertFalse((self.stage/'incoming-factory').exists())
    def test_factory_reset_entry(self):
        e=self.e
        e.ok(e.call('n1_factory_publish',e.store,e.src,tx.COMMIT,tx.REV,tx.KERNEL,factory.RELEASE,0))
        self.live_ref.write_text(next(e.store.iterdir()).name+'\n')
        e.ok(self.run_entry(operation='reset'));self.assert_pending('clean')
        self.assertEqual(e.ref.read_text(),self.live_ref.read_text())
    def test_missing_reset_archive(self):
        e=self.e;e.fail(self.run_entry(operation='reset'));e.old()
        self.assertFalse(self.reboot.exists());self.assertFalse(e.tx.exists())
    def test_preflight_failures(self):
        e=self.e
        for failure in ('package','guard'):
            with self.subTest(failure=failure):
                e.fail(self.run_entry('keep',failure=failure));e.old()
                self.assertFalse(e.tx.exists());self.assertFalse(self.reboot.exists())
    def test_write_failure(self):
        e=self.e;e.fail(self.run_entry(failure='write'));e.old()
        self.assertEqual(e.phase(),'preparing');self.assertFalse(self.reboot.exists())
    def test_verify_failure(self):
        e=self.e;e.fail(self.run_entry(failure='verify'));e.old()
        self.assertFalse((e.tx/'root-ready').exists());self.assertFalse(self.reboot.exists())
    def test_selector_rename_failure(self):
        e=self.e;e.fail(self.run_entry(failure='switch'));e.old()
        self.assertEqual(e.phase(),'switching');self.assertFalse(self.reboot.exists())
    def test_reboot_failure(self):
        e=self.e;e.fail(self.run_entry(failure='reboot'))
        self.assertEqual(e.phase(),'awaiting-boot-confirmation');self.assertFalse(self.reboot.exists())

if __name__=='__main__': unittest.main()
