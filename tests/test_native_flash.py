#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
# SPDX-FileCopyrightText: 2026 SpadesV
"""Guard the native LuCI appearance and isolate the N1 maintenance backend."""
import importlib.util
import json
import re
from pathlib import Path
import subprocess
import sys

project = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "n1_flash", project / "scripts/integrate-native-flash.py"
)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)

source = """'use strict';
'require view';
'require dom';
'require form';
'require rpc';
'require fs';
'require ui';

const isReadonlyView = !L.hasViewPermission();
const callSystemValidateFirmwareImage = rpc.declare({});
function findStorageSize() {}

const mapdata = { actions: {}, config: {} };
return view.extend({
\tload() { return Promise.resolve([]); },
\thandleBackup(ev) {},
\thandleFirstboot(ev) {},
\thandleRestore(ev) {},
\thandleBlock(hostname, ev) {},
\thandleSysupgrade(ev) {},
\thandleSysupgradeConfirm(ev) {},
\thandleBackupList(ev) {},
\thandleBackupSave(ev) {},
\trender([p_fstat, hostname, procmtd, procpart, procmounts]) {},
\thandleSaveApply: null
});
"""
patched = module.integrate_view(source)
syntax = subprocess.run(['node', '--check', '-'], input=patched,
                        capture_output=True, text=True)
assert syntax.returncode == 0, syntax.stderr
for item in ("'require n1.upgrade as n1Upgrade';",
             "L.bind(n1Upgrade.handleUpload, n1Upgrade)",
             "new form.JSONMap", "form.SectionValue",
             "/usr/libexec/n1/backup", "/etc/amlogic_backup_list.conf",
             "handleRestoreConfirm", "Flash new firmware image"):
    assert item in patched, item
assert "/sbin/sysupgrade" not in patched
assert "handleSysupgradeConfirm" not in patched
assert "handleFirstboot" not in patched
assert patched.count("L.bind(n1Upgrade.handleReset, n1Upgrade)") == 1
assert patched.index("'reset', _('Reset to defaults')") < patched.index("'restore', _('Restore backup')")
assert "o.inputstyle = 'negative';" in patched
assert 'Click "Generate archive" to download a tar archive' in patched
assert "handleBlock" not in patched
for invalid in (
    source.replace("\thandleBlock(", "\thandleOther("),
    source.replace("\thandleBackupList(ev)", "\thandleBackupListX(ev)"),
    source + source[source.index("\thandleRestore(ev) {"):source.index("\thandleBlock(")],
):
    try:
        module.integrate_view(invalid)
    except ValueError:
        pass
    else:
        raise AssertionError("Unsupported native LuCI layout was accepted")

stock_upload = '''
return {
    uploadFile(path, progressStatusNode) {
        const reply = { message: 'I/O failure while writing target file' };
        UI.prototype.addNotification(null, E('p', _('Upload request failed: %s').format(reply.message)));
    }
};
'''
for source_upload in (stock_upload, re.sub(r'\s*([(),;{}])\s*', r'\1', stock_upload)):
    upload_runtime = module.integrate_upload_diagnostics(source_upload)
    upload_test = '''
const assert = require('node:assert/strict');
const source = require('node:fs').readFileSync(0, 'utf8');
const messages = [];
const UI = { prototype: { addNotification: (_, message) => messages.push(message) } };
const ui = new Function('UI', 'E', '_', source)(UI, (_, value) => value, () => ({ format: value => value }));
ui.uploadFile('/tmp/backup');
assert.deepEqual(messages, ['I/O failure while writing target file']);
ui.uploadFile('/firmware.img.gz', null, false);
assert.equal(messages.length, 1);
'''
    subprocess.run(['node', '-e', upload_test], input=upload_runtime, text=True, check=True)

stock = {"luci-mod-system-flash": {
    "read": {
        "cgi-io": ["backup", "download"], "ubus": {"file":["read"]},
        "file": {"/sbin/sysupgrade --list-backup": ["exec"],
                 "/lib/upgrade/platform.sh": ["list"]}
    },
    "write": {
        "cgi-io": ["upload"],
        "ubus": {"file": ["exec", "write"], "system": ["validate_firmware_image"]},
        "file": {
            "/sbin/sysupgrade --test /tmp/firmware.bin": ["exec"],
            "/sbin/sysupgrade --restore-backup /tmp/backup.tar.gz": ["exec"],
            "/tmp/firmware.bin": ["write"],
            "/tmp/backup.tar.gz": ["write"],
            "/etc/sysupgrade.conf": ["write"]
        }
    }
}}
acl = module.integrate_acl(stock)["n1-flash"]
assert acl["read"]["cgi-io"] == ["download"]
assert "/sbin/sysupgrade --list-backup" not in acl["read"]["file"]
assert acl["write"]["file"]["/usr/libexec/n1/upgrade"] == ["exec"]
assert acl["write"]["file"]["/usr/libexec/n1/backup"] == ["exec"]
assert acl["write"]["file"]["/tmp/n1-config.tar.gz"] == ["write"]
assert acl["write"]["file"]["/etc/amlogic_backup_list.conf"] == ["write"]
assert not any(x.startswith("/sbin/sysupgrade") for x in acl["write"]["file"])
assert "system" not in acl["write"]["ubus"]
assert acl["read"]["file"]["/.reserved/openwrt_config.tar.gz"] == ["read"]
assert acl["read"]["file"]["/etc/amlogic_backup_list.conf"] == ["read"]
menu = {'admin/system/reboot': {'action': {'type': 'view', 'path': 'system/reboot'},
                              'order': 90},
        'admin/system/flash': {'order': 70, 'title': 'Backup / Flash Firmware',
            'depends': {'acl': ['luci-mod-system-flash']}, 'action': {'type':'view','path':'system/flash'}}}
