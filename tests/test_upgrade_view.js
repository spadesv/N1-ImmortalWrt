// SPDX-License-Identifier: GPL-2.0-only
// SPDX-FileCopyrightText: 2026 SpadesV
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const common = fs.readFileSync(path.join(__dirname, '../config/common.env'), 'utf8');
const defaultIP = common.match(/^N1_DEFAULT_LAN_IP=(.+)$/m)[1];
assert.equal(require('node:net').isIPv4(defaultIP), true);
const source = fs.readFileSync(process.argv[2] || path.join(__dirname, '../files/luci/upgrade.js'), 'utf8');
const translations = JSON.parse(fs.readFileSync(path.join(__dirname, '../config/i18n/zh-cn.json'), 'utf8'));
const messages = {
    'Checking image…': '正在检查固件文件…', 'Verifying the uploaded image file.': '正在校验上传的固件文件。',
    'Flash image?': '刷写固件？', 'Flashing…': '正在刷入新固件…', 'Image check failed:': '固件文件校验失败：',
    'Continue': '继续', 'Keep settings and retain the current configuration': '保留设置并继续使用当前配置', 'Reset to defaults': '重置为默认', 'Perform reset': '执行重置',
    'Firmware Version': '固件版本', 'Rebooting…': '正在重启…', Cancel: '取消', Close: '关闭', 'Upload has been cancelled': '上传已被取消', ...translations };

function translate(text) {
    assert(Object.hasOwn(messages, text), 'Missing Chinese translation for ' + text);
    return messages[text];
}

function textOf(node) {
    if (Array.isArray(node)) return node.map(textOf).join('');
    if (typeof node === 'string') return node;
    return node ? (node.textContent ?? textOf(node.children)) : '';
}

function assertOptions(modal) {
    assert.equal(modal.title, '固件更新选项');
    assert.deepEqual(modal.children.slice(0, -1).map(node => textOf(node).trim()), [
        '保留设置并继续使用当前配置',
        '保留当前配置和登录密码，并重新安装额外软件包。如果软件包不兼容，将停止更新。',
        '取消勾选将使用新固件的默认配置，不保留当前设置、登录密码及额外安装的软件包。'
    ]);
}

function assertConfirmation(modal, keep, extras, digest = 'b'.repeat(64)) {
    assert.equal(modal.title, '刷写固件？');
    const rows = [
        '更新方式 ' + (keep ? '保留当前设置和登录密码，并重新安装额外软件包。' :
            '使用新固件的默认配置，不保留当前设置、登录密码及额外安装的软件包。'),
        '固件版本: 25.12.2',
        'SHA256: ' + digest
    ];
    if (keep && Number(extras) > 0)
        rows.push('需重新安装的额外软件包 ' + extras);
    rows.push('固件文件已通过校验。点击“继续”开始刷入新固件。');
    assert.deepEqual(modal.children.slice(0, -1).map(textOf), rows);
}

assert.match(source, /'require baseclass';/);
assert.match(source, /_\('Verifying the uploaded image file\.'\)/);

