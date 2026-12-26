#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
# SPDX-FileCopyrightText: 2026 SpadesV
"""Minimal N1 adaptation after Flippy core packaging, before the factory snapshot."""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

root, boot, packit = (Path(p).resolve() for p in sys.argv[1:4])
uuid = sys.argv[4]
project = Path(os.environ['N1_PROJECT']).resolve()
original = Path(os.environ.get('N1_WORK_DIR') or project / '.work/immortalwrt') / 'rootfs-audit'
pins = dict(line.split('=', 1) for line in
            (project / 'config/common.env').read_text().splitlines()
            if line and not line.startswith('#'))
if os.environ.get('N1_RESOLVED_ENV'):
    pins.update(dict(line.split('=', 1) for line in
                     Path(os.environ['N1_RESOLVED_ENV']).read_text().splitlines()
                     if line and not line.startswith('#')))
assert root != Path('/') and boot != Path('/')
assert (root / 'etc/config/homeproxy').is_file()
assert (boot / 'dtb/amlogic/meson-gxl-s905d-phicomm-n1.dtb').is_file()
(root / 'etc/n1-build/upgrade-abi').write_text('1\n')

def copy(src, target, executable=False):
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.is_symlink():
        target.unlink()
    shutil.copy2(src, target)
    if executable:
        target.chmod(0o755)
    os.chown(target, 0, 0)

# Copy only N1 maintenance and IRQ helpers.
for src, dst in {
    'openwrt-install-amlogic': 'usr/sbin/openwrt-install-amlogic',
    'openwrt-backup': 'usr/sbin/openwrt-backup',
    'balethirq.pl': 'usr/sbin/balethirq.pl',
}.items():
    copy(packit / 'files' / src, root / dst, True)
# N1 eth0 has no TCP segmentation offload. Keep IRQ/RPS and supported features.
irq_helper = root / 'usr/sbin/balethirq.pl'
irq_text = irq_helper.read_text()
# Keep the upstream IRQ masks, but honor LuCI's per-queue flow setting.
rfs = 'my $value = 32768;'
assert irq_text.count(rfs) == 1, 'Unknown Flippy RFS policy'
irq_text = irq_text.replace(rfs, 'my $value = exists $ENV{N1_RFS_FLOWS} ? 0 + $ENV{N1_RFS_FLOWS} : 32768;')
offload_loop = 'for my $offload (@offloads) {'
assert irq_text.count(offload_loop) == 1, 'Unknown Flippy offload loop'
irq_helper.write_text(irq_text.replace(offload_loop, offload_loop +
    '\n            next if ($eth eq "eth0" && $offload eq "tcp-segmentation-offload");'))
subprocess.run([sys.executable, str(project / 'scripts/clean-backup.py'),
                str(root / 'usr/sbin/openwrt-backup')], check=True)
copy(packit / 'files/s905d/balance_irq' , root / 'etc/balance_irq')
copy(project / 'files/common/sbin/firstboot', root / 'sbin/firstboot', True)
# Adapt installation before the factory archives are created.
subprocess.run([sys.executable, str(project / 'scripts/clean-installer.py'),
                str(root / 'usr/sbin/openwrt-install-amlogic')], check=True)

# Use the same image-header decision as upstream, not a kernel-version guess.
boot_header = (boot / 'zImage').read_bytes()[8:12]
k510 = 0 if boot_header == bytes.fromhex('00000801') else 1
# The installer uses the upstream N1 model ID.
model = '11:Phicomm N1:s905d:meson-gxl-s905d-phicomm-n1.dtb:u-boot-n1.bin:NA:/lib/u-boot/u-boot-2015-phicomm-n1.bin:4C,2GB,1Gb\n'
(root / 'etc/model_database.txt').write_text(model)
(root / 'etc/flippy-openwrt-release').write_text(
    "PLATFORM='amlogic'\nSOC='s905d'\nBOARD='n1'\n"
    f"KERNEL_VERSION='{pins['KERNEL_RELEASE']}'\nK510='{k510}'\nKERNEL_TAGS='{pins['KERNEL_TAG']}'\n"
    "KERNEL_BRANCHES='mainline:all:>=:5.4'\nUBOOT_OVERLOAD='u-boot-n1.bin'\n")
assert uuid in (root / 'etc/fstab').read_text()
assert uuid in (boot / 'uEnv.txt').read_text()
# USB and eMMC boot scripts both load FDT from uEnv.txt. Keep only that
# reviewed N1 tree before the factory boot archive and checksums are made.
dtb_dir = boot / 'dtb'
n1_dtb = dtb_dir / 'amlogic/meson-gxl-s905d-phicomm-n1.dtb'
assert not dtb_dir.is_symlink() and not n1_dtb.parent.is_symlink()
assert n1_dtb.is_file() and not n1_dtb.is_symlink()
env_file = boot / 'uEnv.txt'
env_text = env_file.read_text()
assert re.findall(r'^FDT=(\S+)$', env_text, re.M) == [
    '/dtb/amlogic/meson-gxl-s905d-phicomm-n1.dtb'
], 'Unknown N1 device-tree selection'
for entry in sorted(dtb_dir.rglob('*'), key=lambda p: len(p.parts), reverse=True):
    if entry in (n1_dtb, n1_dtb.parent):
        continue
    if entry.is_symlink() or entry.is_file():
        entry.unlink()
    else:
        entry.rmdir()
