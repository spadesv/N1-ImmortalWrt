#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
# SPDX-FileCopyrightText: 2026 SpadesV
"""Reject unsafe uploaded N1 backup archives without touching the host root."""
import hashlib
import io
import os
import subprocess
import tarfile
import tempfile
from pathlib import Path

project = Path(__file__).resolve().parents[1]
script = (project / "files/common/usr/libexec/n1/backup").read_text()

with tempfile.TemporaryDirectory() as temp:
    base = Path(temp)
    upload = base / "n1-config.tar.gz"
    helper = base / "backup"
    source = script.replace("incoming=/tmp/n1-config.tar.gz", f"incoming={upload}")
    source = source.replace('[ "$(id -u)" -eq 0 ]', '[ 0 -eq 0 ]')
    rules = base / 'backup.list'
    defaults = (project / 'files/common/etc/amlogic_backup_list.conf').read_text()
    rules.write_text(defaults)
    source = source.replace('/etc/amlogic_backup_list.conf', str(rules)).replace('cd / ||', f'cd {base} ||')
    helper.write_text(source)
    helper.chmod(0o755)

    def archive(name, kind=tarfile.REGTYPE, link=""):
        with tarfile.open(upload, "w:gz") as out:
            entry = tarfile.TarInfo(name)
            entry.type = kind
            entry.linkname = link
            data = b"setting"
            if kind == tarfile.REGTYPE:
                entry.size = len(data)
                out.addfile(entry, io.BytesIO(data))
            else:
                out.addfile(entry)

    def check(success):
        result = subprocess.run([str(helper), "check"], capture_output=True, text=True)
        assert (result.returncode == 0) == success, result.stderr

    archive("./etc/config/network")
    check(True)
    for name in ('etc/config/', './etc/ssh/ssh_host_rsa_key', 'etc/homeproxy/certs/a.pem'):
        archive(name, tarfile.DIRTYPE if name.endswith('/') else tarfile.REGTYPE)
        check(True)
    for name in ('..', './etc/config/../shadow', 'etc/config//invalid', 'etc/config/./invalid',
                 './etc/rc.common', './etc/config-old/test', 'opt/example/prefs', 'boot/zImage'):
        archive(name)
        check(False)
    rules.write_text(defaults + '\n./opt/example/ # local addition\n')
    archive('opt/example/prefs')
    check(True)
    archive('opt/other/prefs')
    check(False)
    archive("../escape")
    check(False)
    archive("/etc/config/network")
    check(False)
    archive("./etc/config/escape", tarfile.SYMTYPE, "../../../../outside")
    check(False)
    archive("./etc/config/escape", tarfile.LNKTYPE, "../../../../outside")
    check(False)
    for kind in (tarfile.FIFOTYPE, tarfile.CHRTYPE, tarfile.BLKTYPE):
        archive('etc/config/special', kind)
        check(False)
    # Simulate the router clock and hostname independently of the browser.
    archive('etc/config/network')
    host = base/'hostname'
    host.write_text('N1.lan-2\n')
    mock = source.replace('/proc/sys/kernel/hostname', str(host))
    mock = mock.replace('/.reserved/openwrt_config.tar.gz', str(upload))
    mock = mock.replace('/usr/sbin/openwrt-backup -b', 'echo saved')
    mock = mock.replace('date +%Y-%m-%d', 'echo 2026-12-26')
    helper.write_text(mock)
    assert subprocess.check_output([helper, 'create'], text=True).splitlines()[-1] == str(upload)
    for label in ('ImmortalWrt', 'N1.lan-2'):
        host.write_text(label+'\n')
        output = subprocess.check_output([helper, 'create', '--filename'], text=True)
        assert output.splitlines()[-1] == f'backup-{label}-2026-12-26.tar.gz'
    host.write_text('../bad')
    assert subprocess.run([helper, 'create', '--filename'], capture_output=True).returncode
    # The wrapper must return backend errors without scheduling a reboot.
    backend = base / 'vendor-backup'
    backend.write_text('#!/bin/sh\n[ "$N1_BACKUP_NO_REBOOT" = 1 ] || exit 9\nexit 7\n')
    backend.chmod(0o755)
    helper.write_text(source.replace('/usr/sbin/openwrt-backup', str(backend))
                      .replace('/tmp/upload', str(base / 'upload')))
    archive('etc/config/network')
    digest = hashlib.sha256(upload.read_bytes()).hexdigest()
    def invoke(*args):
        return subprocess.run([str(helper), *args], capture_output=True, text=True)
    preview = invoke('preview', digest)
    assert preview.returncode == 0, preview.stderr
    assert preview.stdout.splitlines() == ['etc/config/network', digest]
    for args in [('restore',), ('restore', 'bad'), ('preview', '0' * 64)]:
        assert invoke(*args).returncode == 1
    first = upload.read_bytes()
    archive('etc/config/firewall')
    for action in ('discard', 'restore', 'preview'):
        assert invoke(action, digest).returncode == 1 and upload.exists()
    other = hashlib.sha256(upload.read_bytes()).hexdigest()
    assert invoke('discard', other).returncode == 0 and not upload.exists()
    archive('etc/config-old/test')
    forbidden = invoke('preview', hashlib.sha256(upload.read_bytes()).hexdigest())
    assert forbidden.returncode and 'etc/config-old/test' in forbidden.stderr
    upload.write_bytes(first)
    result = invoke('restore', digest)
    assert result.returncode == 7, result.stderr
    backend.write_text('#!/bin/sh\n[ "$*" = -p ] || exit 1\necho "$N1_LANG"\n')
    for lang in ('en', 'zh-cn'):
        assert subprocess.check_output([str(helper), '--lang=' + lang, 'list'], text=True).strip() == lang
    assert subprocess.run([str(helper), '--lang=other', 'list'], capture_output=True).returncode != 0
    backend.write_text('#!/bin/sh\n[ "$N1_BACKUP_NO_REBOOT" = 1 ] || exit 9\necho "Backup restored"\n')
    uci = base / 'uci'
    uci.write_text('''#!/bin/sh
case "$*" in
    "-q get network.lan.proto") printf '%s\\n' "$LAN_PROTO" ;;
    "-q get network.lan.ipaddr") echo '192.168.4.25/24 10.1.2.3' ;;
    *) exit 1 ;;
esac
''')
    uci.chmod(0o755)
    helper.write_text(helper.read_text().replace('(sleep 3; reboot)', '(true)'))
    for proto, addresses in [('static', '192.168.4.25/24 10.1.2.3'), ('dhcp', '')]:
        result = subprocess.run([str(helper), 'restore', digest], capture_output=True, text=True,
                                env={**os.environ, 'PATH': f'{base}:{os.environ["PATH"]}', 'LAN_PROTO': proto})
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == addresses and 'Backup restored' in result.stderr
print("N1 backup preflight: safe archive, traversal, absolute paths and links passed.")
