# SPDX-License-Identifier: GPL-2.0-only
import hashlib, pathlib, subprocess, tempfile, unittest
import test_boot_slots as boot
import test_factory_store as factory
import test_transaction as tx
HERE=pathlib.Path(__file__).parent

class Engine(unittest.TestCase):
    def setUp(self):
        a=boot.Boot();a.setUp();self.addCleanup(a.doCleanups)
        b=factory.Factory();b.setUp();self.addCleanup(b.doCleanups)
        self.base=a.base;self.boot=a.boot;self.next=a.next;self.tx=a.journal;self.store=b.store;self.src=b.src;self.f=b
        self.root=self.base/'target';self.root.mkdir();self.history=self.base/'history';self.history.mkdir(mode=0o700)
        self.ref=self.root/'etc/n1-build/factory.ref'
        self.prior=self.base/'prior';self.prior.write_text('untouched');self.shared=self.base/'user-data';self.shared.write_text('untouched')
        (self.next/'uEnv.txt').write_text(boot.BASE.replace(boot.U2,boot.U3))
        self.refresh_hashes()
    def refresh_hashes(self):
        (self.src/'boot-files.sha256').write_text(''.join(hashlib.sha256((self.next/n).read_bytes()).hexdigest()+'  '+n+'\n' for n in boot.FILES));self.f.sums()
    def call(self,command,*args,inject=''):
        code=r'''set -Eeuo pipefail
for lib in boot-slots.sh transaction.sh factory-store.sh engine.sh runtime-confirm.sh; do source "$1/$lib"; done
TARGET=$2; shift 2
sync(){ :; }
n1_engine_write_root(){
    local archive=$1 slot=$2 uuid=$3 mode=$4 digest=$5
    [[ "$slot" == 3 || "$slot" == 2 ]] || return 1
    tar -xzpf "$archive/rootfs.tar.gz" -C "$TARGET" || return 1
    printf '%s\n' "$digest" >"$TARGET/etc/n1-build/factory.ref" || return 1
    printf '%s\n' "$slot" "$uuid" "$mode" >"$TARGET/fixture"
}
n1_engine_verify_root(){
    [[ $(sed -n '1p' "$TARGET/fixture") == "$1" && $(sed -n '2p' "$TARGET/fixture") == "$2" && $(cat "$TARGET/etc/n1-build/factory.ref") == "$3" ]]
}
n1_tx_runtime_ready(){ :; }
'''+inject+'\n'+command+' "$@"'
        return subprocess.run(['bash','-c',code,'fixture',str(HERE.parents[1]/'files/common/usr/libexec/n1'),str(self.root),*map(str,args)],capture_output=True,text=True,timeout=20)
    def begin(self,src=None,operation='upgrade',mode='clean',ref='',active=2,inactive=3,old=boot.U2,new=boot.U3,revision=tx.REV,bootid=tx.BOOTID):
        return self.call('n1_engine_begin',self.tx,self.boot,self.next,self.store,src or self.src,active,inactive,old,new,100000000,tx.COMMIT,revision,tx.KERNEL,bootid,operation,mode,factory.RELEASE,0,ref)
    def write(self,inject=''):return self.call('n1_engine_write',self.tx,self.store,inject=inject)
    def switch(self):return self.call('n1_engine_switch',self.tx,self.boot,self.next,self.store,100000000)
    def confirm(self,slot=3,uuid=boot.U3,bootid=tx.NEWID,revision=tx.REV,inject=''):
        return self.call('n1_engine_confirm',self.tx,self.boot,self.store,self.ref,slot,uuid,tx.COMMIT,revision,tx.KERNEL,bootid,factory.RELEASE,inject=inject)
    def archive(self):return self.call('n1_engine_archive_confirmed',self.tx,self.history,self.boot,self.store,self.ref,3,boot.U3,tx.COMMIT,tx.REV,tx.KERNEL,tx.NEWID,factory.RELEASE)
    def test_cleanup_only_on_confirmed_boot(self):
        self.pending()
        script = r'''
n1_running_root=/dev/mmcblk2p3
n1_shared=/mnt/mmcblk2p4
n1_running_uuid='''+boot.U3+r'''
blkid(){ echo '''+boot.U2+r'''; }
mount(){
    [[ "$5" == /dev/mmcblk2p2 && "$4" == ro,rescue=nologreplay,subvolid=5 ]] || return 1
    mkdir -p "$6/etc/n1-build"
    cp "$TARGET/etc/n1-build/factory.ref" "$6/etc/n1-build/factory.ref"
}
umount(){
    rm "$1/etc/n1-build/factory.ref"
    rmdir "$1/etc/n1-build" "$1/etc"
}
n1_device_mount_matches(){ [[ "$1" == /dev/mmcblk2p2 && "$3" == ro ]]; }
n1_runtime_mount(){ [[ "$3" == /dev/mmcblk2p4 ]]; }
'''
        def collect(extra=''):
            return self.call('n1_runtime_prune',self.tx,self.store,self.root/'etc',inject=script+extra)
        self.fail(collect())
        self.ok(self.confirm())
        self.fail(collect('blkid(){ echo wrong; }'))
        self.fail(collect('n1_runtime_mount(){ return 1; }'))
        self.ok(collect())

    def test_confirmed_reboot_keeps_guards_without_rescanning(self):
        self.pending()
        def reboot():
            return self.call('n1_engine_confirm', self.tx, self.boot, self.store, self.ref,
                             3, boot.U3, tx.COMMIT, tx.REV, tx.KERNEL, tx.NEWID,
                             factory.RELEASE, 'reboot', inject='n1_factory_verify(){ return 1; }')
        self.fail(reboot())
        self.ok(self.confirm())
        self.ok(reboot())
        self.fail(self.confirm(inject='n1_factory_verify(){ return 1; }'))
        (self.tx/'root-ready').write_text('invalid\n')
        self.fail(reboot())

    def test_manual_reboot_recovers_only_matching_failure(self):
        self.ok(self.begin())
        self.ok(self.write())
        self.ok(self.switch())
        stage = self.base/'progress'
        stage.mkdir()
        for name, value in [('state','failed'), ('phase','rebooting'), ('error','reboot failed'),
                            ('awaiting-uuid',boot.U3)]:
            (stage/name).write_text(value)
        proof = subprocess.check_output(['sha256sum',self.tx/'record',stage/'error'])
        (stage/'reboot-failed').write_bytes(proof)
        def finish():
            return self.call('n1_runtime_finish_status',stage,boot.U3,'confirmed',self.tx)
        self.fail(self.confirm(bootid=tx.BOOTID))
        self.fail(self.confirm(revision='r99 · aaaaaaa'))
        self.fail(self.confirm(inject='n1_tx_runtime_ready(){ return 1; }'))
        self.fail(finish())
        self.ok(self.confirm())
        for name, replacement in [('error','later failure'), ('phase','writing'), ('reboot-failed','stale')]:
            original = (stage/name).read_bytes()
            (stage/name).write_text(replacement)
            self.ok(finish())
            self.assertEqual((stage/'state').read_text(),'failed')
            (stage/name).write_bytes(original)
        (stage/'awaiting-uuid').write_text(boot.U2)
        self.fail(finish())
        (stage/'awaiting-uuid').write_text(boot.U3)
        self.ok(finish())
        self.assertEqual((stage/'state').read_text().strip(),'done')
        self.assertFalse((stage/'reboot-failed').exists())
        (stage/'state').write_text('failed')
        self.ok(finish())
        self.assertEqual((stage/'state').read_text(),'failed')

    def test_completion_only_updates_matching_awaiting_state(self):
        stage = self.base/'progress'
        stage.mkdir()
        state = stage/'state'
        def finish():
            return self.call('n1_runtime_finish_status',stage,boot.U3,'confirmed')
        (stage/'awaiting-uuid').write_text(boot.U2)
        for value in ('checked','failed','running','idle'):
            state.write_text(value)
            self.ok(finish())
            self.assertEqual(state.read_text(),value)
        state.write_text('awaiting')
        self.fail(finish())
        self.assertEqual(state.read_text(),'awaiting')
        (stage/'awaiting-uuid').write_text(boot.U3)
        self.ok(finish())
        self.assertEqual(state.read_text(),'done\n')
        state.write_text('awaiting')
        self.ok(self.call('n1_runtime_finish_status',stage,boot.U3,'awaiting-boot-confirmation'))
        self.assertEqual(state.read_text(),'done\n')

    def phase(self):return (self.tx/'phase').read_text().strip()
    def ok(self,r):self.assertEqual(r.returncode,0,r.stderr+r.stdout)
    def fail(self,r):self.assertNotEqual(r.returncode,0,r.stdout)
    def pending(self):self.ok(self.begin());self.ok(self.write());self.ok(self.switch())
    def old(self):self.assertEqual((self.boot/'uEnv.txt').read_text(),boot.BASE);self.assertEqual(self.prior.read_text(),'untouched');self.assertEqual(self.shared.read_text(),'untouched')
    def test_upgrade_and_reset(self):
        self.pending();self.ok(self.confirm());self.assertEqual(self.phase(),'confirmed');self.ok(self.archive());self.assertFalse(self.tx.exists());self.assertTrue((self.history/boot.U3/'original.uEnv').is_file())
        src=self.store/self.ref.read_text().strip();(self.next/'uEnv.txt').write_text(boot.BASE.replace(boot.U2,boot.U4));self.root=self.base/'target2';self.root.mkdir();oldref=self.ref;self.ref=self.root/'etc/n1-build/factory.ref'
        self.ok(self.begin(src,operation='reset',ref=oldref,active=3,inactive=2,old=boot.U3,new=boot.U4,bootid=tx.NEWID));self.ok(self.write());self.ok(self.switch());self.ok(self.confirm(slot=2,uuid=boot.U4,bootid='fc18a512-1a61-41b3-a0d4-c69d799b6149'));self.assertEqual(self.phase(),'confirmed');self.assertEqual(self.ref.read_text(),oldref.read_text());self.assertEqual(self.shared.read_text(),'untouched')
    def test_switch_before_write(self):self.ok(self.begin());self.fail(self.switch());self.old()
    def test_pending_blocks(self):self.ok(self.begin());self.fail(self.begin());self.old()
    def test_write_failure(self):self.ok(self.begin());self.fail(self.write('n1_engine_write_root(){ return 1; }'));self.fail(self.write());self.fail(self.switch());self.old()
    def test_missing_writer(self):self.ok(self.begin());self.fail(self.write('unset -f n1_engine_write_root'));self.assertFalse((self.tx/'root-started').exists());self.old()
    def test_verification_failure(self):self.ok(self.begin());self.fail(self.write('n1_engine_verify_root(){ return 1; }'));self.fail(self.switch());self.old()
    def test_wrong_root_after_write(self):self.ok(self.begin());self.ok(self.write());self.ref.write_text('wrong');self.fail(self.switch());self.old()
    def test_boot_hash_mismatch(self):(self.next/'zImage').write_text('bad');self.fail(self.begin());self.assertFalse(self.tx.exists());self.assertEqual(list(self.store.iterdir()),[]);self.old()
    def test_corrupt_archive_after_stage(self):self.ok(self.begin());d=self.store/(self.tx/'factory.ref').read_text().strip();(d/'boot-mode').write_text('0');self.fail(self.write());self.old()
    def test_no_reset_reference(self):self.fail(self.begin(operation='reset'));self.old()
    def test_reset_wrong_source(self):self.ok(self.call('n1_factory_publish',self.store,self.src,tx.COMMIT,tx.REV,tx.KERNEL,factory.RELEASE,0));p=self.base/'ref';p.write_text(next(self.store.iterdir()).name+'\n');self.fail(self.begin(operation='reset',ref=p));self.old()
    def test_reset_keep_refused(self):self.fail(self.begin(operation='reset',mode='keep'));self.old()
    def test_confirm_wrong_reference(self):self.pending();self.ref.write_text('wrong');self.fail(self.confirm());self.assertEqual(self.phase(),'awaiting-boot-confirmation')
    def test_confirm_missing_root_started(self):self.pending();(self.tx/'root-started').unlink();self.fail(self.confirm());self.assertEqual(self.phase(),'awaiting-boot-confirmation')
    def runtime_confirm(self):
        inject=f'n1_running_slot=3; n1_running_uuid={boot.U3}; n1_running_commit={tx.COMMIT}; n1_running_revision="{tx.REV}"; n1_running_kernel={tx.KERNEL}; n1_running_bootid={tx.NEWID}; n1_running_release={factory.RELEASE}'
        return self.call('n1_runtime_confirm_transaction',self.tx,self.boot,self.store,self.root/'etc',inject=inject)
    def test_runtime_confirm_via_engine(self):self.pending();self.ok(self.runtime_confirm());self.assertEqual(self.phase(),'confirmed')
    def test_runtime_confirm_archive_corrupt(self):self.pending();d=self.store/(self.tx/'factory.ref').read_text().strip();(d/'boot-mode').write_text('0');self.fail(self.runtime_confirm());self.assertEqual(self.phase(),'awaiting-boot-confirmation')
    def test_runtime_confirm_ref_missing(self):self.pending();self.ref.unlink();self.fail(self.runtime_confirm());self.assertEqual(self.phase(),'awaiting-boot-confirmation')
    def test_confirm_not_ready(self):self.pending();self.fail(self.confirm(inject='n1_tx_runtime_ready(){ return 1; }'));self.assertEqual(self.phase(),'awaiting-boot-confirmation')
    def test_archive_before_confirm(self):self.pending();self.fail(self.archive());self.assertTrue(self.tx.exists())
    def test_confirmed_history_collision(self):self.pending();self.ok(self.confirm());(self.history/boot.U3).mkdir();self.fail(self.archive());self.assertTrue(self.tx.exists())
    def test_fractional_revision(self):self.f.files['etc/n1-build/build-revision']='r9.1 · aaaaaaa';self.f.rebuild();self.refresh_hashes();self.ok(self.begin(revision='r9.1 · aaaaaaa'));self.ok(self.write());self.ok(self.switch());self.ok(self.confirm(revision='r9.1 · aaaaaaa'))
if __name__=='__main__':unittest.main(verbosity=2)
