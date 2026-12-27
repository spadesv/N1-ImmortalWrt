// SPDX-License-Identifier: GPL-2.0-only
// SPDX-FileCopyrightText: 2026 SpadesV
'use strict';
const assert = require('node:assert/strict');
const source = require('node:fs').readFileSync(process.argv[2], 'utf8');
assert.match(source, /require view\.status\.include\.10_system as system/);

for (const translate of [s => s, s => 'translated ' + s]) {
    const table = {
        rows: [],
        querySelector() { return this.rows.find(row => row.attrs?.['data-n1-maintainer']); },
        insertBefore(row, ref) { this.rows.splice(this.rows.indexOf(ref), 0, row); }
    };
    const system = {
        render(data) {
            assert.equal(this, system);
            assert.equal(data, 42);
            return table;
        }
    };
    const E = (tag, attrs, children) => ({ tag, attrs, children });
    const plugin = new Function('baseclass', 'system', '_', 'E', source)(
        { extend: x => x }, system, translate, E);
    assert.equal(plugin.render, undefined);
    for (let i = 0; i < 2; i++) {
        table.rows = ['Kernel Version', 'Local Time', 'Uptime'].map(label =>
            ({ cells: [{ textContent: translate(label) }], parentNode: table }));
        assert.equal(system.render(42), table);
        system.render(42);
        assert.equal(table.rows.length, 4);
        const [label, value] = table.rows[1].children;
        assert.equal(label.children[0], translate('Firmware Maintainer'));
        assert.equal(value.children[0].children[0].children, 'SpadesV');
        assert.equal(value.children[0].children[1], ' (r24.10 · 09ffd36)');
        assert.equal(value.children[0].children[0].attrs.href, 'https://github.com/spadesv/N1-ImmortalWrt');
        assert.deepEqual(label.attrs, { class: 'td left', width: '33%' });
        assert.deepEqual(value.attrs, { class: 'td left' });
    }
}
