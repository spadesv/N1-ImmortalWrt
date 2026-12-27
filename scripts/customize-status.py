#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 SpadesV
# Hash adaptation: Copyright 2009-2010 Jo-Philipp Wich; algorithm by Paul Hsieh.
"""Add the independent build row, and translation catalog."""
import hashlib
import json
import os
import re
import struct
import sys
from pathlib import Path

# SuperFastHash and LMO layout follow OpenWrt LuCI's po2lmo.c/lib/lmo.c.
# Hash algorithm by Paul Hsieh; LuCI implementation by Jo-Philipp Wich,
# Apache-2.0. https://github.com/openwrt/luci/tree/master/modules/luci-base/src
# Keep the usual LuCI _('...') API; do not branch on browser language in the view.
def sfh(data):
    mask = 0xffffffff
    def u(x): return x & mask
    def word(i): return data[i] | data[i+1] << 8
    h = len(data)
    end = len(data) // 4 * 4
    for i in range(0, end, 4):
        h = u(h + word(i))
        tmp = u(word(i+2) << 11) ^ h
        h = u(h << 16) ^ tmp
        h = u(h + (h >> 11))
    rem = len(data) % 4
    if rem == 3:
        h = u(h + word(end)); h = u(h ^ u(h << 16))
        c = data[end+2] if data[end+2] < 128 else data[end+2] - 256
        h = u(h ^ u(c << 18)); h = u(h + (h >> 11))
    elif rem == 2:
        h = u(h + word(end)); h = u(h ^ u(h << 11)); h = u(h + (h >> 17))
    elif rem == 1:
        c = data[end] if data[end] < 128 else data[end] - 256
        h = u(h + c); h = u(h ^ u(h << 10)); h = u(h + (h >> 1))
    h = u(h ^ u(h << 3)); h = u(h + (h >> 5))
    h = u(h ^ u(h << 4)); h = u(h + (h >> 17))
    h = u(h ^ u(h << 25)); h = u(h + (h >> 6))
    return h


def catalog(messages):
    blob = bytearray(); entries = []
    for key, value in messages.items():
        value = value.encode()
        entries.append((sfh(key.encode()), 1, len(blob), len(value)))
        blob.extend(value); blob.extend(b'\0' * (-len(value) % 4))
    offset = len(blob)
    for entry in sorted(entries): blob.extend(struct.pack('>IIII', *entry))
    blob.extend(struct.pack('>I', offset))
    return blob


def build_revision(source, number=''):
    short_hash = source[:7] if re.fullmatch(r'[0-9a-f]{40}', source) else ''
    if number:
        if not (short_hash and re.fullmatch(r'[1-9][0-9]*(?:\.[1-9][0-9]*)?', number)):
            raise ValueError('Invalid firmware revision')
        return f'r{number} · {short_hash}'
    return short_hash or 'local'


def status_extension(revision):
    # The native overview loads every include via L.require() before polling.
    # Decorate its existing System instance, keeping upstream sensors and rows.
    return """'use strict';
'require baseclass';
'require view.status.include.10_system as system';

const render = system.render;
system.render = function(...args) {
    const table = render.apply(this, args);
    if (!table?.rows || table.querySelector('[data-n1-maintainer]'))
        return table;

    const next = Array.from(table.rows).find(row =>
        row.cells[0]?.textContent.trim() === _('Local Time'));
    const row = E('tr', { 'class': 'tr', 'data-n1-maintainer': '1' }, [
        E('td', { 'class': 'td left', width: '33%%' }, [ _('Firmware Maintainer') ]),
        E('td', { 'class': 'td left' }, [ E('span', {}, [
            E('a', { href: 'https://github.com/spadesv/N1-ImmortalWrt',
                target: '_blank', rel: 'noopener noreferrer' }, 'SpadesV'),
            %s
        ]) ])
    ]);
    if (next)
        next.parentNode.insertBefore(row, next);
    else
        table.appendChild(row);
    return table;
};

// No separate visible section or additional polling request.
return baseclass.extend({});
""" % json.dumps(' (' + revision + ')', ensure_ascii=False)


def customize(root):
    metadata = root / 'etc/n1-build'
    revision = build_revision((metadata / 'source-commit').read_text().strip(),
                              os.environ.get('N1_BUILD_NUMBER', ''))
    path = root / 'www/luci-static/resources/view/status/include/10_system.js'
    original = path.read_bytes()
    if len(re.findall(r"""_\(['"]Local Time['"]\)\s*,""", original.decode())) != 1:
        raise ValueError('Unknown status view layout')
    if not re.search(r"""_\(['"]Kernel Version['"]\)\s*,\s*boardinfo\.kernel\s*,\s*_\(['"]Local Time['"]\)""", original.decode()):
        raise ValueError('Unexpected system field order')
    script = status_extension(revision)
    key = hashlib.sha256(script.encode()).hexdigest()[:16]
    with path.with_name('11_n1_' + key + '.js').open('x') as output:
        output.write(script)
        os.fchmod(output.fileno(), 0o644)
    (metadata / 'build-revision').write_text(revision + '\n')
    directory = root / 'usr/lib/lua/luci/i18n'
    directory.mkdir(parents=True, exist_ok=True)
    project = Path(__file__).resolve().parents[1]
    for file in (project / 'config/i18n').glob('*.json'):
        with (directory / f'n1.{file.stem}.lmo').open('xb') as output:
            output.write(catalog(json.loads(file.read_text())))
            os.fchmod(output.fileno(), 0o644)
    (root / 'etc/n1-build/status-upstream-sha256').write_text(hashlib.sha256(original).hexdigest() + '\n')


if __name__ == '__main__': customize(Path(sys.argv[1]))