env_file.write_text('\n'.join(line for line in env_text.splitlines()
                              if not line.lstrip().startswith('#')) + '\n')
# Keep only N1 overloads on BOOT and the reviewed vendor candidate in /lib/u-boot.
for f in boot.glob('u-boot-*.bin'):
    if f.name != 'u-boot-n1.bin':
        f.unlink()
if k510 == 1:
    assert (boot / 'u-boot.ext').read_bytes() == (boot / 'u-boot-n1.bin').read_bytes()
else:
    assert not (boot / 'u-boot.ext').exists(), 'Unexpected overload for direct-boot image'
assert hashlib.sha256((boot / 'u-boot-n1.bin').read_bytes()).hexdigest() == '5094d8144688c5fc20424497afb11b04187c9efdf8adf95cd2a9fbbd951b8cfc'
assert hashlib.sha256((root / 'lib/u-boot/u-boot-2015-phicomm-n1.bin').read_bytes()).hexdigest() == 'e8a5d40e7bf76e3f5fcbdfc7f6e65ff1a57b302bcf174a116a2cb9322d88bef9'

# Use the same steering hook at startup and network reload.
for name in ['etc/rc.local', 'etc/rc.local.orig']:
    rc = root / name
    if not rc.is_file():
        continue
    s = rc.read_text()
    assert s.count('exit 0') == 1, f'Unknown rc.local layout: {name}'
    tail = '''/usr/libexec/n1/network-sync.sh
/usr/libexec/platform/packet-steering.sh >/dev/null 2>&1
'''
    rc.write_text(s.replace('exit 0', tail + 'exit 0'))
(root / 'etc/n1-build/transaction-abi').write_text('1\n')
rcd = root / 'etc/rc.d'
rcd.mkdir(exist_ok=True)
confirm = rcd / 'S99n1-boot-confirm'
confirm.unlink(missing_ok=True)
confirm.symlink_to('../init.d/n1-boot-confirm')
for name in ['S18n1-hardware', 'K89n1-hardware']:
    f = rcd / name
    f.unlink(missing_ok=True)
    f.symlink_to('../init.d/n1-hardware')

# r11/r12 restore service states in a chroot with /var pointing to an empty
# /tmp. Initialize the lock directory only for offline enable/disable.
rc_common = root / 'etc/rc.common'
rc_text = rc_common.read_text()
action_line = 'action=${2:-help}\nshift 2\n'
assert rc_text.count(action_line) == 1, 'Unknown rc.common action dispatch'
rc_common.write_text(rc_text.replace(action_line, action_line + '''
if [ "${IPKG_INSTROOT:-}" = / ]; then
	# Legacy N1 keep upgrades run the target rc.common inside a chroot.
	# Their S-only service list always reports umount as disabled.
	if [ "${N1_SERVICE_STATE:-}" != 2 ] && [ "$initscript" = /etc/init.d/umount ] &&
	   [ "$action" = disable ] && [ -d /.snapshots/etc-000 ] &&
	   [ -L /etc/rc.d/K90umount ]; then
		exit 0
	fi
	case "$action" in
		enable|disable) mkdir -p /var/lock || exit 1 ;;
	esac
fi
''', 1))
subprocess.run(['sh', '-n', str(rc_common)], check=True)

# Use the project's configuration list rather than upstream multi-app defaults.
copy(project / 'files/common/etc/amlogic_backup_list.conf',
     root / 'etc/amlogic_backup_list.conf')

# Translate only project messages after the pinned installer and backup edits.
subprocess.run([sys.executable, str(project / 'scripts/cli_i18n.py'), str(root)], check=True)

# All original presentation and LuCI sensor code must remain byte-for-byte unchanged.
restored = {}
for name in ['etc/banner', 'etc/profile', 'etc/passwd', 'usr/libexec/login.sh',
             'sbin/cpuinfo', 'usr/share/rpcd/ucode/luci',
             'www/luci-static/resources/view/status/include/10_system.js']:
    assert (root / name).read_bytes() == (original / name).read_bytes(), f'Original file changed: {name}'
    restored[name] = hashlib.sha256((root / name).read_bytes()).hexdigest()
assert not (root / 'etc/profile.d/30-sysinfo.sh').exists()
assert not (root / 'etc/config/turboacc').exists()
assert not (root / 'etc/docker/daemon.json').exists()
assert 'docker' not in (root / 'etc/first_run.sh').read_text().lower()
# Initial reset state uses an empty distro root password. Runtime passwords are never logged.
assert (root / 'etc/shadow').read_text().splitlines()[0].split(':')[1] == ''
report = {'distribution_files_sha256': restored, 'packager': 'unifreq/openwrt_packit',
          'install_model_id': 11, 'installer_optional_app_setup': False,
          'install_default': 'factory system and boot files; preserve existing eMMC bootloader',
          'factory_install': True, 'runtime_tested': False}
(root / 'etc/n1-build/native-audit.json').write_text(json.dumps(report, indent=2) + '\n')
(project / 'dist/native-audit.json').write_text(json.dumps(report, indent=2) + '\n')
# Record only hashes and source identifiers; no private credentials.
for command in ['openwrt-install-amlogic', 'openwrt-backup']:
    subprocess.run(['bash', '-n', str(root / 'usr/sbin' / command)], check=True)
print('N1-only maintenance, stock presentation and clean boot expansion finalized.')
