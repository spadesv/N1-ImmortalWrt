// SPDX-License-Identifier: GPL-2.0-only
// SPDX-FileCopyrightText: 2026 SpadesV
'use strict';
'require baseclass';
'require fs';
'require ui';
'require n1.upload as n1Upload';

function failureReason(output) {
    return /^N1_ERROR: (.+)$/m.exec(output || '')?.[1];
}

// rpcd rejects file.exec environment variables on authenticated requests.
function commandArgs(args) {
    const chinese = /^zh(?:[-_]|$)/i.test(document.documentElement.lang);
    return [chinese ? '--lang=zh-cn' : '--lang=en', ...args];
}

function run(args) {
    return fs.exec('/usr/libexec/n1/upgrade', commandArgs(args)).catch(function() {
        throw new Error(_('Cannot contact the device. Please try again.'));
    }).then(function(result) {
        if (result.code !== 0)
            throw new Error(failureReason(result.stderr) || _('Operation failed'));
        return result.stdout.trim();
    });
}

const phases = {
    unpacking: () => _('Unpacking firmware…'),
    validating: () => _('Verifying the uploaded image file.'),
    preparing: () => _('Preparing firmware upgrade…'),
    writing: () => _('Writing the inactive system partition…'),
    verifying: () => _('Verifying system files…'),
    boot: () => _('Updating boot files…'),
    finishing: () => _('Finishing the upgrade…'),
    rebooting: () => _('Rebooting…')
};

function waitCheck(elapsed, message) {
    const started = Date.now();
    const deadline = started + 15 * 60 * 1000;
    return new Promise(function(resolve, reject) {
        function poll() {
            elapsed.textContent = String(Math.floor((Date.now() - started) / 1000));
            run(['status']).then(function(status) {
                const lines = status.split('\n');
                if (lines[0] === 'checking' && Object.hasOwn(phases, lines[1]))
                    message.textContent = phases[lines[1]]();
                if (lines[0] === 'checked')
                    return resolve(lines.slice(1));
                if (lines[0] === 'failed') {
                    const label = _('Image check failed:');
                    const reason = failureReason(lines[1]);
                    if (reason)
                        return reject(new Error(reason));
                    return reject(new Error(label + (label.endsWith('：') ? '' : ' ') + _('Check the upgrade log via SSH.')));
                }
                if (Date.now() >= deadline)
                    return reject(new Error(_('Firmware check timed out. Check the upgrade log before retrying.')));
                window.setTimeout(poll, 2000);
            }).catch(reject);
        }
        poll();
    });
}

function lanAddresses(value) {
    return (value || '').trim().split(/\s+/)
        .map(address => address.split('/')[0])
        .filter(address => /^(0|[1-9]\d{0,2})(\.(0|[1-9]\d{0,2})){3}$/.test(address) &&
            address.split('.').every(octet => Number(octet) <= 255));
}

function monitor(keep, defaultAddress, reset = false) {
    const progress = reset ? {
        ...phases,
        validating: () => _('Checking the factory archive…'),
        preparing: () => _('Preparing to restore factory settings…'),
        writing: () => _('Restoring system files…'),
        finishing: () => _('Finishing the factory reset…')
    } : phases;
    const host = keep ? window.location.host : defaultAddress;
    const started = Date.now();
    const step = E('p', { 'class': 'spinning' }, progress.validating());
    const elapsed = E('span', {}, '0');
    let polling = false;
    let rebooting = false;
    ui.showModal(reset ? _('Restoring factory settings…') : _('Flashing…'), [
        step,
        E('p', {}, [_('Elapsed time'), ' ', elapsed, ' ', _('seconds')]),
        E('p', {}, keep
            ? _('Reconnect using the current management address after reboot.')
            : reset && defaultAddress
                ? _('After reboot, reconnect to %s.').replace('%s', defaultAddress)
                : _('Reconnect using the default management address after reboot.')),
        E('p', {}, E('strong', {}, _('Do not power off the device!')))
    ]);

    function reconnect() {
        step.textContent = progress.rebooting();
        window.clearInterval(timer);
        if (host)
            window.setTimeout(function() { ui.awaitReconnect(host); }, 10000);
    }

    const timer = window.setInterval(function() {
        elapsed.textContent = String(Math.floor((Date.now() - started) / 1000));
        if (polling)
            return;
        polling = true;
        run(['status']).then(function(status) {
            const [state, phase] = status.split('\n', 2);
            if (state === 'running' && Object.hasOwn(progress, phase)) {
                rebooting = phase === 'rebooting';
                step.textContent = progress[phase]();
            }
            if (state === 'done') reconnect();
            if (state === 'failed') {
                window.clearInterval(timer);
                ui.showModal(reset ? _('Factory reset failed') : _('Upgrade failed'), [
                    E('p', {}, failureReason(phase) || (reset ? _('Factory reset could not finish. Check the log via SSH.') : _('Upgrade could not finish. Check the upgrade log via SSH.'))),
                    E('button', { 'class': 'cbi-button', 'click': ui.hideModal }, _('Close'))
                ]);
            }
        }).catch(function() {
            if (rebooting)
                return reconnect();
            step.textContent = reset ? _('Connection interrupted. Checking factory reset status…') : _('Connection interrupted. Checking upgrade status…');
        }).finally(function() {
            polling = false;
        });
    }, 2000);
}

