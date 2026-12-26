#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
# SPDX-FileCopyrightText: 2026 SpadesV
"""Validate real installed files, proxy contract and runtime maintenance tools."""
import hashlib
import json
import os
import re
import shlex
import sys
from ipaddress import IPv4Address
from pathlib import Path

from check_carbon_updater import check_carbon_updater
from network_deps import check_defaults
from build_metadata import read_settings

if not __debug__:
    raise RuntimeError("Rootfs verification requires Python assertions")

root = Path(sys.argv[1]).absolute()
report = Path(sys.argv[2])
settings = read_settings(root / 'etc/n1-build/build.env')
assert settings['N1_SYSTEM'] == 'immortalwrt'
assert settings['DISTRIBUTION'] == 'ImmortalWrt'
IPv4Address(settings['N1_DEFAULT_LAN_IP'])
release = {}
for line in (root / 'etc/openwrt_release').read_text().splitlines():
    if line.startswith(('DISTRIB_ID=', 'DISTRIB_RELEASE=')):
        key, value = line.split('=', 1)
        release[key] = shlex.split(value)[0]
assert release['DISTRIB_ID'] == 'ImmortalWrt'
assert release['DISTRIB_RELEASE'] == settings['FIRMWARE_VERSION']
required = [
    'usr/bin/sing-box', 'etc/init.d/homeproxy', 'etc/config/homeproxy',
    'usr/libexec/n1/proxy-preset.sh', 'usr/libexec/n1/network-sync.sh',
    'etc/hotplug.d/iface/95-n1-network', 'etc/uci-defaults/zz-spadesv-n1',
    'usr/bin/n1-diagnose', 'www/cgi-bin/luci',
    'usr/share/luci/menu.d/luci-app-homeproxy.json',
    'etc/sysctl.d/99-n1-bypass.conf', 'usr/libexec/platform/packet-steering.sh',
    'etc/modules.d/nft-offload', 'www/luci-static/carbon/carbon.css',
    'www/luci-static/carbon/carbon.js',
    'usr/share/ucode/luci/template/themes/carbon/header.ut',
    'usr/share/ucode/luci/template/themes/carbon/footer.ut',
    'usr/share/luci/menu.d/luci-theme-carbon.json',
    'usr/share/rpcd/acl.d/luci-theme-carbon.json',
    'usr/share/rpcd/acl.d/luci-theme-carbon-update.json',
    'www/luci-static/resources/view/system/carbon-update.js',
    'usr/libexec/rpcd/luci.carbon_update',
    'usr/share/carbon/version', 'usr/share/carbon/keys/carbon-apk.pem',
    'lib/upgrade/keep.d/luci-theme-carbon',
    'usr/bin/ttyd', 'usr/share/luci/menu.d/luci-app-ttyd.json',
    'www/luci-static/resources/view/ttyd/term.js', 'bin/coremark', 'etc/coremark.sh',
    'sbin/cpuinfo', 'usr/share/rpcd/ucode/luci',
    'www/luci-static/resources/view/status/include/10_system.js',
    'usr/share/ucode/luci/template/header.ut',
    'usr/lib/lua/luci/i18n/n1.zh-cn.lmo',
    'etc/init.d/n1-hardware', 'usr/sbin/n1-install', 'usr/sbin/emmc',
    'usr/share/luci/menu.d/n1-poweroff.json', 'usr/share/rpcd/acl.d/n1-poweroff.json',
    'www/luci-static/resources/view/system/n1-poweroff.js',
    'usr/libexec/n1/upgrade', 'usr/libexec/n1/poweroff',
    'usr/libexec/n1/packages.sh',
    'usr/libexec/n1/mounts.sh', 'etc/hotplug.d/block/10-mount',
    'etc/n1-build/identity.json', 'usr/share/n1/NOTICE',
    'etc/n1-build/apk-keys.sha256',
    'usr/libexec/n1/backup', 'www/luci-static/resources/n1/upgrade.js',
    'www/luci-static/resources/view/system/flash.js', 'www/luci-static/resources/ui.js',
]
for name in required:
    assert (root / name).is_file(), f'Missing: {name}'
identity = json.loads((root / 'etc/n1-build/identity.json').read_text())
assert identity['project'] == 'spadesv/N1-ImmortalWrt'
assert identity['maintainer'] == 'SpadesV' and identity['config_abi'] == 1
# This is a dedicated single-NIC bypass-router image. Reject optional
# application residues rather than silently shipping or starting them.
for name in [
    'usr/share/luci/menu.d/luci-app-amlogic.json',
    'usr/sbin/openwrt-update-amlogic', 'usr/sbin/openwrt-ddbr',
    'usr/sbin/pppd',
    'etc/docker', 'etc/config/dockerd', 'etc/init.d/dockerd',
    'usr/bin/docker', 'usr/bin/dockerd',
    'etc/AdGuardHome.yaml', 'opt/AdGuardHome',
    'etc/config/turboacc',
    'www/luci-static/argon', 'etc/config/argon',
    'usr/share/luci/menu.d/luci-app-argon-config.json',
]:
    assert not (root / name).exists(), f'Unexpected optional component: {name}'