async function test(keep, fail, targetAddress, expectedHost,
    { change = false, replaced = false, extras = '0', writeFailure = false,
        reset = false, uploadFailure = false, checkFailure = false, disconnectOnReboot = false } = {}) {
    const calls = [];
    const inputs = [];
    const reconnects = [];
    const notifications = [];
    const modals = [];
    let uploads = 0;
    let now = 10000;
    let checks = 0;
    let statusPolls = 0;
    let upgradePolls = 0;
    let poll;
    let extensions = 0;
    const baseclass = { extend: members => { extensions++; return members; } };
    let modal;
    const E = (tag, attrs, children) => {
        const node = { tag, attrs, children, checked: !!attrs.checked };
        if (tag === 'input') inputs.push(node);
        return node;
    };
    const upload = {
        uploadFile: async (file, progress, showError) => {
            assert(file.endsWith('/firmware.img.gz'));
            assert.equal(showError, false, 'LuCI must leave firmware upload errors to the localized handler');
            uploads++;
            if (uploadFailure)
                throw new Error('NetworkError: request failed');
        }
    };
    const ui = {
        createHandlerFn: (context, fn) => (...args) => fn.apply(context, args),
        showModal: (title, children) => { modal = { title, children }; modals.push(modal); },
        hideModal: () => { modal = null; },
        addNotification: (_, node) => notifications.push(node.children),
        awaitReconnect: host => reconnects.push(host)
    };
    const api = { exec: async (command, args, env) => {
        assert.equal(env, undefined);
        assert.equal(args.shift(), '--lang=zh-cn');
        assert.equal(command, '/usr/libexec/n1/upgrade');
        calls.push(args);
        if (fail && args[0] === 'check')
            return { code: 1, stderr: 'tar: invalid archive\nN1_ERROR: 固件校验失败' };
        if (args[0] === 'reset') return { code: 0, stdout: targetAddress };
        if (args[0] === 'check') { checks++; statusPolls = 0; }
        if (args[0] === 'prepare') return { code: 0, stdout: '/mnt/mmcblk2p4/.n1-upgrade/firmware.img.gz' };
        if (args[0] === 'status') {
            if (reset || calls.some(args => args[0] === 'start')) {
                const state = [
                    'running\nvalidating', 'running\npreparing', 'running\nwriting',
                    'running\nverifying', 'running\nboot', 'running\nfinishing', 'done'
                ];
                if (writeFailure === 'no-reason')
                    return { code: 0, stdout: 'failed' };
                if (writeFailure)
                    return { code: 0, stdout: 'failed\nN1_ERROR: 写入校验未通过\nsha256sum: mismatch' };
                if (disconnectOnReboot && upgradePolls >= 6) {
                    if (upgradePolls++ === 6)
                        return { code: 0, stdout: 'running\nrebooting' };
                    throw new Error('NetworkError: connection interrupted');
                }
                return { code: 0, stdout: state[upgradePolls++] };
            }
            if (statusPolls++ === 0) return { code: 0, stdout: 'checking\nunpacking' };
            if (checkFailure)
                return { code: 0, stdout: checkFailure === 'reason'
                    ? 'failed\nN1_ERROR: 固件校验失败，请通过 SSH 查看日志。'
                    : 'failed\ntar: unexpected end of file' };
            const digest = replaced && checks > 1 ? 'c' : 'b';
            return { code: 0, stdout: ['checked', '25.12.2', 'a'.repeat(40), digest.repeat(64),
                                      extras, targetAddress].join('\n') };
        }
        return { code: 0, stdout: '' };
    } };
    const window = { setInterval: fn => { poll = fn; return 1; }, clearInterval: () => {},
        setTimeout: (fn, delay) => { now += delay; fn(); }, location: { host: '10.20.3.42:8443' } };
    const view = new Function('baseclass', 'fs', 'ui', 'E', '_', 'window', 'Date', 'document', 'n1Upload', source)(
        baseclass, api, ui, E, translate, window, { now: () => now }, { documentElement: { lang: 'zh-Hans' } }, upload);
    assert.equal(extensions, 1, 'LuCI module must extend baseclass');
    if (reset) {
        view.handleReset();
        assert.equal(modal.title, '重置为默认？');
        assert.match(textOf(modal), /共享分区中的用户数据将保留/);
        assert.match(textOf(modal), /设备将重启，并使用默认管理地址/);
        button(modal, '取消').attrs.click();
        assert.deepEqual(calls, []);
        view.handleReset();
        await button(modal, '继续').attrs.click();
        assert.deepEqual(calls, [['reset', 'yes']]);
        assert.equal(textOf(modal.children[2]), '重启后，请使用 ' + targetAddress + ' 重新连接。');
        assert.equal(modal.title, '正在重置…');
        assert.equal(textOf(modal.children[3]), '切勿关闭电源！');
        for (let i = 0; i < 7; i++) {
            poll();
            await new Promise(setImmediate);
            if (writeFailure) {
                assert.equal(modal.title, '重置失败');
                assert.equal(textOf(modal.children[0]), writeFailure === 'no-reason'
                    ? '重置未完成，请通过 SSH 查看日志。' : '写入校验未通过');
                assert.deepEqual(reconnects, []);
                return;
            }
            if (i === 2) assert.equal(modal.children[0].textContent, '正在恢复系统文件…');
        }
        assert.deepEqual(reconnects, [expectedHost]);
        return;
    }
    view.handleUpload();
    const tree = modal.children;
    assert.equal(inputs.length, 1);
    assert.equal(inputs[0].attrs.type, 'checkbox');
    assert.equal(inputs[0].checked, true);
    inputs[0].checked = keep;
    function button(node, title) {
        if (!node) return null;
        if (Array.isArray(node)) return node.map(n => button(n, title)).find(Boolean);
        if (typeof node !== 'object') return null;
        if (node.tag === 'button' && node.children === title) return node;
        return button(node.children, title);
    }
    assertOptions(modal);
    button(tree, '取消').attrs.click();
    assert.equal(modal, null);
    assert.equal(calls.length, 0, 'Cancelling options must not prepare or upload firmware');
    view.handleUpload();
    inputs[inputs.length - 1].checked = keep;
    await button(modal, '上传固件').attrs.click();
    if (uploadFailure) {
        assert.equal(modal, null);
        assert.deepEqual(notifications, ['固件上传失败，请检查连接和设备可用空间后重试。']);
        assert(!calls.some(args => args[0] === 'check'));
        return;
    }
    assert(calls.some(args => args[0] === 'check' && args[1] === (keep ? 'keep' : 'clean')));
    assert(!calls.some(args => args[0] === 'start'));
    if (fail || checkFailure) {
        assert.equal(modal, null);
        const expected = checkFailure === 'reason' ? '固件校验失败，请通过 SSH 查看日志。' :
            '固件文件校验失败：请通过 SSH 查看更新日志。';
        assert.deepEqual(notifications, [fail ? '固件校验失败' : expected]);
        return;
    }
    assertConfirmation(modal, keep, extras);
    const checking = modals.find(modal => modal.title === '正在检查固件文件…');
    assert.equal(checking.children[1].children[2].textContent, '2');
    assert.equal(textOf(checking.children[0]), '正在解压固件…');
    if (change) {
        button(modal, '更改更新选项').attrs.click();
        assertOptions(modal);
        keep = !keep;
        inputs[inputs.length - 1].checked = keep;
        await button(modal, '重新校验').attrs.click();
        assert.equal(uploads, 1, 'Changing the mode must reuse the already uploaded file');
        assert.deepEqual(calls.filter(args => args[0] === 'check').at(-1),
            ['check', keep ? 'keep' : 'clean', 'b'.repeat(64)]);
        assert(!calls.some(args => args[0] === 'start'));
        if (replaced) {
            assert.equal(modal, null);
            assert.deepEqual(notifications, ['固件文件已变化，请重新上传。']);
            return;
        }
    } else {
        await button(modal, '取消').attrs.click();
        assert(!calls.some(args => args[0] === 'start'));
        assert.deepEqual(calls.find(args => args[0] === 'discard'), ['discard', '', 'b'.repeat(64)]);
        view.handleUpload();
        inputs[inputs.length - 1].checked = keep;
        await button(modal, '上传固件').attrs.click();
    }
    assertConfirmation(modal, keep, extras);
    await button(modal, '继续').attrs.click();
    assert.deepEqual(calls.find(args => args[0] === 'start'),
        ['start', keep ? 'keep' : 'clean', 'b'.repeat(64)]);
    assert.equal(modal.title, '正在刷入新固件…');
    assert.equal(textOf(modal.children[3]), '切勿关闭电源！');
    assert.doesNotMatch(JSON.stringify(modal.children), /\b(?:\d{1,3}\.){3}\d{1,3}\b/);
    assert.equal(textOf(modal.children[2]), keep ? '重启后请使用当前管理地址重新连接。' :
        '重启后请使用默认管理地址重新连接。');
    if (writeFailure) {
        poll();
        await new Promise(setImmediate);
        assert.equal(modal.title, '固件更新失败');
        assert.equal(textOf(modal.children[0]), '写入校验未通过');
        assert.equal(reconnects.length, 0);
        return;
    }
    for (const phase of ['正在校验上传的固件文件。',
        '正在准备固件更新…', '正在写入备用系统分区…', '正在校验系统文件…',
        '正在更新启动文件…', '正在完成固件更新…', '正在重启…']) {
        assert.equal(reconnects.length, 0, 'Do not reconnect before reboot');
        poll();
        await new Promise(setImmediate);
        assert.equal(modal.children[0].textContent, phase);
    }
    if (disconnectOnReboot) {
        assert.equal(reconnects.length, 0);
        poll();
        await new Promise(setImmediate);
        assert.equal(modal.children[0].textContent, '正在重启…');
    }
    assert.deepEqual(reconnects, expectedHost ? [expectedHost] : []);
}

