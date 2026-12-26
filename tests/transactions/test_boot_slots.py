import pathlib, subprocess, tempfile, unittest, os, hashlib
HERE=pathlib.Path(__file__).parent
BOOT=HERE.parents[1]/'files/common/usr/libexec/n1/boot-slots.sh'
U2='8199710c-577b-4df5-9585-76d5a0ebacf4'; U3='c6b23b4a-e64c-4a5e-a84a-042f29edb88e'; U4='cd774509-f372-4f4e-b9d2-b90d27962da9'
DTB='dtb/amlogic/meson-gxl-s905d-phicomm-n1.dtb'; FILES=['zImage','uInitrd',DTB]
BASE=f'LINUX=/zImage\nINITRD=/uInitrd\n\n# N1\nFDT=/{DTB}\nAPPEND=root=UUID={U2} rootfstype=btrfs rootflags=compress=zstd:1 console=ttyAML0,115200n8 console=tty0 no_console_suspend consoleblank=0 fsck.fix=yes fsck.repair=yes net.ifnames=0 cgroup_enable=cpuset cgroup_memory=1 cgroup_enable=memory swapaccount=1\n'

def run(code,*args,env=None):
    return subprocess.run(['bash','-c',code,'fixture',*map(str,args)],capture_output=True,text=True,timeout=10,env=env)

class Boot(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup);self.base=pathlib.Path(t.name);self.boot=self.base/'boot';self.next=self.base/'next';self.journal=self.base/'journal'
        for root in (self.boot,self.next):
            root.mkdir();(root/'uEnv.txt').write_text(BASE)
            for n in ('boot.ini','boot.cmd','boot.scr','emmc_autoscript','emmc_autoscript.cmd','u-boot.emmc'): (root/n).write_text(n)
            for n in FILES:
                f=root/n;f.parent.mkdir(parents=True,exist_ok=True);f.write_text(root.name+n)
    def execute(self,active=2,inactive=3,old=U2,new=U3,free=100000000,inject='',preflight=False):
        # Only sync is replaced for ordinary-directory tests; no real mount.
        code='set -Eeuo pipefail; source "$1"; shift; sync(){ :; }; '+inject+'; '+('n1_boot_preflight' if preflight else 'n1_boot_switch')+' "$@"' if inject else 'set -Eeuo pipefail; source "$1"; shift; sync(){ :; }; '+('n1_boot_preflight' if preflight else 'n1_boot_switch')+' "$@"'
        return run(code,BOOT,self.boot,self.next,self.journal,active,inactive,old,new,U2,free)
    def assert_old(self):
        self.assertEqual((self.boot/'uEnv.txt').read_text(),BASE)
        for n in FILES:self.assertEqual((self.boot/n).read_text(),'boot'+n)
    def rejects(self,**kw):
        p=self.execute(**kw);self.assertNotEqual(p.returncode,0,p.stdout);self.assert_old()
    def test_legacy_switch(self):
        r=self.execute();self.assertEqual(r.returncode,0,r.stderr);self.assertEqual((self.journal/'phase').read_text().strip(),'awaiting-boot-confirmation')
        self.assertEqual((self.journal/'previous.uEnv').read_text(),BASE)
        for n in FILES:
            self.assertEqual((self.boot/n).read_text(),'boot'+n);self.assertEqual((self.boot/'n1-slots/p3'/n).read_text(),'next'+n)
        self.assertIn('root=UUID='+U3,(self.boot/'uEnv.txt').read_text())
    def test_pending_blocks_retry(self):
        self.journal.mkdir();self.rejects()
    def test_reverse_and_repeat(self):
        r=self.execute();self.assertEqual(r.returncode,0,r.stderr);(self.journal).rename(self.base/'confirmed1') # simulate externally verified boot, not a production confirmation
        r=self.execute(active=3,inactive=2,old=U3,new=U4);self.assertEqual(r.returncode,0,r.stderr);self.journal.rename(self.base/'confirmed2')
        r=self.execute(active=2,inactive=3,old=U4,new=U3);self.assertEqual(r.returncode,0,r.stderr)
    def test_space(self):self.rejects(free=1)
    def test_stable_change(self): (self.next/'boot.scr').write_text('different');self.rejects()
    def test_vendor_entry_change(self):
        (self.next/'emmc_autoscript').write_text('different');self.rejects()
    def test_vendor_entry_missing(self):
        (self.boot/'emmc_autoscript.cmd').unlink();self.rejects()
    def test_bootloader_change(self): (self.next/'u-boot.emmc').write_text('different');self.rejects()
    def test_extlinux(self): (self.next/'extlinux').mkdir();self.rejects()
    def test_missing_kernel(self): (self.next/'zImage').unlink();self.rejects()
    def test_duplicate_key(self): (self.next/'uEnv.txt').write_text(BASE+'LINUX=/zImage\n');self.rejects()
    def test_duplicate_root(self): (self.next/'uEnv.txt').write_text(BASE.replace('rootfstype=', 'root=UUID='+U3+' rootfstype='));self.rejects()
    def test_cross_slot(self): (self.next/'uEnv.txt').write_text(BASE.replace('LINUX=/zImage','LINUX=/n1-slots/p2/zImage'));self.rejects()
    def test_wrong_root(self): self.rejects(old=U4)
    def test_copy_failure(self):
        for name in FILES:
            with self.subTest(name=name):
                self.rejects(inject=f'cp(){{ [[ "$2" != */n1-slots/p3/{name} ]] || return 8; command cp "$@"; }}');self.assertTrue(self.journal.exists());self.journal.rename(self.base/('journal-'+pathlib.Path(name).name))
    def test_cd_failure_stops_before_hash(self):
        result=self.execute(inject='cd(){ return 9; }; sha256sum(){ echo unexpected-hash >&2; return 0; }')
        self.assertNotEqual(result.returncode,0,result.stdout)
        self.assertNotIn('unexpected-hash',result.stderr)
        self.assert_old()
    def test_selector_copy_failure(self): self.rejects(inject='cp(){ [[ "$2" != */uEnv.next ]] || return 8; command cp "$@"; }')
    def test_rename_failure(self): self.rejects(inject='mv(){ return 9; }')
    def test_sync_failure(self): self.rejects(inject='sync(){ return 9; }')
    def test_hash_failure(self): self.rejects(inject='sha256sum(){ if [[ "$1" == -c ]]; then return 8; fi; command sha256sum "$@"; }')
    def test_symlink_slot(self):
        (self.boot/'n1-slots').symlink_to(self.next);self.rejects()
    def test_same_uuid(self): self.rejects(new=U2)

if __name__=='__main__':unittest.main(verbosity=2)
