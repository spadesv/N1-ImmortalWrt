import pathlib, subprocess, tempfile, unittest
import test_boot_slots
from test_boot_slots import BOOT, BASE, U2, U3, U4, FILES
TX=pathlib.Path(__file__).resolve().parents[2]/'files/common/usr/libexec/n1/transaction.sh'
COMMIT='a'*40; REV='r9 · aaaaaaa'; KERNEL='6.18.68-flippy-95+'; BOOTID='fc18a512-1a61-41b3-a0d4-c69d799b6147'; NEWID='fc18a512-1a61-41b3-a0d4-c69d799b6148'

class Transaction(unittest.TestCase):
    def setUp(self):
        fixture=test_boot_slots.Boot();fixture.setUp();self.addCleanup(fixture.doCleanups)
        self.boot=fixture.boot;self.next=fixture.next;self.tx=fixture.journal
        (self.next/'uEnv.txt').write_text(BASE.replace(U2,U3))
    def run_tx(self,command,*args,ready=True):
        script='set -Eeuo pipefail; source "$1"; source "$2"; shift 2; sync(){ :; }; n1_tx_runtime_ready(){ return '+('0' if ready else '1')+'; }; '+command+' "$@"'
        return subprocess.run(['bash','-c',script,'test',str(BOOT),str(TX),*map(str,args)],capture_output=True,text=True,timeout=10)
    def begin(self):
        return self.run_tx('n1_tx_begin',self.tx,self.boot,self.next,2,3,U2,U3,100000000,COMMIT,REV,KERNEL,BOOTID,'upgrade')
    def switch(self):return self.run_tx('n1_tx_switch',self.tx,self.boot,self.next,100000000)
    def confirm(self,slot=3,uuid=U3,commit=COMMIT,revision=REV,kernel=KERNEL,bootid=NEWID,ready=True):return self.run_tx('n1_tx_confirm',self.tx,self.boot,slot,uuid,commit,revision,kernel,bootid,ready=ready)
    def phase(self):return (self.tx/'phase').read_text().strip()
    def ok(self,result):self.assertEqual(result.returncode,0,result.stderr+result.stdout)
    def fail(self,result):self.assertNotEqual(result.returncode,0,result.stdout)
    def pending(self):self.ok(self.begin());self.ok(self.switch());self.assertEqual(self.phase(),'awaiting-boot-confirmation')
    def test_begin_before_write(self):
        self.ok(self.begin());self.assertEqual(self.phase(),'preparing');self.assertEqual((self.boot/'uEnv.txt').read_text(),BASE);self.fail(self.begin());self.fail(self.confirm())
    def test_success_and_repeat(self):
        self.pending();self.ok(self.confirm());self.assertEqual(self.phase(),'confirmed');self.ok(self.confirm());self.assertTrue((self.tx/'original.uEnv').exists());self.fail(self.begin())
    def test_old_boot(self):self.pending();self.fail(self.confirm(bootid=BOOTID));self.assertEqual(self.phase(),'awaiting-boot-confirmation')
    def test_wrong_slot(self):self.pending();self.fail(self.confirm(slot=2))
    def test_wrong_uuid(self):self.pending();self.fail(self.confirm(uuid=U4))
    def test_wrong_commit(self):self.pending();self.fail(self.confirm(commit='b'*40))
    def test_wrong_revision(self):self.pending();self.fail(self.confirm(revision='r10 · aaaaaaa'))
    def test_wrong_kernel(self):self.pending();self.fail(self.confirm(kernel='6.12.121'))
    def test_not_ready(self):self.pending();self.fail(self.confirm(ready=False));self.assertEqual(self.phase(),'awaiting-boot-confirmation');self.ok(self.confirm())
    def test_payload_corrupt(self):self.pending();(self.boot/'n1-slots/p3/zImage').write_text('bad');self.fail(self.confirm())
    def test_selector_changed(self):self.pending();(self.boot/'uEnv.txt').write_text(BASE);self.fail(self.confirm())
    def test_parent_phase_interrupted(self):self.pending();(self.tx/'phase').write_text('switching\n');self.ok(self.confirm())
    def test_child_phase_interrupted(self):self.pending();(self.tx/'boot/phase').write_text('switching\n');self.fail(self.confirm())
    def test_changed_incoming(self):self.ok(self.begin());(self.next/'zImage').write_text('changed');self.fail(self.switch());self.assertEqual((self.boot/'uEnv.txt').read_text(),BASE)
    def test_corrupt_record(self):self.pending();(self.tx/'record').write_text('bad\n');self.fail(self.confirm())
    def test_missing_journal(self):self.fail(self.confirm())
    def test_bad_child_hash(self):self.pending();(self.tx/'boot/next.sha256').write_text('bad\n');self.fail(self.confirm())
    def test_no_health_probe(self):
        self.pending();script='set -Eeuo pipefail; source "$1"; source "$2"; shift 2; n1_tx_confirm "$@"'
        r=subprocess.run(['bash','-c',script,'test',str(BOOT),str(TX),str(self.tx),str(self.boot),'3',U3,COMMIT,REV,KERNEL,NEWID],capture_output=True,text=True,timeout=10);self.fail(r);self.assertEqual(self.phase(),'awaiting-boot-confirmation')

if __name__=='__main__': unittest.main(verbosity=2)
