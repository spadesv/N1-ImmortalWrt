// SPDX-License-Identifier: GPL-2.0-only
// Run only with verified LuCI fixtures or signed ImageBuilder package files.
'use strict';
const assert = require('node:assert/strict');
const read = path => require('node:fs').readFileSync(path, 'utf8');
const base = { extend: x => x };
const rpc = { declare: () => () => {} };
function E(tag, attrs, children) {
    if (tag === 'td') return { textContent: children[0] };
    if (tag === 'tr') return { attrs, cells: children };
    if (tag !== 'table') return { children };
    return {
        rows: [],
        appendChild(row) { row.parentNode = this; this.rows.push(row); },
        insertBefore(row, next) { this.rows.splice(this.rows.indexOf(next), 0, row); },
        querySelector() { return this.rows.find(row => row.attrs['data-n1-maintainer']); }
    };
}
const zh = {
    'Kernel Version': '内核版本', 'Local Time': '本地时间',
    'Firmware Maintainer': require('../config/i18n/zh-cn.json')['Firmware Maintainer']
};
assert.equal(zh['Firmware Maintainer'], '固件维护');
for (const translate of [s => s, s => zh[s] ?? s]) {
    const system = new Function('baseclass', 'rpc', 'L', 'E', '_', read(process.argv[2]))(
        base, rpc, { isObject: () => false }, E, translate);
    new Function('baseclass', 'system', 'E', '_', read(process.argv[3]))(base, system, E, translate);
    for (let poll = 0; poll < 2; poll++) {
        const table = system.render([{ kernel: 'fixture' }, {}, { cpubench: '' },
            { cpuinfo: 'arm' }, { cpuusage: '42%' }, { tempinfo: '40°C' }, { branch: 'LuCI', revision: 'rev' }, 0]);
        const labels = table.rows.map(row => row.cells[0].textContent);
        const index = labels.indexOf(translate('Firmware Maintainer'));
        for (const [label, text] of [['CPU usage (%)', '42%'], ['Temperature', '40°C'], ['Firmware Version', 'LuCI rev']])
            assert.equal(table.rows[labels.indexOf(translate(label))].cells[1].textContent, text);
        assert.ok(index > 0);
        const link = table.rows[index].cells[1].textContent.children;
        assert.equal(link[0].children, 'SpadesV');
        assert.equal(link[1], ' (r26.1 · bbbbbbb)');
        assert.equal(labels.lastIndexOf(translate('Firmware Maintainer')), index);
        assert.equal(labels[index - 1], translate('Kernel Version'));
        assert.equal(labels[index + 1], translate('Local Time'));
    }
}

// Exercise the packaged overview's own discovery and require order.
const name = require('node:path').basename(process.argv[3], '.js');
const files = [name, '10_system'].map(id => ({ name: id + '.js', type: 'file' }));
const loader = new Function('view', 'fs', 'L', read(process.argv[4]))(base, {
    list: async path => {
        assert.equal(path, '/www/luci-static/resources/view/status/include');
        return files;
    }
}, { resource: path => '/luci-static/resources/' + path, resolveDefault: p => p, require: async id => id });
loader.load().then(ids => {
    assert.deepEqual(ids, ['view.status.include.10_system', 'view.status.include.' + name]);
}).catch(error => { console.error(error); process.exitCode = 1; });
