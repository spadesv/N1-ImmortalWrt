#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
# SPDX-FileCopyrightText: 2026 SpadesV
"""Build and verify factory archives using ordinary temporary files."""
import hashlib
import json
import os
import runpy
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path
project=Path(__file__).resolve().parents[1]
with tempfile.TemporaryDirectory() as tmp:
    root=Path(tmp)/'root';boot=Path(tmp)/'boot';root.mkdir();boot.mkdir()
    # Match Flippy's trimmed rootfs, where an unused /opt is absent.
    for name in ['root','etc','bin','sbin','lib','usr','www']:(root/name).mkdir()
    (root/'etc/rc.d').mkdir()
    (root/'etc/config').mkdir()
    (root/'etc/fstab').write_text('UUID=test / btrfs compress=zstd:1 0 1\n')
    (root/'etc/config/fstab').write_text("config mount\n option target '/rom'\n option options 'compress=zstd:1'\n")
    (boot/'uEnv.txt').write_text('APPEND=root=UUID=test rootflags=compress=zstd:1\n')
    shutdown = root/'etc/rc.d/K90umount'
    shutdown.symlink_to('../init.d/umount')
    luci = ['www/luci-static/resources/n1/'+name+'_1234567890abcdef.js' for name in ('upload','upgrade')]
    luci += ['www/luci-static/resources/view/status/include/11_n1_1234567890abcdef.js',
             'www/luci-static/resources/view/status/include/10_system.js',
             'www/luci-static/resources/view/system/n1_flash_1234567890abcdef.js',
             'www/luci-static/resources/view/system/n1-poweroff.js','etc/n1-build/luci-upstream.json']
    luci += ['usr/share/luci/menu.d/'+x+'.json' for x in ('luci-mod-system','zz-n1-system','n1-poweroff')]
    luci += ['usr/share/rpcd/acl.d/'+x+'.json' for x in ('luci-mod-system','n1-flash','n1-poweroff')]
    stock = runpy.run_path(str(project/'scripts/luci_assets.py'))['STOCK']
    inputs = [name for paths in stock.values() for name in paths]
    files=[*inputs,*luci,'etc/init.d/umount', 'etc/apk/world', 'etc/n1-build/build.env', 'etc/uci-defaults/zz-spadesv-n1',
           'etc/rc.common', 'etc/rc.local.orig',
           'usr/bin/sing-box','usr/sbin/emmc','usr/sbin/n1-install','sbin/firstboot',
           'etc/init.d/n1-hardware','usr/libexec/n1/network-sync.sh','lib/modules/test/kernel/example.ko',
           'usr/libexec/n1/upgrade','usr/libexec/n1/backup','usr/libexec/n1/packages.sh',
           'etc/n1-build/transaction-abi','etc/init.d/n1-boot-confirm','usr/libexec/n1/boot-confirm',
           *['usr/libexec/n1/'+x+'.sh' for x in 'boot-slots transaction engine factory-store runtime-confirm device-writer root-populate upgrade-device'.split()],
           'usr/libexec/n1/mounts.sh','usr/libexec/n1/install-checks.sh','etc/hotplug.d/block/10-mount',
           'usr/share/ucode/luci/template/header.ut','usr/lib/lua/luci/i18n/n1.zh-cn.lmo',
           'www/luci-static/resources/ui.js',
           'www/luci-static/resources/view/system/flash.js','etc/n1-build/identity.json','etc/n1-build/upgrade-abi',
           'etc/n1-build/source-commit','etc/n1-build/apk-keys.sha256','usr/share/n1/NOTICE']
    for name in files:
        p=root/name;p.parent.mkdir(parents=True,exist_ok=True);p.write_bytes(b'factory fixture')
    (root/'etc/shadow').write_text('root::0:0:99999:7:::\n')
    audit = runpy.run_path(str(project/'scripts/rootfs_attributes.py'))['audit']
    original = Path(tmp)/'original.tar.gz'
    report = Path(tmp)/'attributes.json'
    with tarfile.open(original, 'w:gz') as archive:
        for name in ('etc/shadow','etc/rc.common','etc/init.d/umount',
                     'usr/libexec/n1/upgrade','usr/libexec/n1/backup'):
            archive.add(root/name, arcname='./'+name)
        member = tarfile.TarInfo('./usr/bin/special')
        member.uid = 37
        member.pax_headers = {'SCHILY.xattr.security.capability': 'private',
                              'SCHILY.acl.access': 'private'}
        archive.addfile(member)
    audit(original, root, report)
    special = json.loads(report.read_text())['special_entries'][-1]
    assert special['uid'] == 37 and len(special['attributes']) == 2
    assert 'private' not in report.read_text()
    old = (root/'etc/shadow').stat().st_mode & 0o7777
    (root/'etc/shadow').chmod(old ^ 0o040)
    try:
        audit(original, root, report)
    except ValueError as error:
        assert 'etc/shadow' in str(error)
    else:
        raise AssertionError('Changed permissions went unnoticed')
    (root/'etc/shadow').chmod(old)
    # Exercise both built-ins and loadable modules using the image verifier below.
    (boot/'config-test').write_text(
        'CONFIG_NETFILTER_NETLINK=y\nCONFIG_NETFILTER_NETLINK_QUEUE=y\nCONFIG_NFT_QUEUE=y\n'
        'CONFIG_NFT_SOCKET=m\nCONFIG_NF_SOCKET_IPV4=m\nCONFIG_NF_SOCKET_IPV6=m\n'
        'CONFIG_NFT_TPROXY=y\nCONFIG_NF_TPROXY_IPV4=y\nCONFIG_NF_TPROXY_IPV6=y\n'
        'CONFIG_TUN=y\nCONFIG_DUMMY=m\n')
    modules = root/'lib/modules/test/kernel'
    for module in ('drivers/net/dummy', 'net/netfilter/nft_socket',
                   'drivers/net/wireguard/wireguard', 'net/sched/cls_bpf', 'net/bridge/br_netfilter',
                   'net/ipv4/netfilter/nf_socket_ipv4', 'net/ipv6/netfilter/nf_socket_ipv6'):
        path = modules/(module + '.ko')
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'vermagic=test SMP')
    load = root/'etc/modules.d'
    load.mkdir()
    (load/'nfnetlink-queue').write_text('nfnetlink_queue\n')
    (load/'nft-queue').write_text('nft_queue\n')
    (load/'nf-socket').write_text('nf_socket_ipv4\nnf_socket_ipv6\n')
    (load/'nft-socket').write_text('nft_socket\n')
    (load/'34-dummy').write_text('dummy\n')
    build = (project/'scripts/build-rootfs.sh').read_text()
    setup = build[build.index('dummy="$tree/'):].split('\n\n', 1)[0]
    subprocess.run(['bash', '-euc', setup], env={**os.environ, 'tree': str(root)}, check=True)
    assert (load/'34-dummy').read_text() == 'dummy numdummies=0\n'
    for name in ['etc/dropbear/dropbear_ed25519_host_key','etc/uhttpd.key','etc/urandom.seed']:
        p=root/name;p.parent.mkdir(parents=True,exist_ok=True);p.write_bytes(b'must not be inherited')
    for name in ['zImage','uInitrd','dtb/amlogic/meson-gxl-s905d-phicomm-n1.dtb']:
        p=boot/name;p.parent.mkdir(parents=True,exist_ok=True);p.write_bytes(b'\0'*8+bytes.fromhex('00000801'))
    # Model the root-owned target filesystem on an unprivileged test runner.
    subprocess.run(['bash', project/'scripts/create-factory.sh', root, boot], check=True,
                   env={**os.environ, 'TAR_OPTIONS': '--owner=0 --group=0'}, stdout=subprocess.DEVNULL)
    factory=root/'.factory'
    assert (factory/'boot-mode').read_text().strip()=='0'
    with tarfile.open(factory/'rootfs.tar.gz') as archive:
        names=archive.getnames()
        assert 'usr/bin/sing-box' in names
        assert 'opt' in names and (root/'opt').is_dir()
        assert 'etc/uhttpd.key' not in names
        assert not any(n.startswith('.factory') for n in names)
    subprocess.run(['sha256sum','-c','SHA256SUMS'],cwd=factory,check=True,stdout=subprocess.DEVNULL)
    system_paths = {line.split('  ', 1)[1] for line in (factory/'system-files.sha256').read_text().splitlines()}
    assert {'usr/share/ucode/luci/template/header.ut', 'usr/lib/lua/luci/i18n/n1.zh-cn.lmo',
            *luci} <= system_paths
    verify = (project/'scripts/verify-image.sh').read_text().split("<<'PYFACTORY'\n", 1)[1].split('\nPYFACTORY', 1)[0]
    audit = Path(tmp) / 'kernel-audit.json'
    digest = hashlib.sha256(b'vermagic=test SMP').hexdigest()
    boot_hashes = {str(p.relative_to(boot)): hashlib.sha256(p.read_bytes()).hexdigest()
                   for p in boot.rglob('*') if p.is_file() and p.name != 'uEnv.txt'}
    audit.write_text(json.dumps({'kernel': 'test', 'boot_sha256': boot_hashes,
                                'core': {'module_sha256': {'dummy.ko': digest}}, 'network': {
        'wireguard': {'issues': [], 'module_sha256': {'wireguard.ko': digest}},
        'docker': {'issues': [], 'module_sha256': {'br_netfilter.ko': digest}},
        'dae': {'issues': [], 'module_sha256': {'cls_bpf.ko': digest}},
    }}))
    command = [sys.executable, '-c', verify, factory/'rootfs.tar.gz', factory/'boot.tar.gz', boot, root, 'test', audit, project/'scripts']
    subprocess.run(command, check=True)
    for name in (luci[0], 'usr/share/rpcd/acl.d/n1-flash.json', 'usr/share/luci/menu.d/zz-n1-system.json'):
        saved = (root/name).read_bytes()
        (root/name).write_bytes(b'changed after packaging')
        rejected = subprocess.run(command, capture_output=True, text=True)
        assert rejected.returncode and name in rejected.stderr
        (root/name).write_bytes(saved)
    for file in (root/'etc/fstab', root/'etc/config/fstab', boot/'uEnv.txt'):
        saved = file.read_text()
        file.write_text(saved.replace('zstd:1', 'zstd:6'))
        rejected = subprocess.run(command, capture_output=True, text=True)
        assert rejected.returncode and file.name in rejected.stderr
        file.write_text(saved)
    for name in ('zImage', 'uInitrd', 'dtb/amlogic/meson-gxl-s905d-phicomm-n1.dtb'):
        original = (boot/name).read_bytes()
        (boot/name).write_bytes(b'wrong upstream boot file')
        rejected = subprocess.run(command, capture_output=True, text=True)
        assert rejected.returncode and name in rejected.stderr
        (boot/name).write_bytes(original)
    shutdown.unlink()
    assert subprocess.run(command, capture_output=True).returncode != 0
    shutdown.symlink_to('../init.d/umount')
    for path, invalid in [(modules/'drivers/net/dummy.ko', b'vermagic=wrong SMP'),
                          (modules/'net/netfilter/nft_socket.ko', b'vermagic=test SMP changed'),
                          (modules/'net/bridge/br_netfilter.ko', b'corrupt'),
                          (modules/'drivers/net/wireguard/wireguard.ko', b'vermagic=test SMP bad'),
                          (modules/'net/sched/cls_bpf.ko', b'vermagic=test SMP bad'),
                          (load/'34-dummy', b'dummy\n')]:
        original = path.read_bytes()
        path.write_bytes(invalid)
        rejected = subprocess.run(command, capture_output=True, text=True)
        assert rejected.returncode and str(path.relative_to(root)) in rejected.stderr, rejected.stderr
        path.write_bytes(original)
    (factory/'boot.tar.gz').write_bytes(b'corrupt')
    r=subprocess.run(['sha256sum','-c','SHA256SUMS'],cwd=factory,capture_output=True)
    assert r.returncode!=0
print('Factory generation, identity exclusion, boot mode, proxy modules and corruption checks passed.')
