#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
# SPDX-FileCopyrightText: 2026 SpadesV
"""Exercise backup and recovery failures in temporary directories only."""
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import io
import tarfile
from pathlib import Path
project=Path(__file__).resolve().parents[1]
packit=Path(sys.argv[1]).resolve()
with tempfile.TemporaryDirectory() as tmp:
    base=Path(tmp); tools=base/'tools'; tools.mkdir()
    def tool(name,content):
        p=tools/name; p.write_text(content);p.chmod(0o755)
    tool('sync','#!/bin/sh\nexit 0\n')
    tool('sleep','#!/bin/sh\nexit 0\n')
    tool('reboot','#!/bin/sh\necho reboot > "$REBOOT_PROOF"\n')
    tool('id','#!/bin/sh\necho 0\n')
    env={**os.environ,'PATH':str(tools)+':'+os.environ['PATH'],'REBOOT_PROOF':str(base/'reboot')}
    tool('upgrade', '#!/bin/sh\necho "$*" >>"$REBOOT_PROOF"\nif [ "$1" = status ]; then echo done; fi\n')
    recovery=(project/'files/common/sbin/firstboot').read_text().replace('/usr/libexec/n1/upgrade',str(tools/'upgrade'))
    for answer in ('', 'no', 'yes'):
        r=subprocess.run(['bash','-c',recovery],input=answer+'\n',text=True,capture_output=True,env=env)
        if answer == 'yes':
            assert r.returncode == 0 and (base/'reboot').read_text() == 'reset yes\nstatus\n'
            (base/'reboot').unlink()
        else:
            assert r.returncode and not (base/'reboot').exists()
    source=base/'backup-script';shutil.copyfile(packit/'files/openwrt-backup',source)
    subprocess.run(['python3',str(project/'scripts/clean-backup.py'),str(source)],check=True)
    subprocess.run(['bash','-n',str(source)],check=True)
    s=source.read_text();a=s.index('backup() {');b=s.index('\nrestore() {',a)
    assert 'ZSTD_LEVEL=1' in s and "option options 'compress=zstd:${ZSTD_LEVEL}'" in s
    block=s[a:b].replace('cd /','cd "$LIVE"')
    live=base/'live';live.mkdir();(live/'settings').write_text('configuration')
    block=block.replace('/usr/libexec/n1/backup',str(tools/'discover'))
    discovery=(project/'files/common/usr/libexec/n1/backup').read_text()
    discovery=discovery.replace('cd / ||', 'cd "$LIVE" ||').replace('read_rules /etc/', 'read_rules ./etc/')
    tool('discover', discovery)
    tool('sysupgrade', '#!/bin/sh\n[ "$1" = -l ] || exit 1\necho /etc/passwd\n')
    (live/'etc').mkdir()
    (live/'etc/amlogic_backup_list.conf').write_text('./settings ./hardlinked ./optional-missing')

    os.link(live/'settings', live/'hardlinked')
    backup=base/'output';backup.mkdir()
    header='error_msg() { echo "$*" >&2; exit 1; };\n'
    settings={**env,'LIVE':str(live),'BACKUP_DIR':str(backup),'BACKUP_FILE':str(backup/'config.tar.gz')}
    r=subprocess.run(['bash','-c',header+block+'\nbackup'],env=settings,capture_output=True,text=True)
    assert r.returncode==0,r.stderr
    subprocess.run(['tar','-tzf',str(backup/'config.tar.gz')],check=True,stdout=subprocess.DEVNULL)
    # A generated backup contains file content, so its own restore checker
    # accepts configurations stored behind hard links.
    with tarfile.open(backup/'config.tar.gz') as archive:
        assert all(m.isfile() or m.isdir() for m in archive)

        assert archive.extractfile('./hardlinked').read()==b'configuration'
    assert not any(name in s.lower() for name in ('docker','openclash','adguardhome','transmission'))
    # A real tar failure cannot overwrite the previous valid backup.
    previous=(backup/'config.tar.gz').read_bytes()
    (live/'optional-missing').symlink_to('settings')
    r=subprocess.run(['bash','-c',header+block+'\nbackup'],env=settings,capture_output=True)
    assert r.returncode and (backup/'config.tar.gz').read_bytes()==previous
    (live/'optional-missing').unlink()
    # Only files created by this invocation may be removed, even when
    # verification or the final rename fails after a complete archive.
    unrelated = backup/'config.tar.gz.tmp.other'
    unrelated.write_text('keep')
    scratch = base/'scratch'
    scratch.mkdir()
    for name, failure in [
        ('tar', 'exit 2'),
        ('tar', '[ "$1" != tzf ] || exit 2'),
        ('mv', 'exit 2'),
    ]:
        tool(name, f'#!/bin/sh\n{failure}\nexec {shutil.which(name)} "$@"\n')
        r=subprocess.run(['bash','-c',header+block+'\nbackup'],
                         env={**settings, 'TMPDIR': str(scratch)}, capture_output=True)
        assert r.returncode and (backup/'config.tar.gz').read_bytes()==previous
        assert set(backup.iterdir()) == {backup/'config.tar.gz', unrelated}
        assert unrelated.read_text() == 'keep' and not list(scratch.iterdir())
        (tools/name).unlink()
    unrelated.unlink()
    for failure in ('exit 0', 'echo /etc/passwd; exit 1'):
        tool('sysupgrade', '#!/bin/sh\n'+failure+'\n')
        r=subprocess.run(['bash','-c',header+block+'\nbackup'],env=settings,capture_output=True)
        assert r.returncode and (backup/'config.tar.gz').read_bytes()==previous
    # Restore user settings without replacing the current root UUID or startup.
    restore=s[s.index('restore() {'):s.index('\ngen_fstab() {')]
    restore=restore.replace('        cd /', '        cd "$LIVE"')
    browser = base/'n1-config.tar.gz'
    restore=restore.replace('/tmp/n1-config.tar.gz',str(browser))
    restore=restore.replace('/tmp/upload/',str(base/'no-upload')+'/')
    restore=restore.replace('/mnt/',str(base/'no-mount')+'/')
    protected = ['etc/config/fstab','etc/rc.local','etc/n1-build/source-commit','etc/n1-build/build-revision',
                 'etc/rc.common','etc/rc.d/K90umount','boot/zImage']
    rules = base/'restore.list'
    rules.write_text('./etc/config/ ./usr/bin/old ' + ' '.join(protected))
    checker = (project/'files/common/usr/libexec/n1/backup').read_text()
    checker = checker.replace('cd / ||', 'cd "$LIVE" ||')
    checker = checker.replace('/.reserved/openwrt_config.tar.gz', str(backup/'config.tar.gz'))
    checker = checker.replace('/tmp/n1-config.tar.gz',str(browser))
    tool('backup-check', checker.replace('/etc/amlogic_backup_list.conf', str(rules)))
    restore=restore.replace('/usr/libexec/n1/backup',str(tools/'backup-check'))
    for name in protected:
        p=live/name;p.parent.mkdir(parents=True,exist_ok=True);p.write_text('new system')
    with tarfile.open(backup/'config.tar.gz','w:gz') as archive:
        for name in ['etc/config/network','usr/bin/old', *protected]:
            data=b'old settings';member=tarfile.TarInfo('./'+name);member.size=len(data)
            archive.addfile(member,io.BytesIO(data))
    runner=header+'get_root_partition_name() { echo mmcblk2p2; };\n'+restore+'\nrestore'
    r=subprocess.run(['bash','-c',runner],env=settings,capture_output=True,text=True)
    assert r.returncode==0,r.stderr
    assert '正在恢复配置…' in r.stdout and '设备即将重启。' in r.stdout
    assert (live/'etc/config/network').read_text()=='old settings'
    for name in protected:
        assert (live/name).read_text()=='new system'
    assert not (live/'usr/bin/old').exists()
    (base/'reboot').unlink()
    # LuCI receives a completed restore result before scheduling its own reboot.
    r=subprocess.run(['bash','-c',runner],env={**settings,'N1_BACKUP_NO_REBOOT':'1'},capture_output=True,text=True)
    assert r.returncode==0,r.stderr
    assert not (base/'reboot').exists()
    assert r.stdout.strip() == '配置已恢复。', r.stdout
    # A checked upload must win over an older archive found on the data partition.
    uploaded=base/'no-upload';uploaded.mkdir()
    data_partition=base/'no-mount/mmcblk2p4';data_partition.mkdir(parents=True)
    last_good=(backup/'config.tar.gz').read_bytes()
    for directory in (uploaded, data_partition):
        candidate=directory/'openwrt_config.tar.gz'
        candidate.write_bytes(b'corrupt upload')
        r=subprocess.run(['bash','-c',runner],env={**settings,'BACKUP_NAME':candidate.name},capture_output=True)
        assert r.returncode and not (base/'reboot').exists()
        assert (backup/'config.tar.gz').read_bytes()==last_good and candidate.exists()
        assert not list(backup.glob('config.tar.gz.*'))
        candidate.unlink()
    for location, value in [(uploaded,'uploaded'),(data_partition,'stale')]:
        with tarfile.open(location/'openwrt_config.tar.gz','w:gz') as archive:
            data=value.encode();member=tarfile.TarInfo('./etc/config/network');member.size=len(data)
            archive.addfile(member,io.BytesIO(data))
    # LuCI cannot fall back to either local copy. A stale confirmation must
    # fail even if the new upload would also be a perfectly valid backup.
    browser.write_bytes((uploaded/'openwrt_config.tar.gz').read_bytes())
    digest = hashlib.sha256(browser.read_bytes()).hexdigest()
    web = {**settings, 'BACKUP_NAME':browser.name, 'N1_BACKUP_NO_REBOOT':'1',
           'N1_RESTORE_SHA256':digest}
    network = live/'etc/config/network'
    for replacement in (None, (data_partition/'openwrt_config.tar.gz').read_bytes()):
        if replacement is None:
            browser.unlink()
        else:
            browser.write_bytes(replacement)
        result = subprocess.run(['bash','-c',runner],env=web,capture_output=True)
        assert result.returncode and network.read_text() == 'old settings'
        assert (backup/'config.tar.gz').read_bytes() == last_good
        assert not (base/'reboot').exists() and not list(backup.glob('config.tar.gz.*'))
    browser.write_bytes((uploaded/'openwrt_config.tar.gz').read_bytes())
    saved_rules = rules.read_text()
    rules.write_text('./etc/config/firewall')
    result = subprocess.run(['bash','-c',runner],env=web,capture_output=True)
    assert result.returncode and b'etc/config/network' in result.stderr
    assert network.read_text() == 'old settings'
    rules.write_text(saved_rules)
    result = subprocess.run(['bash','-c',runner],env=web,capture_output=True)
    assert result.returncode == 0 and network.read_text() == 'uploaded', result.stderr
    assert not browser.exists() and not (base/'reboot').exists()
    assert (uploaded/'openwrt_config.tar.gz').exists()
    last_good = (backup/'config.tar.gz').read_bytes()
    # A valid upload can still fail during extraction. Keep both originals.
    incoming = uploaded / 'openwrt_config.tar.gz'
    before = incoming.read_bytes()
    tool('tar', '#!/bin/sh\n[ "$1" != xzpf ] || exit 1\nexec /usr/bin/tar "$@"\n')
    r = subprocess.run(['bash', '-c', runner], env={**settings, 'BACKUP_NAME': incoming.name},
                       capture_output=True)
    assert r.returncode and not (base / 'reboot').exists()
    assert incoming.read_bytes() == before and (backup / 'config.tar.gz').read_bytes() == last_good
    assert not list(backup.glob('config.tar.gz.*'))
    (tools / 'tar').unlink()
    r=subprocess.run(['bash','-c',runner],env={**settings,'N1_BACKUP_NO_REBOOT':'1','BACKUP_NAME':'openwrt_config.tar.gz'},capture_output=True,text=True)
    assert r.returncode==0,r.stderr
    assert (live/'etc/config/network').read_text()=='uploaded'
    assert (data_partition/'openwrt_config.tar.gz').exists()
    (data_partition/'openwrt_config.tar.gz').unlink()
    with tarfile.open(backup/'config.tar.gz','w:gz') as archive:
        archive.addfile(tarfile.TarInfo('./etc/not-in-list'))
    r=subprocess.run(['bash','-c',runner],env=settings,capture_output=True)
    assert r.returncode!=0 and not (live/'etc/not-in-list').exists() and not (base/'reboot').exists()
    (backup/'config.tar.gz').write_bytes(b'corrupt')
    r=subprocess.run(['bash','-c',runner],env=settings,capture_output=True,text=True)
    assert r.returncode!=0 and not (base/'reboot').exists()
    # Exercise the generated Flippy functions against a fresh simulated device.
    defaults = (project / 'files/common/etc/amlogic_backup_list.conf').read_text()
    policy = 'etc/amlogic_backup_list.conf'
    paths = ['etc/config/homeproxy', 'etc/homeproxy/certs/client.key',
             'etc/homeproxy/ruleset/local.srs', 'etc/homeproxy/rules/custom.json',
             'etc/homeproxy/userlist', 'etc/homeproxy/userlist.txt',
             'etc/homeproxy/resources/direct_list.txt', 'etc/homeproxy/resources/proxy_list.txt']
    original = base / 'original'
    fresh = base / 'fresh'
    for path in paths + [policy, 'etc/homeproxy/resources/cache.bin']:
        file = original / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(defaults + '# old device\n' if path == policy else 'sample ' + path)
        file.chmod(0o600)
    def manifests(root):
        for path, text in [('etc/sysupgrade.conf', '/etc/local.conf'),
                           ('lib/upgrade/keep.d/demo', '/etc/demo/'),
                           ('lib/apk/packages/demo.conffiles_static', '/etc/plugin.conf hash')]:
            item=root/path
            item.parent.mkdir(parents=True,exist_ok=True)
            item.write_text(text+'\n')
    manifests(original)
    paths += ['etc/plugin.conf','etc/demo/with space','etc/local.conf']
    for name in paths[-3:]:
        item=original/name
        item.parent.mkdir(parents=True, exist_ok=True)
        item.write_text('plugin')
        item.chmod(0o600)
    tool('sysupgrade', '#!/bin/sh\necho /etc/passwd\necho /etc/config/fstab\necho /etc/config/homeproxy\n'
         'echo /etc/local.conf\necho /etc/demo/with space\necho /etc/plugin.conf\n')
    source_env={**settings,'LIVE':str(original)}
    shown=subprocess.check_output([tools/'discover','discover'],env=source_env,text=True).splitlines()
    assert shown==sorted(set(shown)) and './etc/passwd' not in shown and './etc/config/fstab' not in shown
    subprocess.run(['bash', '-ec', header + block + '\nbackup'],
                   env=source_env, check=True, capture_output=True)
    with tarfile.open(backup / 'config.tar.gz') as archive:
        assert archive.getnames()==shown
        names = {item.removeprefix('./') for item in archive.getnames()}
        assert not set(paths) - names, set(paths) - names
        assert 'etc/homeproxy/resources/cache.bin' not in names
        assert archive.extractfile('./' + policy).read() == (original / policy).read_bytes()
    (fresh / 'etc').mkdir(parents=True)
    current = defaults + '# fresh device\n'
    (fresh / policy).write_text(current)
    rules.write_text(current)
    target = {**settings, 'LIVE': str(fresh), 'N1_BACKUP_NO_REBOOT': '1'}
    result = subprocess.run(['bash', '-c', runner], env=target, capture_output=True, text=True)
    assert result.returncode and 'etc/demo/with space' in result.stderr and not (fresh/'etc/config').exists(), result.stderr
    manifests(fresh)
    result = subprocess.run(['bash', '-c', runner], env=target, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    for path in paths:
        assert (fresh / path).read_bytes() == (original / path).read_bytes(), path
        assert (fresh / path).stat().st_mode & 0o777 == 0o600, path
    assert (fresh / policy).read_text() == current
    assert not (base / 'reboot').exists()
    # Fail the final publication after replacing two files and adding one.
    # Run the generated vendor restore including its normal reboot branch.
    inject = r'''
mv() {
    if [[ "$2" == */new && "$3" == "$BACKUP_FILE" ]]; then
        [[ $(cat ./etc/config/network) == replacement && -f ./etc/config/new/file ]] || exit 91
        echo reached >"$LIVE/injected"
        case "$FAULT" in
            kill) kill -KILL "$BASHPID" ;;
            term) kill -TERM "$BASHPID" ;;
            sync) command mv "$@" && fail_sync=1; return ;;
            *) return 1 ;;
        esac
    fi
    if [[ "$FAULT" == rollback && "$2" == */undo && "$3" == ./etc/config/network ]]; then
        return 1
    fi
    command mv "$@"
}
sync() {
    if [[ ${fail_sync:-0} == 1 ]]; then fail_sync=0; return 1; fi
    return 0
}
'''
    for fault in ('write', 'term', 'sync', 'rollback', 'kill', 'symlink'):
        case = base / ('fault-' + fault)
        config_dir = case/'etc/config'
        config_dir.mkdir(parents=True)
        saved = case/'.reserved'
        saved.mkdir()
        old = saved/'openwrt_config.tar.gz'
        old.write_bytes(b'previous archive')
        originals = {}
        for item in ('network', 'firewall'):
            path = config_dir/item
            path.write_text('original ' + item)
            path.chmod(0o640)
            originals[path] = path.stat().st_ino
        if fault == 'symlink':
            (config_dir/'new').symlink_to(base)
        with tarfile.open(browser, 'w:gz') as archive:
            for name in ('network', 'new/file', 'firewall'):
                entry = tarfile.TarInfo('./etc/config/' + name)
                entry.size = len(b'replacement')
                archive.addfile(entry, io.BytesIO(b'replacement'))
        params = {**settings, 'BACKUP_DIR': str(saved), 'BACKUP_FILE': str(old),
                  'LIVE': str(case), 'FAULT': fault,
                  'N1_RESTORE_SHA256': hashlib.sha256(browser.read_bytes()).hexdigest()}
        result = subprocess.run(['bash','-c',inject + runner],env=params,capture_output=True,text=True)
        assert result.returncode and not (base/'reboot').exists(), (fault,result.stderr)
        assert browser.is_file() and old.read_bytes() == b'previous archive', fault
        assert (case/'injected').exists() == (fault != 'symlink'), (fault,result.stderr)
        marker = saved/'.n1-restore'
        if fault in ('rollback','kill'):
            assert (marker/'state').read_text().strip() == ('reverting' if fault == 'rollback' else 'applying')
            journal = (marker/'journal').read_text()
            assert 'etc/config/network' in journal and 'etc/config/firewall' in journal
            assert any(p.read_text() == 'original network' for p in config_dir.glob('.n1-restore.*/original'))
            retry = subprocess.run(['bash','-c',runner],env=params,capture_output=True)
            assert retry.returncode and (marker/'journal').read_text() == journal
            assert not (base/'reboot').exists()
            continue
        assert not marker.exists() and not list(config_dir.glob('.n1-restore.*'))
        for path, inode in originals.items():
            assert path.read_text() == 'original ' + path.name and path.stat().st_ino == inode
            assert path.stat().st_mode & 0o777 == 0o640
        if fault == 'symlink':
            assert (config_dir/'new').is_symlink() and not (base/'file').exists()
        else:
            assert not (config_dir/'new').exists()
            assert '原配置已恢复' in result.stderr, result.stderr
    print('Restore rollback, signal, sync, incomplete recovery and link checks passed.')
# Execute only the confirmation block: no device discovery or disk commands.
s=(project/'files/common/usr/sbin/n1-install').read_text()
a=s.index("printf ",s.index("export N1_EMMC_DEVICE"))
b=s.index('export N1_WRITE_VENDOR_BOOTLOADER',a)
block=s[a:b]+'echo START\n'
for value in ['yes\n','no\n','\n','YES\n','other\n','']:
    r=subprocess.run(['sh','-c',block],input=value,text=True,capture_output=True)
    assert ('START' in r.stdout)==(value=='yes\n')
print('Reset confirmation, optional backup paths and tar failure checks passed.')
