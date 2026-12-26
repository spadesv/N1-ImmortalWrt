#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
# SPDX-FileCopyrightText: 2026 SpadesV
"""Check N1 runtime dependencies in the preflight tree and the final rootfs."""
import os
from pathlib import Path
import sys

if not __debug__:
    raise RuntimeError("Runtime verification requires Python assertions")


# Resolve absolute target symlinks against the image, never against the host /.
def target_file(root, path):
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


COMMANDS = ['btrfs', 'mkfs.btrfs', 'mkfs.fat', 'mkfs.ext4', 'fatlabel', 'chattr',
            'pv', 'uuidgen', 'fdisk', 'parted', 'blkid', 'lsblk', 'losetup',
            'ipcalc.sh', 'realpath', 'mountpoint', 'mount', 'umount', 'tar', 'gzip', 'md5sum', 'sha256sum',
            'iperf3', 'mtr', 'jsonfilter', 'stat', 'od', 'flock', 'awk', 'grep', 'sed', 'find', 'xargs',
            'dd', 'sync', 'bash', 'curl', 'poweroff', 'chroot', 'cmp', 'readlink', 'basename',
            'du', 'getfattr', 'setfattr', 'mktemp', 'ln', 'cp', 'mv', 'rmdir', 'chown', 'chmod',
            'ip', 'apk', 'ubus', 'uci', 'sort', 'cut', 'tr', 'head', 'tail', 'wc', 'rm', 'mkdir',
            'cat', 'date', 'id', 'sleep', 'uname', 'df', 'swapoff', 'logger', 'dirname', 'sh',
            'reboot', 'block', 'nft', 'sysctl', 'fw4', 'perl', 'sing-box', 'ucode']
SEARCH = ('bin', 'sbin', 'usr/bin', 'usr/sbin')


def pending_links(root):
    # APK --no-scripts leaves alternatives unlinked, sometimes with BusyBox
    # placeholders. Check the selected provider without executing target code.
    links = {}
    for file in (root / 'lib/apk/packages').glob('*.alternatives'):
        for entry in file.read_text().split():
            priority, link, target = entry.split(':')
            path = Path(link)
            if path.name not in COMMANDS or str(path.parent) not in {'/' + d for d in SEARCH}:
                continue
            assert priority.isdecimal() and target.startswith('/'), entry
            if link not in links or int(priority) > links[link][0]:
                links[link] = (int(priority), target)
    return {link: target for link, (_, target) in links.items()}


def audit_tools(root, *, preflight=False):
    links = pending_links(root) if preflight else {}
    runtime_tools = {}
    for command in COMMANDS:
        found = None
        for folder in SEARCH:
            link = f'/{folder}/{command}'
            path = target_file(root, root / links.get(link, link).lstrip('/'))
            if path and path.stat().st_mode & 0o111:
                found = path
                break
        assert found, f'Missing runtime executable: {command}'
        runtime_tools[command] = str(found.relative_to(root))
    assert any(target_file(root, root / folder / 'libz.so.1') for folder in ('lib', 'usr/lib')), \
        'zlib required by bundled module tools'
    return runtime_tools


if __name__ == '__main__':
    tools = audit_tools(Path(sys.argv[1]).absolute(), preflight=True)
    print(f'Checked {len(tools)} runtime executables')
