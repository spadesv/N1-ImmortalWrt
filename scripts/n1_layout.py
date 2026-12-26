# SPDX-License-Identifier: GPL-2.0-only
"""N1 disk contract. Sizes and offsets in MiB, DOS entries in 512-byte sectors."""
import hashlib
import re
import struct
import sys
import zlib
from pathlib import Path

if not __debug__:
    raise RuntimeError('N1 layout checks require Python assertions')

USB_SKIP, USB_BOOT, ROOT = 4, 384, 1536
EMMC_SKIP, EMMC_BOOT, GAP = 68, 512, 220
USB_SIZE = USB_SKIP + USB_BOOT + ROOT
USB_FIELDS = (USB_SKIP, USB_BOOT, ROOT)
P2 = EMMC_SKIP + EMMC_BOOT + GAP
EMMC_STARTS = (EMMC_SKIP, P2, P2 + ROOT, P2 + 2 * ROOT)
VENDOR_SHA = 'e8a5d40e7bf76e3f5fcbdfc7f6e65ff1a57b302bcf174a116a2cb9322d88bef9'
assert USB_SIZE <= 2048 and EMMC_SKIP >= 4


def assign(text, name, value, *, export=False, quoted=False):
    key = ('export ' if export else '') + name + '='
    pattern = rf'^{key}(?:"[0-9]+"|[0-9]+)[ \t]*(?:#.*)?$'
    assert len(re.findall(rf'^(?:export )?{name}=', text, re.M)) == 1, name
    result, count = re.subn(pattern, key + (f'"{value}"' if quoted else str(value)), text, flags=re.M)
    assert count == 1, f'Unknown Flippy assignment: {name}'
    return result


def expansion():
    return (Path(__file__).with_name('usb-expand.sh').read_text()
            .replace('@USB_FIELDS@', ' '.join(map(str, USB_FIELDS))))


def emmc():
    lines = [f'start{i}={v * 2048}' for i, v in enumerate(EMMC_STARTS, 1)]
    lines += [f'end{i}={v * 2048 - 1}' for i, v in enumerate((EMMC_SKIP+EMMC_BOOT, *EMMC_STARTS[2:]), 1)]
    return '\n'.join(lines) + '\nend4=$((EMMC_SIZE / 1048576 * 2048 - 1))\n'


def check_boot(boot, vendor):
    """Verify the Amlogic script actually imports the per-slot paths."""
    assert vendor.is_file() and not vendor.is_symlink() and vendor.stat().st_size == 4194304
    assert hashlib.sha256(vendor.read_bytes()).hexdigest() == VENDOR_SHA
    cmd = (boot/'boot-emmc.cmd').read_bytes()
    for data in (cmd, (boot/'boot-emmc.ini').read_bytes()):
        lines = data.decode().splitlines()
        assert any('load ' in line and 'uEnv.txt' in line for line in lines)
        assert any('env import -t ' in line for line in lines)
        for key in ('LINUX', 'INITRD', 'FDT'):
            assert any('load ' in line and '${'+key+'}' in line for line in lines), key
    scr = (boot/'boot-emmc.scr').read_bytes()
    assert scr[72:] == cmd and scr[:4] == bytes.fromhex('27051956')
    assert zlib.crc32(scr[:4]+bytes(4)+scr[8:64]) == int.from_bytes(scr[4:8], 'big')
    assert zlib.crc32(scr[64:]) == int.from_bytes(scr[24:28], 'big')


def audit(image, root=None):
    if image.stat().st_size != USB_SIZE << 20 or image.stat().st_size > 2**31:
        raise ValueError('Unexpected N1 raw image size')
    with image.open('rb') as stream:
        mbr = stream.read(512)
    if mbr[510:] != b'\x55\xaa' or any(mbr[478:510]):
        raise ValueError('Expected two DOS partitions')
    for i, (types, start, size) in enumerate([((11, 12), USB_SKIP, USB_BOOT), ((131,), USB_SKIP+USB_BOOT, ROOT)]):
        offset = 446 + i*16
        if mbr[offset+4] not in types or struct.unpack_from('<II', mbr, offset+8) != (start*2048, size*2048):
            raise ValueError(f'Invalid N1 USB partition {i+1}')
    if root:
        check_boot(image.parent/"boot", root/"lib/u-boot/u-boot-2015-phicomm-n1.bin")
        assert (root/'etc/part_size').read_text().split() == list(map(str, USB_FIELDS))
        assert (root/'etc/first_run.sh').read_text() == expansion()
        assert (root/'etc/rc.local').read_text().splitlines().count('/etc/first_run.sh >/root/first_run.log 2>&1') == 1


if __name__ == '__main__':
    audit(*map(Path, sys.argv[1:]))
