#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
# SPDX-FileCopyrightText: 2026 SpadesV
"""Rewire the stock LuCI flash view without changing its native form layout."""
import json
import re
import sys
from pathlib import Path

def replace_between(source, first, last, replacement):
    # LuCI feeds ship jsmin output, while source checkouts retain formatting.
    # Match the same named boundaries in both, keeping uniqueness/order guards.
    def matches(anchor):
        pattern = ''.join(r'\s*' if part.isspace() else re.escape(part)
                          for part in re.split(r'(\s+)', anchor) if part)
        return list(re.finditer(pattern, source))
    starts, ends = matches(first), matches(last)
    if len(starts) != 1 or len(ends) != 1:
        raise ValueError("Unknown LuCI layout: " + first[:80])
    a, b = starts[0].start(), ends[0].start()
    if a >= b:
        raise ValueError("Unexpected LuCI function order")
    return source[:a] + replacement + source[b:]

def integrate_view(source):
    if source.count("'require ui';") != 1:
        raise ValueError("Missing LuCI UI import")
    source = source.replace("'require ui';", "'require ui';\n'require n1.upgrade as n1Upgrade';")
    source = replace_between(source, "\nconst callSystemValidateFirmwareImage", "\nconst mapdata =", "\n")
    source = replace_between(source, "\thandleBackup(ev) {", "\thandleFirstboot(ev) {", '''
\thandleBackup(ev) {
\t\tconst container = ev.currentTarget.parentNode;
\t\treturn fs.exec('/usr/libexec/n1/backup', n1Upgrade.commandArgs([ 'create', '--filename' ])).then(function(res) {
\t\t\tif (res.code != 0)
\t\t\t\tthrow new Error(res.stderr || _('Backup failed'));
\t\t\tconst filename = (res.stdout || '').trimEnd().split('\\n').pop();
\t\t\tif (!/^backup-[A-Za-z0-9._-]+-[0-9]{4}-[0-9]{2}-[0-9]{2}\\.tar\\.gz$/.test(filename))
\t\t\t\tthrow new Error(_('Unable to determine the backup filename.'));
\t\t\tconst form = E('form', {
\t\t\t\tmethod: 'post',
\t\t\t\taction: L.env.cgi_base + '/cgi-download',
\t\t\t\tenctype: 'application/x-www-form-urlencoded'
\t\t\t}, [
\t\t\t\tE('input', { type: 'hidden', name: 'sessionid', value: rpc.getSessionID() }),
\t\t\t\tE('input', { type: 'hidden', name: 'path', value: '/.reserved/openwrt_config.tar.gz' }),
\t\t\t\tE('input', { type: 'hidden', name: 'filename', value: filename })
\t\t\t]);
\t\t\tcontainer.appendChild(form);
\t\t\tform.submit();
\t\t\tform.parentNode.removeChild(form);
\t\t}).catch(function(e) {
\t\t\tui.addNotification(null, E('p', {}, [ e.message || String(e) ]));
\t\t});
\t},
''')
    source = replace_between(source, "\thandleFirstboot(ev) {", "\thandleRestore(ev) {", "")
    source = replace_between(source, "\thandleRestore(ev) {", "\thandleBlock(", '''
\thandleRestore(ev) {
\t\tlet digest;
\t\tconst discard = () => fs.exec('/usr/libexec/n1/backup', n1Upgrade.commandArgs([ 'discard', digest ])).catch(() => {});
\t\treturn ui.uploadFile('/tmp/n1-config.tar.gz', null).then(function(reply) {
\t\t\tif (typeof reply?.sha256sum !== 'string' || !/^[0-9a-f]{64}$/.test(reply.sha256sum))
\t\t\t\tthrow new Error(_('Invalid backup archive'));
\t\t\tdigest = reply.sha256sum;
\t\t\treturn fs.exec('/usr/libexec/n1/backup', n1Upgrade.commandArgs([ 'preview', digest ]));
\t\t}).then(function(res) {
\t\t\tif (res.code != 0)
\t\t\t\tthrow new Error(res.stderr || _('Invalid backup archive'));
\t\t\tconst files = (res.stdout || '').trimEnd().split('\\n');
\t\t\tif (files.pop() !== digest || !files.length)
\t\t\t\tthrow new Error(_('The backup archive has changed. Upload it again.'));
\t\t\tui.showModal(_('Apply backup?'), [
\t\t\t\tE('p', {}, _('The uploaded backup archive appears to be valid and contains the files listed below. Press "Continue" to restore the backup and reboot, or "Cancel" to abort the operation.')),
\t\t\t\tE('pre', {}, [ files.join('\\n') ]),
\t\t\t\tE('p', {}, _('The current backup list and mount settings will be retained.')),
\t\t\t\tE('div', { 'class': 'right' }, [
\t\t\t\t\tE('button', { 'class': 'btn', 'click': () => { ui.hideModal(); return discard(); } }, _('Cancel')), ' ',
\t\t\t\t\tE('button', {
\t\t\t\t\t\t'class': 'btn cbi-button-action important',
\t\t\t\t\t\t'click': ui.createHandlerFn(this, 'handleRestoreConfirm', digest)
\t\t\t\t\t}, _('Continue'))
\t\t\t\t])
\t\t\t]);
\t\t}.bind(this)).catch(function(e) {
\t\t\tif (digest) discard();
\t\t\tif (e.message !== _('Upload has been cancelled'))
\t\t\t\tui.addNotification(null, E('p', {}, [ e.message || String(e) ]));
\t\t});
\t},
\thandleRestoreConfirm(digest, ev) {
\t\tui.showModal(_('Restoring configuration…'), [
\t\t\tE('p', { 'class': 'spinning' }, _('Device will reboot after restoration.'))
\t\t]);
\t\treturn fs.exec('/usr/libexec/n1/backup', n1Upgrade.commandArgs([ 'restore', digest ])).then(function(res) {
\t\t\tif (res.code != 0)
\t\t\t\tthrow new Error(res.stderr || res.stdout || _('Restore failed'));
\t\t\tui.awaitReconnect(...n1Upgrade.lanAddresses(res.stdout));
\t\t}).catch(function(e) {
\t\t\tui.hideModal();
\t\t\tui.addNotification(null, E('p', {}, [ e.message || String(e) ]));
\t\t});
\t},
''')
    source = replace_between(source, "\thandleBlock(", "\thandleBackupList(ev)", "")
    source = replace_between(source, "\thandleBackupList(ev)", "\trender([p_fstat, hostname, procmtd, procpart, procmounts])", '''
\thandleBackupList(ev) {
\t\treturn fs.exec('/usr/libexec/n1/backup', n1Upgrade.commandArgs([ 'list' ])).then(function(res) {
\t\t\tif (res.code != 0)
\t\t\t\tthrow new Error(res.stderr || _('Cannot read backup list'));
\t\t\tui.showModal(_('Backup file list'), [
\t\t\t\tE('pre', {}, [ res.stdout.replace(/\\n$/, '') ]),
\t\t\t\tE('button', { 'class': 'btn', 'click': ui.hideModal }, _('Dismiss'))
\t\t\t]);
\t\t}).catch(function(e) { ui.addNotification(null, E('p', {}, [ e.message || String(e) ])); });
\t},
\tasync handleBackupSave(m, ev) {
\t\tif (isReadonlyView || m.backupSaving || typeof m.backupSource !== 'string')
\t\t\treturn;
\t\tconst value = m.backupField.formvalue('config') || '';
\t\tif (!value.split('\\n').some(line => line.split('#', 1)[0].trim()))
\t\t\treturn ui.addNotification(null, E('p', {}, _('Keep at least one backup path.')));
\t\tconst text = value.trim().replace(/\\r\\n/g, '\\n') + '\\n';
\t\tm.backupSaving = true;
\t\ttry {
\t\t\tconst current = await fs.read('/etc/amlogic_backup_list.conf');
\t\t\tif (current !== m.backupSource)
\t\t\t\tthrow new Error(_('The backup list has changed. Reload the page and try again.'));
\t\t\tawait fs.write('/etc/amlogic_backup_list.conf', text);
\t\t\tm.backupSource = text;
\t\t}
\t\tcatch (e) {
\t\t\tui.addNotification(null, E('p', {}, [ e.message || String(e) ]));
\t\t}
\t\tfinally {
\t\t\tm.backupSaving = false;
\t\t}
\t},
''')
    source = replace_between(source, "\trender([p_fstat, hostname, procmtd, procpart, procmounts])", "\thandleSaveApply: null", '''
\trender() {
\t\tlet m, s, o, ss;
\t\tm = new form.JSONMap(mapdata, _('Flash operations'));
\t\tm.tabbed = true;
\t\tm.readonly = isReadonlyView;
\t\ts = m.section(form.NamedSection, 'actions', _('Actions'));

\t\to = s.option(form.SectionValue, 'actions', form.NamedSection, 'actions', 'actions',
\t\t\t_('Backup'), _('Click "Generate archive" to download a tar archive of the current configuration files.'));
\t\tss = o.subsection;
\t\to = ss.option(form.Button, 'dl_backup', _('Download backup'));
\t\to.inputstyle = 'action important';
\t\to.inputtitle = _('Generate archive');
\t\to.onclick = this.handleBackup;

\t\to = s.option(form.SectionValue, 'actions', form.NamedSection, 'actions', 'actions',
\t\t\t_('Restore'), _('To restore configuration files, you can upload a previously generated backup archive here. To reset the firmware to its initial state, click "Perform reset" (only possible when booted from eMMC).'));
\t\tss = o.subsection;
\t\to = ss.option(form.Button, 'reset', _('Reset to defaults'));
\t\to.inputstyle = 'negative';
\t\to.inputtitle = _('Perform reset');
\t\to.onclick = L.bind(n1Upgrade.handleReset, n1Upgrade);

\t\to = ss.option(form.Button, 'restore', _('Restore backup'));
\t\to.inputstyle = 'action important';
\t\to.inputtitle = _('Upload archive...');
\t\to.onclick = L.bind(this.handleRestore, this);

\t\to = s.option(form.SectionValue, 'actions', form.NamedSection, 'actions', 'actions',
\t\t\t_('Flash new firmware image'),
\t\t\t_('Upload a firmware image (.img.gz) for this device to replace the running firmware.'));
\t\tss = o.subsection;
\t\to = ss.option(form.Button, 'sysupgrade', _('Image'));
\t\to.inputstyle = 'action important';
\t\to.inputtitle = _('Flash image...');
\t\to.onclick = L.bind(n1Upgrade.handleUpload, n1Upgrade);

\t\ts = m.section(form.NamedSection, 'config', 'config', _('Configuration'),
\t\t\t_('Specify the files and directories to include in the backup. Configuration files selected by the system are also included.'));
\t\ts.render = L.bind(function(view) {
\t\t\treturn form.NamedSection.prototype.render.apply(this, this.varargs(arguments, 1))
\t\t\t\t.then(L.bind(function(node) {
\t\t\t\t\tnode.appendChild(E('div', { 'class': 'cbi-page-actions' }, [
\t\t\t\t\t\tE('button', {
\t\t\t\t\t\t\t'class': 'cbi-button cbi-button-save',
\t\t\t\t\t\t\t'click': ui.createHandlerFn(view, 'handleBackupSave', this.map),
\t\t\t\t\t\t\t'disabled': isReadonlyView || typeof m.backupSource !== 'string' || null
\t\t\t\t\t\t}, [ _('Save') ])
\t\t\t\t\t]));
\t\t\t\t\treturn node;
\t\t\t\t}, this));
\t\t}, s, this);
\t\to = s.option(form.Button, 'showlist', _('Show current backup file list'));
\t\to.inputstyle = 'action';
\t\to.inputtitle = _('Open list...');
\t\to.onclick = L.bind(this.handleBackupList, this);
\t\to = s.option(form.TextValue, 'editlist');
\t\tm.backupField = o;
\t\to.rows = 30;
\t\to.load = async function() {
\t\t\tm.backupSource = null;
\t\t\tconst text = await L.resolveDefault(fs.read('/etc/amlogic_backup_list.conf'), null);
\t\t\tif (typeof text === 'string') {
\t\t\t\tm.backupSource = text;
\t\t\t\treturn text;
\t\t\t}
\t\t\tui.addNotification(null, E('p', {}, _('Cannot read backup list')));
\t\t\treturn '';
\t\t};
\t\treturn m.render();
\t},
''')
    source = replace_between(source, "\tload() {", "\thandleBackup(ev) {", "\tload() { return Promise.resolve([]); },\n\n")
    assert "/sbin/sysupgrade" not in source
    assert "handleSysupgrade" not in source
    assert "L.bind(n1Upgrade.handleUpload, n1Upgrade)" in source
    return source

