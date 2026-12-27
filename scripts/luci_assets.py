#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Build and audit N1 assets without writing any LuCI package file."""
import hashlib
import json
from pathlib import Path
import re
import runpy
import sys

PROJECT = Path(__file__).resolve().parents[1]
RES = 'www/luci-static/resources'
MENU = 'usr/share/luci/menu.d'
ACL = 'usr/share/rpcd/acl.d'
UC = 'usr/share/ucode/luci'
STOCK = {
    'luci-base': [f'{RES}/ui.js', f'{RES}/luci.js', f'{UC}/template/header.ut', f'{UC}/dispatcher.uc'],
    'luci-mod-system': [f'{RES}/view/system/flash.js', f'{MENU}/luci-mod-system.json',
                        f'{ACL}/luci-mod-system.json'],
    'luci-mod-status': [f'{RES}/view/status/include/10_system.js', f'{RES}/view/status/index.js',
                        f'{UC}/template/admin_status/index.ut', f'{MENU}/luci-mod-status.json',
                        f'{ACL}/luci-mod-status-index.json'],
}
POWER = [f'{RES}/view/system/n1-poweroff.js', f'{MENU}/n1-poweroff.json', f'{ACL}/n1-poweroff.json']
FLASH = runpy.run_path(str(PROJECT/'scripts/integrate-native-flash.py'))
STATUS = runpy.run_path(str(PROJECT/'scripts/customize-status.py'))


def require(ok, detail):
    if not ok:
        raise ValueError(f'Incompatible LuCI asset: {detail}')


def fingerprint(root):
    return {name: hashlib.sha256((root/name).read_bytes()).hexdigest()
            for files in STOCK.values() for name in files}


def interfaces(root):
    dispatcher = (root/UC/'dispatcher.uc').read_text()
    tree = dispatcher.partition('function build_pagetree()')[2].partition('function apply_tree_acls')[0]
    compact = re.sub(r'\s+', '', tree)
    for token in ("files=glob('/usr/share/luci/menu.d/*.json'", 'for(letfileinfiles)',
                  "depends:'object'", "order:'int'", "action:'object'", 'node[k]=spec[k]',
                  'node.action=spec.action', 'node.children[s[0]]??='):
        require(token in compact, 'dispatcher.uc: ' + token)
    require('reverse(' not in compact and 'sort(' not in compact and
            'if(type(spec[k])==t)node[k]=spec[k]' in compact, 'menu order and override rules')
    index = (root/RES/'view/status/index.js').read_text()
    for token in ("L.resource('view/status/include')", "'view.status.include.'", 'L.require(',
                  'includes[i].render(', 'content!=null'):
        require(token in re.sub(r'\s+', '', index), 'status/index.js: ' + token)
    require("ui.instantiateView('status/index')" in (root/UC/'template/admin_status/index.ut').read_text(),
            'status template')
    status = json.loads((root/ACL/'luci-mod-status-index.json').read_text())['luci-mod-status-index']['read']
    require('list' in status['ubus']['file'] and 'list' in status['file'][f'/{RES}/view/status/include'],
            'status include permissions')
    loader = (root/RES/'luci.js').read_text()
    require('classes[name]' in loader and 'require(dep,from)' in re.sub(r'\s+', '', loader),
            'LuCI module loader')
    require(re.search(r'/luci\.js\?v=[^"\n]+">', (root/UC/'template/header.ut').read_text()), 'header.ut')


