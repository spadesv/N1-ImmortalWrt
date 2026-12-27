// SPDX-License-Identifier: GPL-2.0-only
'use strict';
const assert = require('node:assert/strict');
const source = require('node:fs').readFileSync(process.argv[2], 'utf8');
String.prototype.format = function(value) { return this.replace('%s', value); };

async function exercise(path, failure, showError) {
    let click, hidden = 0, errors = 0;
    const file = { name: 'test.bin' };
    const E = (tag, attrs) => {
        if (tag === 'button' && attrs.class.includes('important')) click = attrs.click;
        return {};
    };
    const ui = { showModal() {}, hideModal() { hidden++; }, addNotification() { errors++; } };
    const dom = { parent: () => ({ querySelector: () => ({ files: [file] }) }) };
    const request = { post(url, data, options) {
        assert.equal(url, '/cgi-bin/cgi-upload');
        assert.equal(options.timeout, 0);
        assert.deepEqual(Object.fromEntries(data), { sessionid: 'session', filename: path, filedata: file });
        return Promise.resolve({ json: () => failure ? { failure, message: 'failed' } : {} });
    }};
    class Data extends Map { append(k, v) { this.set(k, v); } }
    const api = new Function('baseclass','ui','dom','request','rpc','E','_','FormData','L', source)(
        { extend: obj => obj }, ui, dom, request, { getSessionID: () => 'session' }, E, s => s, Data,
        { env: { cgi_base: '/cgi-bin' }, isObject: obj => typeof obj === 'object' });
    const pending = api.uploadFile(path, null, showError);
    click({ target: {} });
    if (failure) await assert.rejects(pending, /denied/);
    else assert.equal((await pending).name, file.name);
    assert.equal(hidden, 1);
    assert.equal(errors, failure && showError ? 1 : 0);
}
(async () => {
    for (const path of ['/tmp/n1-config.tar.gz', '/mnt/mmcblk2p4/.n1-upgrade/firmware.img.gz']) {
        await exercise(path, null, true);
        await exercise(path, 'denied', true);
        await exercise(path, 'denied', false);
    }
})().catch(error => { console.error(error); process.exitCode = 1; });