first_run = root / 'etc/first_run.sh'
if first_run.is_file():
    assert 'docker' not in first_run.read_text(errors='replace').lower()
    assert 'adguard' not in first_run.read_text(errors='replace').lower()
# One stock LuCI menu; all three actions use the N1 maintenance backend.
revision = (root / 'etc/n1-build/build-revision').read_text().strip().replace(' · ', '-')
header = (root / 'usr/share/ucode/luci/template/header.ut').read_text()
assert re.search(r'/luci\.js\?v=[^"\n]+-n1-' + re.escape(revision) + r'">', header), \
    'LuCI resource version must include this firmware build'
upgrade_path = 'www/luci-static/resources/n1/upgrade.js'
project = Path(__file__).resolve().parents[1]
assert (root / upgrade_path).read_bytes() == (project / 'files/common' / upgrade_path).read_bytes(), \
    'The packaged upgrade view must match the project source'
native_flash = (root / 'www/luci-static/resources/view/system/flash.js').read_text()
assert "L.bind(n1Upgrade.handleUpload, n1Upgrade)" in native_flash
assert 'uploadFile(path, progressStatusNode, showError = true)' in (
    root / 'www/luci-static/resources/ui.js').read_text()
assert "/usr/libexec/n1/backup" in native_flash
assert "/sbin/sysupgrade" not in native_flash
menu = json.loads((root / 'usr/share/luci/menu.d/luci-mod-system.json').read_text())
assert menu['admin/system/flash']['action']['path'] == 'system/flash'
carbon_menu = json.loads((root / 'usr/share/luci/menu.d/luci-theme-carbon.json').read_text())
power_acl = json.loads((root / 'usr/share/rpcd/acl.d/n1-poweroff.json').read_text())
assert power_acl['n1-poweroff']['write']['file'] == {'/usr/libexec/n1/poweroff': ['exec']}
power_menu = json.loads((root / 'usr/share/luci/menu.d/n1-poweroff.json').read_text())
assert (carbon_menu['admin/system/carbon-update']['order'] <
        menu['admin/system/reboot']['order'] <
        power_menu['admin/system/n1-poweroff']['order']), 'Theme/reboot/shutdown order changed'
for extra in ['usr/share/luci/menu.d/n1-upgrade.json',
              'usr/share/rpcd/acl.d/n1-upgrade.json',
              'www/luci-static/resources/view/system/n1-upgrade.js']:
    assert not (root / extra).exists(), f'Unexpected duplicate upgrade entry: {extra}'
acl = json.loads((root / 'usr/share/rpcd/acl.d/luci-mod-system.json').read_text())
grants = acl['luci-mod-system-flash']['write']['file']
assert '/usr/libexec/n1/upgrade' in grants and '/usr/libexec/n1/backup' in grants
assert not any(k.startswith('/sbin/sysupgrade') for k in grants)
assert {'nf_flow_table_inet', 'nft_flow_offload'} <= set(
    (root / 'etc/modules.d/nft-offload').read_text().split())
preset = (root / 'etc/uci-defaults/zz-spadesv-n1').read_text()
for option, value in [('flow_offloading', '0'), ('flow_offloading_hw', '0')]:
    assert f"set firewall.@defaults[0].{option}='{value}'" in preset

# Resolve absolute target symlinks against the image, never against the host /.
def target_file(path):
    pending = list(path.relative_to(root).parts)
    current, links = root, 0
    while pending:
        part = pending.pop(0)
        if part in ('', '.'):
            continue
        if part == '..':
            if current != root:
                current = current.parent
            continue
        current = current / part
        if current.is_symlink():
            links += 1
            assert links <= 40, 'Symlink loop'
            target = Path(os.readlink(current))
            current = root if target.is_absolute() else current.parent
            pending = [p for p in target.parts if p != '/'] + pending
    return current if current.is_file() else None

commands = ['btrfs', 'mkfs.btrfs', 'mkfs.fat', 'mkfs.ext4', 'fatlabel', 'chattr',
            'pv', 'uuidgen', 'fdisk', 'parted', 'blkid', 'lsblk', 'losetup',
            'ipcalc.sh', 'realpath', 'mountpoint', 'mount', 'umount', 'tar', 'gzip', 'md5sum', 'sha256sum',
            'iperf3', 'mtr', 'jsonfilter', 'stat', 'od', 'flock', 'awk', 'grep', 'sed', 'find', 'xargs',
            'dd', 'sync', 'bash', 'curl', 'poweroff', 'chroot', 'cmp', 'readlink', 'basename',
            'du', 'getfattr', 'setfattr', 'mktemp', 'ln', 'cp', 'mv', 'rmdir', 'chown', 'chmod']
runtime_tools = {}
for command in commands:
    candidates = [target_file(root / folder / command)
                  for folder in ('bin', 'sbin', 'usr/bin', 'usr/sbin')]
    found = next((p for p in candidates if p and p.stat().st_mode & 0o111), None)
    assert found, f'Missing runtime executable: {command}'
    runtime_tools[command] = str(found.relative_to(root))
