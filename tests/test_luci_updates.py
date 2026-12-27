#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Replace official package files in isolation, without reapplying N1 changes."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS.parent/'scripts'))
import luci_assets as n


def package_files(tree, manifest):
    packages = {}
    lines = manifest.read_text().splitlines()
    for name, inputs in n.STOCK.items():
        version, = [line for line in lines if line.startswith(name + ' - ')]
        files = (tree/f'lib/apk/packages/{name}.list').read_text().splitlines()
        assert all(f.startswith('/') and '..' not in Path(f).parts for f in files)
        packages[name] = {f[1:] for f in files}
        assert set(inputs) <= packages[name], version
        print(version, flush=True)
    return packages


def copy(tree, root, names):
    for name in names:
        path = root/name
        path.parent.mkdir(parents=True, exist_ok=True)
        assert not path.is_symlink() and (tree/name).is_file(), name
        shutil.copyfile(tree/name, path)


def reject(path, new, check):
    old = path.read_bytes()
    try:
        path.write_text(new)
        try:
            check()
        except (ValueError, KeyError):
            return
        raise AssertionError(f'Unexpectedly accepted incompatible {path}')
    finally:
        path.write_bytes(old)


def negative_tests(root):
    reject(root/'etc/n1-build/build-revision', 'r26.1 · aaaaaaa', lambda: n.audit(root))
    reject(root/'usr/lib/lua/luci/i18n/n1.zh-cn.lmo', '', lambda: n.audit(root))
    dispatch = root/n.UC/'dispatcher.uc'
    order = "glob('/usr/share/luci/menu.d/*.json'"
    reject(dispatch, dispatch.read_text().replace(order, 'reverse(' + order), lambda: n.interfaces(root))
    reject(root/n.RES/'view/status/index.js', '', lambda: n.interfaces(root))
    acl = root/n.ACL/'luci-mod-system.json'
    data = json.loads(acl.read_text())
    data['luci-mod-system-flash']['write']['cgi-io'] = []
    reject(acl, json.dumps(data), lambda: n.audit(root))
    reject(root/n.ACL/'luci-mod-status-index.json', '{}', lambda: n.interfaces(root))
    conflict = root/n.MENU/'zzz-conflict.json'
    conflict.write_text('{"admin/system/flash": {"action": {"type":"view","path":"system/flash"}}}')
    try:
        try:
            n.routes(root)
        except ValueError:
            pass
        else:
            raise AssertionError('generic flash fallback accepted')
    finally:
        conflict.unlink()
    reject(root/n.MENU/'luci-mod-system.json', '{}', lambda: n.audit(root))
    reject(root/n.MENU/'zz-n1-system.json', '{}', lambda: n.audit(root))
    reject(root/n.ACL/'n1-flash.json', '{}', lambda: n.audit(root))
    reject(root/n.RES/'ui.js', '', lambda: n.audit(root))
    flash = root/n.RES/'view/system/flash.js'
    reject(flash, '', lambda: n.audit(root))
    before = n.FLASH['render_files'](root)
    old = flash.read_bytes()
    try:
        flash.write_bytes(old + b'\n// changed upstream\n')
        after = n.FLASH['render_files'](root)
        assert all(before[i][0] != after[i][0] for i in range(3))
    finally:
        flash.write_bytes(old)


def exercise(root):
    n.interfaces(root)
    resources = root/n.RES
    view = resources/f'view/{n.routes(root)}.js'
    key = view.stem.removeprefix('n1_flash_')
    upgrade = resources/f'n1/upgrade_{key}.js'
    upload = resources/f'n1/upload_{key}.js'
    assert f'require n1.upgrade_{key} as' in view.read_text()
    for path in (view, upgrade):
        assert f'require n1.upload_{key} as' in path.read_text()
    acl = root/n.ACL/'luci-mod-system.json'
    assert json.loads((root/n.ACL/'n1-flash.json').read_text()) == n.FLASH['integrate_acl'](json.loads(acl.read_text()))
    status = resources/'view/status/include'
    extension, = status.glob('11_n1_*.js')
    subprocess.run([sys.executable, TESTS/'test_native_flash.py', resources/'view/system/flash.js',
                    acl, view, upgrade], check=True)
    for script, *args in [('test_upgrade_view.js', upgrade, root/n.POWER[0]),
                          ('test_luci_upload.js', upload),
                          ('test_luci_status.js', status/'10_system.js', extension, status.parent/'index.js')]:
        subprocess.run(['node', TESTS/script, *args], check=True)


def simulate(tree, manifest, work):
    packages = package_files(tree, manifest)
    base = work/'base'
    copy(tree, base, n.fingerprint(tree))
    for folder in (n.MENU, n.ACL):
        copy(tree, base, [p.relative_to(tree) for p in (tree/folder).glob('*.json')
                          if p.name not in ('zz-n1-system.json', 'n1-flash.json')])
    copy(n.PROJECT/'files/common', base, n.POWER)
    meta = base/'etc/n1-build'
    meta.mkdir(parents=True)
    (meta/'source-commit').write_text('b'*40)
    os.environ['N1_BUILD_NUMBER'] = '26.1'
    assets = n.prepare(base) + ['usr/lib/lua/luci/i18n/n1.zh-cn.lmo']
    assert not set(assets).intersection(set.union(*packages.values()))
    negative_tests(base)
    for selection in [[name] for name in packages] + [list(packages)]:
        root = work/'-'.join(selection)
        shutil.copytree(base, root)
        for name in selection:
            copy(tree, root, packages[name])
            # Distinguish replacement bytes while retaining the signed package's semantics.
            for path in n.STOCK[name]:
                with (root/path).open('ab') as stream:
                    stream.write(b'\n')
        for asset in assets:
            assert (root/asset).read_bytes() == (base/asset).read_bytes(), asset
        exercise(root)
        print('Simulated replacement passed:', ', '.join(selection), flush=True)


if __name__ == '__main__':
    if not __debug__:
        raise SystemExit('LuCI checks require assertions')
    with TemporaryDirectory() as tmp:
        simulate(Path(sys.argv[1]), Path(sys.argv[2]), Path(tmp))