def routes(root):
    # The dispatcher merges individual fields in glob order. Only the two
    # N1 overrides may share the stock flash and reboot routes.
    entries = {}
    owners = {}
    for path in sorted((root/MENU).glob('*.json')):
        for route, entry in json.loads(path.read_text()).items():
            if route in ('admin/system/flash', 'admin/system/reboot', 'admin/system/n1-poweroff',
                         'admin/system/carbon-update', 'admin/status/overview'):
                owners.setdefault(route, []).append(path.name)
                entries.setdefault(route, {}).update(entry)
            elif entry.get('action', {}).get('path', '').startswith(('system/flash', 'system/n1_flash_', 'system/n1-poweroff')):
                raise ValueError('Duplicate maintenance route: ' + route)
    for route in ('admin/system/flash', 'admin/system/reboot'):
        require(owners[route] == ['luci-mod-system.json', 'zz-n1-system.json'], route)
    flash = entries['admin/system/flash']
    require(flash['depends'] == {'acl': ['n1-flash']} and flash['order'] == 70 and
            flash['title'] == 'Backup / Flash Firmware' and flash['action']['type'] == 'view' and
            re.fullmatch(r'system/n1_flash_[0-9a-f]{16}', flash['action']['path']), 'flash route')
    require(entries['admin/system/reboot']['action'] == {'type': 'view', 'path': 'system/reboot'} and
            entries['admin/system/reboot']['order'] == 96 and
            entries['admin/system/carbon-update']['order'] < 96 < entries['admin/system/n1-poweroff']['order'],
            'Carbon/reboot/shutdown order')
    require(owners['admin/system/n1-poweroff'] == ['n1-poweroff.json'], 'shutdown menu')
    require(entries['admin/status/overview']['action'] == {'type':'template','path':'admin_status/index'} and
            'luci-mod-status-index' in entries['admin/status/overview']['depends']['acl'], 'overview')
    for path in (root/ACL).glob('*.json'):
        for group in json.loads(path.read_text()):
            if group in ('n1-flash', 'n1-poweroff'):
                require(path.stem == group, 'duplicate ACL: ' + group)
    return flash['action']['path']


def inventory(root):
    paths = [*POWER, f'{ACL}/n1-flash.json', f'{MENU}/zz-n1-system.json']
    for pattern in ('n1/upload_*.js', 'n1/upgrade_*.js', 'view/system/n1_flash_*.js',
                    'view/status/include/11_n1_*.js'):
        matches = list((root/RES).glob(pattern))
        require(len(matches) == 1, pattern)
        paths.append(str(matches[0].relative_to(root)))
    return paths


def audit(root):
    interfaces(root)
    resources = root/RES
    directory = resources/'view/status/include'
    meta = root/'etc/n1-build'
    revision = (meta/'build-revision').read_text().strip()
    number = revision.split(' · ')[0][1:] if revision.startswith('r') else ''
    require(revision == STATUS['build_revision']((meta/'source-commit').read_text().strip(), number),
            'inconsistent build revision')
    content = STATUS['status_extension'](revision)
    key = hashlib.sha256(content.encode()).hexdigest()[:16]
    extension = directory/f'11_n1_{key}.js'
    expected = dict(FLASH['render_files'](root))
    expected[extension] = content
    require(list(directory.glob('11_n1_*.js')) == [extension], 'status extension')
    require(not (resources/'n1').is_symlink() and not directory.is_symlink(), 'linked resource directory')
    actual = set((resources/'n1').iterdir()) | set((resources/'view/system').glob('n1_flash_*.js'))
    require(actual == {p for p in expected if p.suffix == '.js' and p != extension}, 'stale N1 scripts')
    for path, text in expected.items():
        require(not path.is_symlink() and path.is_file() and path.stat().st_mode & 0o777 == 0o644
                and path.read_bytes() == text.encode(), path)
    for name in POWER:
        require(not (root/name).is_symlink() and (root/name).read_bytes() ==
                (PROJECT/'files/common'/name).read_bytes(), name)
    for source in (PROJECT/'config/i18n').glob('*.json'):
        catalog = root/f'usr/lib/lua/luci/i18n/n1.{source.stem}.lmo'
        require(not catalog.is_symlink() and catalog.read_bytes() ==
                STATUS['catalog'](json.loads(source.read_text())), catalog)
    route = routes(root)
    require(resources/f'view/{route}.js' in expected, 'menu target')
    files = inventory(root)
    require(set(files) == {str(p.relative_to(root)) for p in expected} | set(POWER), 'asset inventory')
    return files


def prepare(root):
    before = fingerprint(root)
    interfaces(root)
    STATUS['customize'](root)
    FLASH['install'](root)
    require(fingerprint(root) == before, 'upstream file changed')
    (root/'etc/n1-build/luci-upstream.json').write_text(json.dumps(before, sort_keys=True) + '\n')
    return audit(root)


if __name__ == '__main__':
    prepare(Path(sys.argv[1]))