assert any(target_file(root / folder / 'libz.so.1') for folder in ('lib', 'usr/lib')), \
    'zlib required by bundled module tools'
world = (root / 'etc/apk/world').read_text().splitlines()
check_defaults(root)
# These packages must survive removal of either bundled proxy package.
kernel_requests = {'kmod-inet-diag', 'kmod-nft-tproxy', 'kmod-tun',
                   'kmod-nft-socket', 'kmod-dummy', 'kmod-nft-queue'}
missing = kernel_requests - {re.split(r'[=<>~@]', line, 1)[0] for line in world}
assert not missing, f'Missing direct APK requirements: {sorted(missing)}'
carbon_version = settings['CARBON_PACKAGE_VERSION']
# APK can store a locally installed, signed APK as a checksum world constraint
# (name><Q1...). That is not a version pin: Carbon's original updater uses
# "apk add <new-local-apk>", which replaces the checksum constraint.
carbon_world = [line for line in world if line.startswith('luci-theme-carbon')]
assert len(carbon_world) == 1, 'Carbon must have exactly one world requirement'
assert (carbon_world[0] == 'luci-theme-carbon' or
        re.fullmatch(r'luci-theme-carbon><Q1[A-Za-z0-9+/]+={0,2}', carbon_world[0])), \
    'Unexpected Carbon world constraint (version pin or invalid checksum)'
assert not any(line.startswith(('luci-theme-argon', 'luci-app-argon-config',
                                'luci-i18n-argon-config-zh-cn')) for line in world)
assert (root / 'usr/share/carbon/version').read_text().strip() == carbon_version
key_path = root / 'usr/share/carbon/keys/carbon-apk.pem'
assert hashlib.sha256(key_path.read_bytes()).hexdigest() == settings['CARBON_KEY_SHA256']
assert not (root / 'etc/apk/keys/carbon-apk.pem').exists(), 'Carbon does not need global APK trust'
updater = (root / 'usr/libexec/rpcd/luci.carbon_update').read_text()
check_carbon_updater(updater, key_path.parent)
assert "set luci.main.mediaurlbase='/luci-static/carbon'" in preset
assert 'hostname:string:ImmortalWrt'  in (root / 'etc/init.d/system').read_text()
# IRQ helper still needs Perl; do not remove dependencies merely because SSH is simplified.
for module in ['strict.pm', 'utf8.pm', 'Time/HiRes.pm', 'XSLoader.pm']:
    assert list((root / 'usr/lib/perl5').glob('**/' + module)), module
contract = '\n'.join(p.read_text(errors='replace')
                     for folder in ['etc/homeproxy', 'www/luci-static/resources/view/homeproxy']
                     for p in (root / folder).rglob('*') if p.is_file())
for option in ['lan_proxy_mode', 'listen_interfaces', 'except_listed',
               'redirect_tproxy', 'routing_port', 'china_dns_server']:
    assert option in contract, f'HomeProxy contract changed: {option}'
core = (root / 'usr/bin/sing-box').read_bytes()
assert core[:4] == b'\x7fELF' and int.from_bytes(core[18:20], 'little') == 183
# Verify the native LuCI path separately from the optional SSH presentation.
rpc = (root / 'usr/share/rpcd/ucode/luci').read_text()
status = (root / 'www/luci-static/resources/view/status/include/10_system.js').read_text()
cpuinfo = (root / 'sbin/cpuinfo').read_text()
assert 'getCPUInfo' in rpc and '/sbin/cpuinfo' in rpc and 'getCPUInfo' in status
assert '/sys/devices/system/cpu/cpufreq' in cpuinfo
assert '/sys/class/thermal' in cpuinfo and 'thermal_zone0/temp' in cpuinfo
assert 'cpustat' not in rpc and '30-sysinfo' not in rpc
for feed in [*(root / 'etc/apk').rglob('*.list'), *(root / 'etc/apk').rglob('*.conf')]:
    assert not any(l and not l.startswith('#') and '/kmods/' in l
                   for l in feed.read_text(errors='replace').splitlines())
# These checks also run after platform packing, before publication.
audit = root / 'etc/n1-build/native-audit.json'
if audit.is_file():
    native = json.loads(audit.read_text())
    for name, digest in native['distribution_files_sha256'].items():
        assert hashlib.sha256((root / name).read_bytes()).hexdigest() == digest, name
    assert not (root / 'etc/profile.d/30-sysinfo.sh').exists()
    assert (root / 'etc/model_database.txt').read_text().count('\n') == 1
result = {'status': 'static-checks-passed', 'system': 'immortalwrt',
          'required_files': required, 'runtime_tools': runtime_tools,
          'luci_sensor_path': 'native rpcd -> autocore /sbin/cpuinfo -> sysfs',
          'runtime_tested': False}
report.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n')
print(json.dumps(result, ensure_ascii=False))
