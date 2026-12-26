# SPDX-License-Identifier: GPL-2.0-only
import hashlib, io, os, pathlib, subprocess, tarfile, tempfile, unittest
HERE=pathlib.Path(__file__).parent
LIB=HERE.parents[1]/'files/common/usr/libexec/n1/factory-store.sh'
COMMIT='a'*40; REV='r9 · aaaaaaa'; KERNEL='6.18.68-flippy-95+'; RELEASE='25.12.6'
NAMES=['boot-files.sha256','boot-mode','boot.tar.gz','rootfs.tar.gz','system-files.sha256']

class Factory(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.base=pathlib.Path(self.tmp.name)
        self.src=self.base/'source';self.src.mkdir();self.store=self.base/'store';self.store.mkdir(mode=0o700)
        self.files={'etc/n1-build/source-commit':COMMIT,'etc/n1-build/build-revision':REV,'etc/n1-build/upgrade-abi':'1','etc/n1-build/transaction-abi':'1','etc/n1-build/build.env':'N1_SYSTEM=immortalwrt\nKERNEL_RELEASE='+KERNEL,'etc/openwrt_release':"DISTRIB_RELEASE='"+RELEASE+"'",'etc/apk/world':'base','usr/bin/base':'factory'}
        self.rebuild()
    def archive(self,path,files):
        with tarfile.open(path,'w:gz') as t:
            for n,v in files.items():
                b=(v+'\n').encode();m=tarfile.TarInfo(n);m.size=len(b);t.addfile(m,io.BytesIO(b))
    def sums(self):
        (self.src/'SHA256SUMS').write_text(''.join(hashlib.sha256((self.src/n).read_bytes()).hexdigest()+'  '+n+'\n' for n in NAMES))
    def rebuild(self):
        self.archive(self.src/'rootfs.tar.gz',self.files);self.archive(self.src/'boot.tar.gz',{'./zImage':'kernel'})
        for n,v in [('boot-mode','1'),('boot-files.sha256','fixture'),('system-files.sha256','fixture')]: (self.src/n).write_text(v+'\n')
        self.sums()
    def publish(self,commit=COMMIT,rev=REV,kernel=KERNEL,release=RELEASE,reserve='0',inject=''):
        code='set -Eeuo pipefail; source "$1"; shift; sync(){ :; }; '+(inject+'; ' if inject else '')+'n1_factory_publish "$@"'
        return subprocess.run(['bash','-c',code,'fixture',str(LIB),str(self.store),str(self.src),commit,rev,kernel,release,reserve],capture_output=True,text=True,timeout=15)
    def ok(self,r): self.assertEqual(r.returncode,0,r.stderr+r.stdout);return self.store/r.stdout.strip()
    def fail(self,r): self.assertNotEqual(r.returncode,0,r.stdout)
    def legacy(self):
        code = '''set -eu
source "$1"
shift
sync() { :; }
n1_import_legacy "$@"
'''
        return subprocess.run(['bash','-c',code,'fixture',str(LIB),str(self.src),str(self.base),
                               str(self.store),COMMIT,REV,KERNEL,RELEASE], capture_output=True,text=True)

    def test_import_existing_imm_archive(self):
        (self.base/'factory.sha256').write_bytes((self.src/'SHA256SUMS').read_bytes())
        result=self.legacy()
        self.assertEqual(result.returncode,0,result.stderr)
        ref=(self.base/'factory.ref').read_text().strip()
        self.assertEqual(ref,hashlib.sha256((self.src/'SHA256SUMS').read_bytes()).hexdigest())
        self.assertTrue((self.store/ref/'rootfs.tar.gz').samefile(self.src/'rootfs.tar.gz'))
        self.fail(self.legacy())

    def test_reject_stale_legacy(self):
        (self.base/'factory.sha256').write_text('old')
        self.fail(self.legacy())
        self.assertFalse((self.base/'factory.ref').exists())
        self.assertFalse(list(self.store.iterdir()))

    def test_both_slots_required_for_collection(self):
        import shutil
        self.store=self.base/'.n1-factory'
        self.store.mkdir(mode=0o700)
        a=self.ok(self.publish())
        self.files['usr/bin/base']='next'
        self.rebuild()
        b=self.ok(self.publish())
        self.files['usr/bin/base']='third'
        self.rebuild()
        c=self.ok(self.publish())
        legacy=self.base/'.n1-upgrade/factory-2'
        shutil.copytree(a,legacy)
        unknown=self.store/('b'*64)
        unknown.mkdir(mode=0o700)
        (unknown/'user').write_text('untouched')
        link=self.store/('c'*64)
        link.symlink_to(a)
        def prune(ref):
            return subprocess.run(['bash','-c','set -eu; source "$1"; sync(){ :; }; n1_factory_prune "$2" "$3" "$4"',
                                   'fixture',str(LIB),str(self.store),c.name,ref],capture_output=True,text=True)
        for ref in ('','../','d'*64):
            self.fail(prune(ref))
            self.assertTrue(a.exists() and legacy.exists())
        result=prune(b.name)
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertFalse(a.exists() or legacy.exists())
        self.assertTrue(b.exists() and c.exists() and link.is_symlink())
        self.assertEqual((unknown/'user').read_text(),'untouched')
        self.assertEqual(prune(c.name).returncode,0)
        self.assertTrue(c.exists() and not b.exists())

    def test_incompatible_abi(self):
        self.files['etc/n1-build/transaction-abi']='2'
        self.rebuild()
        self.fail(self.publish())

    def test_publish(self):
        dst=self.ok(self.publish());self.assertEqual(dst.name,hashlib.sha256((self.src/'SHA256SUMS').read_bytes()).hexdigest());self.assertEqual((dst/'rootfs.tar.gz').read_bytes(),(self.src/'rootfs.tar.gz').read_bytes());self.assertEqual(dst.stat().st_mode&0o777,0o700)
    def test_reuse(self):
        d=self.ok(self.publish());inode=d.stat().st_ino;self.assertEqual(self.ok(self.publish()).stat().st_ino,inode)
    def test_preserve_prior(self):
        d=self.ok(self.publish());old=(d/'rootfs.tar.gz').read_bytes();self.files['usr/bin/base']='new';self.rebuild();new=self.ok(self.publish());self.assertNotEqual(d,new);self.assertEqual((d/'rootfs.tar.gz').read_bytes(),old)
    def test_only_three_archive_scans(self):
        calls=self.base/'tar-calls'
        result=self.publish(inject='tar(){ printf "scan\\n" >> "'+str(calls)+'"; command tar "$@"; }')
        self.ok(result)
        self.assertEqual(calls.read_text().splitlines(),['scan']*3)
    def test_duplicate_identity(self):
        with tarfile.open(self.src/'rootfs.tar.gz','r:gz') as src:
            members=[(m,src.extractfile(m).read()) for m in src.getmembers()]
        with tarfile.open(self.src/'rootfs.tar.gz','w:gz') as dst:
            for m,data in members+[members[0]]: dst.addfile(m,io.BytesIO(data))
        self.sums();self.fail(self.publish())
    def test_symlink_identity(self):
        with tarfile.open(self.src/'rootfs.tar.gz','w:gz') as dst:
            for n,v in self.files.items():
                m=tarfile.TarInfo(n)
                if n=='etc/n1-build/source-commit':
                    m.type=tarfile.SYMTYPE;m.linkname='/etc/passwd';dst.addfile(m)
                else:
                    data=(v+'\n').encode();m.size=len(data);dst.addfile(m,io.BytesIO(data))
        self.sums();self.fail(self.publish())
    def test_copy_corruption(self):
        self.fail(self.publish(inject='cp(){ command cp "$@" || return; case "$3" in */rootfs.tar.gz) printf x >> "$3";; esac; }'))
        self.assertEqual(list(self.store.iterdir()),[])
    def test_wrong_commit(self):self.fail(self.publish(commit='b'*40))
    def test_wrong_revision(self):self.fail(self.publish(rev='r10 · aaaaaaa'))
    def test_wrong_kernel(self):self.fail(self.publish(kernel='6.12.121'))
    def test_wrong_release(self):self.fail(self.publish(release='25.12.5'))
    def test_missing_world(self):del self.files['etc/apk/world'];self.rebuild();self.fail(self.publish())
    def test_traversal(self):self.files['../escape']='bad';self.rebuild();self.fail(self.publish())
    def test_bad_manifest(self):(self.src/'SHA256SUMS').write_text('a'*64+'  /etc/passwd\n');self.fail(self.publish())
    def test_bad_hash(self):(self.src/'boot.tar.gz').write_bytes(b'bad');self.fail(self.publish())
    def test_symlink_source(self):p=self.src/'boot-mode';p.unlink();p.symlink_to('/dev/null');self.fail(self.publish())
    def test_corrupt_existing(self):d=self.ok(self.publish());(d/'boot-mode').write_text('0');self.fail(self.publish());self.assertEqual((d/'boot-mode').read_text(),'0')
    def test_no_space(self):self.fail(self.publish(reserve='900000000000000000'));self.assertEqual(list(self.store.iterdir()),[])
    def test_copy_failure(self):self.fail(self.publish(inject='cp(){ return 1; }'));self.assertEqual(list(self.store.iterdir()),[])
    def test_rename_failure(self):self.fail(self.publish(inject='mv(){ return 1; }'));self.assertEqual(list(self.store.iterdir()),[])
    def test_sync_failure(self):self.fail(self.publish(inject='sync(){ return 1; }'));self.assertEqual(list(self.store.iterdir()),[])
    def test_wrong_store_permissions(self):self.store.chmod(0o755);self.fail(self.publish())

if __name__=='__main__':unittest.main(verbosity=2)