async function testShutdown() {
    const shutdown = fs.readFileSync(process.argv[3] || path.join(__dirname,
        '../files/common/www/luci-static/resources/view/system/n1-poweroff.js'), 'utf8');
    for (const result of [0, 1, 75, 76, null]) {
        let modal, error, heading, calls = 0;
        const ui = {
            createHandlerFn: (ctx, fn) => ctx[fn].bind(ctx),
            showModal: (title, body) => { heading = title; modal = body; },
            hideModal: () => { modal = null; },
            addNotification: (_, node) => { error = node.children; }
        };
        const api = { exec: async command => {
            calls++;
            assert.equal(command, '/usr/libexec/n1/poweroff');
            if (result === null) throw new Error('Disconnected');
            return { code: result };
        } };
        const E = (tag, attrs, children) => Array.isArray(tag)
            ? { fragment: true, children: tag } : { tag, attrs, children };
        const view = new Function('view', 'fs', 'ui', 'E', '_', shutdown)(
            { extend: x => x }, api, ui, E, translate);
        // Carbon styles the native reboot heading with #view > h2.
        const page = view.render();
        assert.equal(page.fragment, true);
        assert.deepEqual(page.children.map(node => node.tag), ['h2', 'p', 'hr', 'button']);
        const button = page.children[3];
        assert.equal(button.children, '执行关机');
        assert.equal(button.attrs.class, 'cbi-button cbi-button-negative important');
        button.attrs.click();
        modal[1].children[0].attrs.click();
        assert.equal(calls, 0);
        button.attrs.click();
        assert.equal(modal[1].children[2].attrs.class, 'btn cbi-button-negative important');
        await modal[1].children[2].attrs.click();
        assert.equal(calls, 1);
        if (result === 0) {
            assert.equal(heading, '正在关机…');
            assert.equal(textOf(modal), '已请求关机，请等待系统停止。');
        } else if (result === null) {
            assert.equal(heading, '关机状态未知');
            assert.equal(textOf(modal), '无法确认关机请求。请确认设备已停止运行后再断开电源。');
        } else {
            assert.equal(modal, null);
            assert.equal(error, {
                1: '关机命令执行失败。',
                75: '已有维护任务正在运行，请查看日志。',
                76: '维护操作尚未完成。请保持设备运行，通过 SSH 查看日志。'
            }[result]);
        }
    }
}

