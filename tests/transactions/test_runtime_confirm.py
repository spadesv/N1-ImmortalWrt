# SPDX-License-Identifier: GPL-2.0-only
import pathlib, subprocess, tempfile, unittest
from test_boot_slots import U3
from test_transaction import COMMIT, REV, KERNEL, NEWID
HERE = pathlib.Path(__file__).parent
LIB = HERE.parents[1] / 'files/common/usr/libexec/n1/runtime-confirm.sh'
TX = HERE.parents[1] / 'files/common/usr/libexec/n1/transaction.sh'
TABLE = '/dev/mmcblk2p3 / btrfs rw,relatime 0 0\n/dev/mmcblk2p1 /boot vfat rw 0 0\n/dev/mmcblk2p4 /mnt/mmcblk2p4 btrfs rw 0 0\n'
MOCKS = r'''
blkid() {
    case "$*" in
        '-s LABEL -o value /dev/mmcblk2p1') printf '%s\n' EMMC_BOOT ;;
        '-s UUID -o value /dev/mmcblk2p3') printf '%s\n' "$EXPECTED_UUID" ;;
        *) return 1 ;;
    esac
}
jsonfilter() {
    if [[ "$1" == -i ]]; then
        case "$4" in '@.project') echo spadesv/N1-ImmortalWrt;; '@.board') echo phicomm,n1;; *) return 1;; esac
    else
        cat >/dev/null
        case "$2" in *".$FAILED_SERVICE.instances."*) echo false;; *) echo true;; esac
    fi
}
uname() { printf '%s\n' "$EXPECTED_KERNEL"; }
ubus() {
    [[ "$3 $4 $5" != 'call network.interface dump' || "$NETWORK_FAIL" != 1 ]] || return 1
    [[ "$3 $4 $5" != 'call system info' || "$SYSTEM_FAIL" != 1 ]] || return 1
    echo '{}'
}
'''

class Runtime(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.base=pathlib.Path(self.tmp.name); self.etc=self.base/'etc';self.table=self.base/'mounts'
        self.write('mounts',TABLE);self.write('sys/mmcblk2/device/type','MMC\n');self.write('model','Phicomm N1\0');self.write('boot-id',NEWID+'\n')
        for n,v in {'identity.json':'{}','source-commit':COMMIT+'\n','build-revision':REV+'\n','upgrade-abi':'1\n'}.items():self.write('etc/n1-build/'+n,v)
        self.write('etc/openwrt_release',"DISTRIB_RELEASE='25.12.6'\n")
        for n in ('network','system'):self.write('etc/config/'+n,'config fixture\n')
        (self.etc/'rc.d').mkdir();(self.etc/'uci-defaults').mkdir()
    def write(self,path,data):
        f=self.base/path;f.parent.mkdir(parents=True,exist_ok=True);f.write_text(data)
    def run_case(self,action,fail='',network='0',system='0',uuid=U3,kernel=KERNEL):
        code=r'''set -Eeuo pipefail; source "$1"; source "$2"; shift 2
EXPECTED_UUID=$1; EXPECTED_KERNEL=$2; FAILED_SERVICE=$3; NETWORK_FAIL=$4; SYSTEM_FAIL=$5; shift 5
'''+MOCKS+'\n'+action
        return subprocess.run(['bash','-c',code,'fixture',str(TX),str(LIB),uuid,kernel,fail,network,system,str(self.table),str(self.base/'sys'),str(self.etc),str(self.base/'boot-id'),str(self.base/'model')],capture_output=True,text=True,timeout=5)
    def observe(self,**kw):return self.run_case('n1_runtime_observe "$@"; printf "%s\\n" "$n1_running_root" "$n1_running_slot" "$n1_running_uuid" "$n1_shared"',**kw)
    def health(self,**kw):return self.run_case('n1_runtime_health "$3"',**kw)
    def ok(self,r):self.assertEqual(r.returncode,0,r.stderr+r.stdout)
    def fail(self,r):self.assertNotEqual(r.returncode,0,r.stdout)
    def test_observe(self):
        r=self.observe();self.ok(r);self.assertEqual(r.stdout.splitlines(),['/dev/mmcblk2p3','3',U3,'/mnt/mmcblk2p4'])
    def test_usb(self):self.write('mounts',TABLE.replace('/dev/mmcblk2p3','/dev/sda2'));self.fail(self.observe())
    def test_sd(self):self.write('sys/mmcblk2/device/type','SD\n');self.fail(self.observe())
    def test_wrong_board(self):self.write('model','Other board');self.fail(self.observe())
    def test_boot_wrong_device(self):self.write('mounts',TABLE.replace('/dev/mmcblk2p1','/dev/mmcblk1p1'));self.fail(self.observe())
    def test_shared_wrong_device(self):self.write('mounts',TABLE.replace('/dev/mmcblk2p4','/dev/sda4'));self.fail(self.observe())
    def test_shared_readonly(self):self.write('mounts',TABLE.replace('p4 btrfs rw','p4 btrfs ro'));self.fail(self.observe())
    def test_duplicate_mount(self):self.write('mounts',TABLE+TABLE.splitlines()[1]+'\n');self.fail(self.observe())
    def test_bad_uuid(self):self.fail(self.observe(uuid='invalid'))
    def test_bad_revision(self):self.write('etc/n1-build/build-revision','r9 · bbbbbbb\n');self.fail(self.observe())
    def test_bad_abi(self):self.write('etc/n1-build/upgrade-abi','2\n');self.fail(self.observe())
    def test_symlink_identity(self):
        p=self.etc/'n1-build/source-commit';p.unlink();p.symlink_to(self.base/'boot-id');self.fail(self.observe())
    def test_release_missing(self): (self.etc/'openwrt_release').unlink();self.fail(self.observe())
    def test_release_duplicate(self):self.write('etc/openwrt_release',"DISTRIB_RELEASE='25.12.6'\nDISTRIB_RELEASE='25.12.5'\n");self.fail(self.observe())
    def test_release_malformed(self):self.write('etc/openwrt_release',"DISTRIB_RELEASE='snapshot'\n");self.fail(self.observe())
    def test_healthy(self):self.ok(self.health())
    def test_pending_defaults(self):
        for name in ('zz-spadesv-n1','zz-spadesv-led'):
            with self.subTest(name=name):
                self.write('etc/uci-defaults/'+name,'pending');self.fail(self.health());(self.etc/'uci-defaults'/name).unlink()
    def test_network_unavailable(self):self.fail(self.health(network='1'))
    def test_ubus_unavailable(self):self.fail(self.health(system='1'))
    def test_network_not_running(self):self.fail(self.health(fail='network'))
    def test_disabled_management(self):self.ok(self.health(fail='uhttpd'))
    def test_enabled_management_not_running(self):
        for name in ('rpcd','uhttpd','dropbear'):
            with self.subTest(name=name):
                link=self.etc/'rc.d'/('S50'+name);link.symlink_to('../init.d/'+name);self.fail(self.health(fail=name));self.ok(self.health());link.unlink()
    def test_missing_config(self):(self.etc/'config/network').unlink();self.fail(self.health())

if __name__=='__main__':unittest.main(verbosity=2)