ordered = module.integrate_menu(menu, 'system/n1_flash_test')
shutdown = json.loads((project / 'files/common/usr/share/luci/menu.d/n1-poweroff.json').read_text())
assert 95 < ordered['admin/system/reboot']['order'] < shutdown['admin/system/n1-poweroff']['order']
assert ordered['admin/system/flash'] == {'action': {'type':'view','path':'system/n1_flash_test'},
                                          'depends': {'acl':['n1-flash']}}
assert menu['admin/system/flash']['order'] == 70 and menu['admin/system/reboot']['order'] == 90

runtime = r'''
const assert = require('node:assert/strict');
const { flash, upgrade } = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
const n1Upgrade = new Function('baseclass', 'document', upgrade)({ extend: x => x }, { documentElement: { lang: 'en' } });
assert.deepEqual(n1Upgrade.commandArgs(['list']), ['--lang=en', 'list']);
async function test(code, reject, restored = '', expectedHosts = [], readonly = false) {
    const notifications = [];
    const reconnects = [];
    let hidden = 0, submitted = 0, modal;
    const digest = 'a'.repeat(64);
    let receipt = digest, download;
    let filename = 'backup-N1.lan-2026-12-26.tar.gz';
    const calls = [];
    const api = { exec: async (command, args, env) => {
        assert.equal(command, '/usr/libexec/n1/backup');
        assert.equal(env, undefined);
        assert.equal(args[0], '--lang=en');
        calls.push(args[1]);
        if (['preview', 'restore', 'discard'].includes(args[1]))
            assert.equal(args[2], digest);
        if (args[1] === 'create') {
            assert.equal(args[2], '--filename');
            return { code: 0, stdout: 'Backup saved.\n' + filename + '\n' };
        }
        if (args[1] === 'preview')
            return { code: 0, stdout: './etc/config/network\n' + receipt + '\n' };
        if (reject) throw new Error('RPC failure');
        return { code, stdout: restored, stderr: code ? 'restore failed' : '' };
    }};
    const upload = { uploadFile: async path => {
        assert.equal(path, '/tmp/n1-config.tar.gz');
        return { sha256sum: digest };
    }};
    const ui = {
        showModal(title, children) { modal = { title, children }; },
        hideModal() { modal = null; hidden++; },
        addNotification(...args) { notifications.push(args); },
        awaitReconnect(...hosts) { reconnects.push(hosts); },
        createHandlerFn(context, method, ...args) {
            assert(context && typeof context[method] === 'function');
            return context[method].bind(context, ...args);
        }
    };
    const E = (tag, attrs, children) => ({ tag, attrs, children, submit() { submitted++; } });
    let map, field, value;
    class Section {
        option(type, name) {
            if (name === 'editlist')
                return field = { formvalue(id) { assert.equal(id, 'config'); return value; } };
            return { subsection: new Section() };
        }
        varargs(args, from) { return Array.from(args).slice(from); }
        render() { return Promise.resolve({ appendChild() {} }); }
    }
    class JSONMap {
        constructor() { map = this; this.sections = []; }
        section() { const s = new Section(); this.sections.push(s); return s; }
        render() { return Promise.all(this.sections.map(s => s.render())); }
    }
    const view = new Function('view', 'fs', 'ui', 'E', '_', 'rpc', 'window', 'L', 'form', 'n1Upgrade', 'n1Upload', flash)(
        { extend: x => x }, api, ui, E, x => x,
        { getSessionID: () => 'session' }, { location: { host: 'router.lan' } },
        { env: { cgi_base: '/cgi-bin' }, hasViewPermission: () => !readonly,
          resolveDefault: (p, fallback) => p.catch(() => fallback),
          bind: (fn, ctx, ...args) => fn.bind(ctx, ...args) },
        { JSONMap, NamedSection: Section }, n1Upgrade, upload);
    await view.render();
    assert.equal(map.readonly, readonly);
    if (readonly) {
        api.read = async () => './etc/config/';
        await field.load('config');
        value = './etc/hosts';
        api.write = () => assert.fail('read-only write');
        await view.handleBackupSave(map);
        assert.deepEqual(calls, []);
        return;
    }
    await view.handleRestore({});
    assert.equal(modal.title, 'Apply backup?');
    assert.deepEqual(modal.children[1].children, ['./etc/config/network']);
    assert.deepEqual(calls, ['preview']);
    await modal.children[3].children[2].attrs.click();
    assert.deepEqual(reconnects, code === 0 && !reject ? [expectedHosts] : []);
    assert.equal(notifications.length, code === 0 && !reject ? 0 : 1);
    assert.equal(hidden, notifications.length);
    if (code || reject) return;
    const container = {
        appendChild(node) { download = node; node.parentNode = this; }, removeChild() {}
    };
    const event = { currentTarget: { parentNode: container } };
    const pending = view.handleBackup(event);
    event.currentTarget = null;
    await pending;
    assert.equal(submitted, 1);
    assert.equal(download.children[1].attrs.value, '/.reserved/openwrt_config.tar.gz');
    assert.equal(download.children[2].attrs.value, filename);
    await view.handleBackupList({});
    assert.deepEqual(calls, ['preview', 'restore', 'create', 'list']);
    assert.equal(notifications.length, 0);

    filename = 'backup-../bad-2026-12-26.tar.gz';
    await view.handleBackup({ currentTarget: { parentNode: container } });
    assert.equal(submitted, 1);
    assert.equal(notifications.length, 1);
    assert.deepEqual(notifications.pop()[1].children, ['Unable to determine the backup filename.']);
    const exec = api.exec;
    api.exec = async () => { throw Object.assign(new Error('Permission denied'), { name: 'PermissionError' }); };
    await view.handleBackupList({});
    assert.deepEqual(notifications.pop()[1].children, ['Permission denied']);
    api.exec = exec;
    const path = '/etc/amlogic_backup_list.conf';
    let disk = './etc/config/\n', writes = 0;
    api.read = async () => { throw new Error('read failed'); };
    api.write = async (file, text) => { assert.equal(file, path); disk = text; writes++; };
    value = './etc/hosts';
    await field.load('config');
    await view.handleBackupSave(map);
    assert.equal(writes, 0, 'must not overwrite an unreadable list');
    assert(notifications.length > 0);
    api.read = async file => { assert.equal(file, path); return disk; };
    assert.equal(await field.load('config'), disk);
    for (value of [undefined, '', '  \r\n ', '# disabled\n  # ./etc/hosts']) {
        const before = notifications.length;
        await view.handleBackupSave(map);
        assert.equal(writes, 0);
        assert.equal(notifications.length, before + 1);
    }
    value = './etc/config/\r\n./etc/hosts\r\n';
    disk = './etc/ssh/\n';
    await view.handleBackupSave(map);
    assert.equal(writes, 0, 'another page changed the list');
    assert.deepEqual(notifications.at(-1)[1].children, ['The backup list has changed. Reload the page and try again.']);
    await field.load('config');
    await view.handleBackupSave(map);
    assert.equal(disk, './etc/config/\n./etc/hosts\n');
    value = './etc/dropbear';
    await view.handleBackupSave(map);
    assert.equal(writes, 2);
    assert.equal(disk, './etc/dropbear\n');
    const write = api.write;
    const read = api.read;
    value = './etc/hosts';
    const failures = notifications.length;
    api.read = async () => { throw new Error('read failed before write'); };
    await view.handleBackupSave(map);
    assert.equal(writes, 2);
    api.read = read;
    api.write = async () => { throw new Error('write failed'); };
    await view.handleBackupSave(map);
    assert.equal(notifications.length, failures + 2);
    api.write = write;
    await Promise.all([view.handleBackupSave(map), view.handleBackupSave(map)]);
    await view.handleRestore({});
    await modal.children[3].children[0].attrs.click();
    assert.equal(modal, null);
    assert.equal(calls.at(-1), 'discard');
    receipt = 'b'.repeat(64);
    await view.handleRestore({});
    assert.equal(modal, null);
    assert.equal(calls.filter(c => c === 'restore').length, 1);
    assert.equal(writes, 3);
    assert.equal(disk, './etc/hosts\n');
}
(async () => {
    await test(0, false, '192.168.4.25/24 10.1.2.3 999.0.0.1\n', ['192.168.4.25', '10.1.2.3']);
    await test(0, false);
    await test(1, false);
    await test(0, true);
    await test(0, false, '', [], true);
})().catch(e => { console.error(e); process.exit(1); });
'''
upgrade = (project / 'files/luci/upgrade.js').read_text()
compact = re.sub(r'\s*([=(){},:;\[\]])\s*', r'\1', source).strip()
for variant in (patched, module.integrate_view(compact)):
    result = subprocess.run(['node', '-e', runtime], input=json.dumps({'flash': variant, 'upgrade': upgrade}),
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
if len(sys.argv) in (3, 5):
    # Also exercise the actual LuCI sources selected by ImageBuilder.
    actual = module.integrate_view(Path(sys.argv[1]).read_text())
    actual_acl = module.integrate_acl(json.loads(Path(sys.argv[2]).read_text()))
    assert actual_acl['n1-flash']['write']['file'] == acl['write']['file']
    if len(sys.argv) == 5:
        actual, upgrade = (Path(p).read_text() for p in sys.argv[3:])
    result = subprocess.run(['node', '-e', runtime], input=json.dumps({'flash': actual, 'upgrade': upgrade}),
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
print("Stock LuCI form preserved, single N1 backend routing and ACL isolation passed.")