(async function() {
    await testShutdown();
    await test(false, false, defaultIP, null, { reset: true, writeFailure: true });
    await test(false, false, defaultIP, null, { reset: true, writeFailure: 'no-reason' });
    await test(false, false, defaultIP, defaultIP, { reset: true });
    await test(true, false, defaultIP, '10.20.3.42:8443');
    await test(false, false, defaultIP, defaultIP);
    await test(false, false, '192.168.6.253', '192.168.6.253');
    await test(false, false, '999.0.0.1');
    await test(false, false, '');
    await test(true, true);
    await test(true, false, '', null, { uploadFailure: true });
    await test(true, false, '', null, { checkFailure: true });
    await test(true, false, '', null, { checkFailure: 'reason' });
    await test(true, false, defaultIP, '10.20.3.42:8443', { extras: '2' });
    await test(false, false, defaultIP, null, { writeFailure: true });
    await test(false, false, defaultIP, defaultIP, { disconnectOnReboot: true });
    await test(true, false, defaultIP, defaultIP, { change: true, extras: '2' });
    await test(false, false, defaultIP, '10.20.3.42:8443', { change: true });
    await test(true, false, defaultIP, null, { change: true, replaced: true });
    console.log('Upgrade view: exact Chinese options and confirmation, failure, mode changes, and all progress states passed.');
})().catch(error => { console.error(error); process.exit(1); });
