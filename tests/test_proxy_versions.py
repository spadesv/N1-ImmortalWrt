#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Exercise both keep-upgrade checks with isolated APK query results."""
import json
import os
import runpy
import subprocess
import tempfile
from pathlib import Path

root = Path(__file__).resolve().parents[1]
lib = root / 'files/common/usr/libexec/n1'
catalog = json.loads((root / 'config/cli-i18n.json').read_text())
localize = runpy.run_path(str(root / 'scripts/cli_i18n.py'))['localize']
packages = localize((lib / 'packages.sh').read_text(), catalog)
upgrade = (lib / 'upgrade').read_text()
checks = upgrade[upgrade.index('check_software() {'):upgrade.index('preserve() {')]
checks = checks.replace('. /usr/libexec/n1/packages.sh', ':')
script = packages + checks + r'''
set -eu
die() { echo "$*" >&2; exit 1; }
apk() {
    case "$1 $2" in
        '--root /') printf '%s' "$LIVE" ;;
        '--root /image'|'--root '*/prepared-root) printf '%s' "$IMAGE" ;;
        'version -c') [[ "$3" != 1..2 ]] ;;
        'version -t')
            [[ "$4" != 99 ]] || return 1
            if [[ "$3" == "$4" ]]; then echo '='
            elif (( $3 > $4 )); then echo '>'
            else echo '<'; fi ;;
        *) return 1 ;;
    esac
}
image_root=/image
payload=/image/.factory
n1_extract_package_root() { :; }
stage=$1
rootbytes=0
n1_list_extra_packages() { :; }
n1_prepare_packages() { :; }
"$2" "$3"
'''


def db(app=2, core=2):
    return ''.join(f'Name: {name}\nVersion: {version}\n\n' for name, version in
                   [('base-files', 1), ('luci-app-homeproxy', app), ('sing-box', core)]
                   if version is not None)


def check(live, image, error='', mode='keep', lang='en'):
    with tempfile.TemporaryDirectory() as stage:
        for phase in ('check_software', 'prepare_software'):
            result = subprocess.run(['bash', '-c', script, 'test', stage, phase, mode],
                                    env=dict(os.environ, LIVE=live, IMAGE=image, N1_LANG=lang),
                                    capture_output=True, text=True, timeout=5)
            assert result.returncode == int(bool(error)), (phase, result.stderr)
            assert error in result.stderr, (phase, result.stderr)


check(db(), db())
check(db(1, 1), db())
check(db(None, None), db())
check(db(3), db(), 'luci-app-homeproxy from 3 to 2')
check(db(2, 3), db(), 'sing-box from 3 to 2')
check(db(2, 3), db(), 'sing-box 从 3 降级到 2', lang='zh-cn')
for invalid in ('', db(None), db(2, None), db() + db(), db('1..2'), db(99)):
    check(db(), invalid, 'Unable to verify')
check('', db(), 'Unable to verify')
check(db(3, 3), '', mode='clean')
print('HomeProxy and sing-box version guards passed for inspection and installation.')