def integrate_upload_diagnostics(source):
    # Let the firmware upgrader show its localized error without a second
    # notification containing the raw CGI response. Other callers keep LuCI's
    # existing behavior. Match both upstream source and packaged jsmin output.
    signature = r'\buploadFile\(\s*path\s*,\s*progressStatusNode\s*\)'
    source, count = re.subn(signature, 'uploadFile(path, progressStatusNode, showError = true)', source)
    if count != 1:
        raise ValueError('Unknown LuCI upload function')
    notice = (r"UI\.prototype\.addNotification\(\s*null\s*,\s*"
              r"E\(\s*'p'\s*,\s*_\('Upload request failed: %s'\)\.format\(reply\.message\)\s*\)\s*\)")
    source, count = re.subn(notice, lambda m: 'if (showError) ' + m[0], source)
    if count != 1:
        raise ValueError('Unknown LuCI upload failure notification')
    return source

def integrate_acl(data):
    group = data["luci-mod-system-flash"]
    read, write = group["read"], group["write"]
    read["cgi-io"] = ["download"]
    read["file"] = {
        "/.reserved/openwrt_config.tar.gz": ["read"],
        "/etc/amlogic_backup_list.conf": ["read"],
    }
    write["file"] = {
        "/usr/libexec/n1/backup": ["exec"],
        "/usr/libexec/n1/upgrade": ["exec"],
        "/etc/amlogic_backup_list.conf": ["write"],
        "/mnt/mmcblk*p4/.n1-upgrade/firmware.img.gz": ["write"],
        "/tmp/n1-config.tar.gz": ["write"],
    }
    write["ubus"].pop("system", None)
    assert "exec" in write["ubus"]["file"]
    return data

def integrate_menu(data):
    reboot = data['admin/system/reboot']
    if reboot.get('action') != {'type': 'view', 'path': 'system/reboot'}:
        raise ValueError('Unknown LuCI reboot entry')
    # Carbon's own menu remains untouched, including after theme updates.
    reboot['order'] = 96
    return data

if __name__ == "__main__":
    root = Path(sys.argv[1])
    view = root / "www/luci-static/resources/view/system/flash.js"
    ui = root / "www/luci-static/resources/ui.js"
    acl = root / "usr/share/rpcd/acl.d/luci-mod-system.json"
    menu = root / "usr/share/luci/menu.d/luci-mod-system.json"
    new_view = integrate_view(view.read_text())
    new_ui = integrate_upload_diagnostics(ui.read_text())
    new_acl = json.dumps(integrate_acl(json.loads(acl.read_text())),
                         ensure_ascii=False, indent=2) + "\n"
    new_menu = json.dumps(integrate_menu(json.loads(menu.read_text())),
                          ensure_ascii=False, indent=2) + "\n"
    view.write_text(new_view)
    ui.write_text(new_ui)
    acl.write_text(new_acl)
    menu.write_text(new_menu)