return baseclass.extend({
    lanAddresses: lanAddresses,
    commandArgs: commandArgs,

    handleReset: function() {
        ui.showModal(_('Reset to defaults?'), [
            E('p', {}, _('Restore the current firmware defaults and remove additional packages, settings and passwords. Shared user data is retained.')),
            E('p', {}, _('The device will reboot and use the default management address.')),
            E('div', { 'class': 'right' }, [
                E('button', { 'class': 'btn', 'click': ui.hideModal }, _('Cancel')), ' ',
                E('button', {
                    'class': 'btn cbi-button-negative',
                    'click': ui.createHandlerFn(null, async function() {
                        try {
                            const address = await run(['reset', 'yes']);
                            monitor(false, lanAddresses(address)[0], true);
                        }
                        catch (error) {
                            ui.hideModal();
                            ui.addNotification(null, E('p', {}, error.message));
                        }
                    })
                }, _('Continue'))
            ])
        ]);
    },

    handleUpload: function() {
        const keep = E('input', { 'type': 'checkbox', 'checked': 'checked' });

        function cancel(digest) {
            ui.hideModal();
            if (digest)
                return run(['discard', '', digest]).catch(function(error) {
                    ui.addNotification(null, E('p', {}, error.message));
                });
        }

        function showOptions(verifiedDigest) {
            const proceed = ui.createHandlerFn(null, function() {
                const retain = keep.checked;
                const mode = retain ? 'keep' : 'clean';
                const firmware = verifiedDigest ? Promise.resolve() : run(['prepare']).then(function(file) {
                    return n1Upload.uploadFile(file, null, false).catch(function(error) {
                        if (error?.message === _('Upload has been cancelled'))
                            throw error;
                        throw new Error(_('Firmware upload failed. Check the connection and available storage.'));
                    });
                });
                return firmware.then(function() {
                    const elapsed = E('span', {}, '0');
                    const step = E('p', { 'class': 'spinning' }, phases.validating());
                    ui.showModal(_('Checking image…'), [
                        step,
                        E('p', {}, [_('Elapsed time'), ' ', elapsed, ' ', _('seconds')])
                    ]);
                    const args = verifiedDigest ? ['check', mode, verifiedDigest] : ['check', mode];
                    return run(args).then(function() { return waitCheck(elapsed, step); });
                }).then(function(info) {
                    if (verifiedDigest && info[2] !== verifiedDigest)
                        throw new Error(_('The firmware file has changed. Upload it again.'));

                    const content = [
                        E('p', {}, [E('strong', {}, _('Upgrade mode')), ' ',
                            retain ? _('Keep the current settings and password, and reinstall additional packages.') : _('Use the firmware defaults. Do not retain the current settings, password or additional packages.')]),
                        E('p', {}, _('Firmware Version') + ': ' + info[0]),
                        E('p', {}, ['SHA256: ', E('code', { 'style': 'overflow-wrap:anywhere' }, info[2])])
                    ];
                    if (retain && Number(info[3]) > 0)
                        content.push(E('p', {}, [_('Additional packages to reinstall'), ' ', info[3]]));

                    content.push(E('p', {}, _('The firmware file passed verification. Press Continue to start flashing.')));
                    content.push(E('div', { 'class': 'right' }, [
                        E('button', { 'class': 'cbi-button', 'click': function() { return cancel(info[2]); } },
                            _('Cancel')), ' ',
                        E('button', { 'class': 'cbi-button', 'click': function() { showOptions(info[2]); } },
                            _('Change upgrade options')), ' ',
                        E('button', {
                            'class': 'cbi-button cbi-button-negative',
                            'click': ui.createHandlerFn(null, function() {
                                return run(['start', mode, info[2]])
                                    .then(function() { monitor(retain, lanAddresses(info[4])[0]); })
                                    .catch(function(error) {
                                        ui.addNotification(null, E('p', {}, error?.message || String(error)));
                                    });
                            })
                        }, _('Continue'))
                    ]));
                    ui.showModal(_('Flash image?'), content);
                }).catch(function(error) {
                    ui.hideModal();
                    ui.addNotification(null, E('p', {}, error?.message || String(error)));
                });
            });

            ui.showModal(_('Firmware upgrade options'), [
                E('p', {}, E('label', {}, [keep, ' ', _('Keep settings and retain the current configuration')])),
                E('p', {}, _('Keep the current configuration and password, and reinstall additional packages. If the packages are incompatible, the upgrade will be aborted.')),
                E('p', {}, _('If cleared, the new firmware defaults will be used. Current settings, password and additional packages will not be retained.')),
                E('div', { 'class': 'right' }, [
                    E('button', { 'class': 'cbi-button', 'click': function() { return cancel(verifiedDigest); } },
                        _('Cancel')), ' ',
                    E('button', { 'class': 'btn cbi-button-action', 'click': proceed },
                        verifiedDigest ? _('Check again') : _('Upload firmware'))
                ])
            ]);
        }
        showOptions();
    }
});
