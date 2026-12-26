#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
# SPDX-FileCopyrightText: 2026 SpadesV
"""Use ImageBuilder's real APK against signed, data-only test packages."""
import shutil
import os
import shlex
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
APK = Path(sys.argv[1]).resolve()


def write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)


with tempfile.TemporaryDirectory() as temporary:
    base = Path(temporary)
    repo = base / 'repo'
    repo.mkdir()
    ssl = base / 'openssl.cnf'
    ssl.write_text('')
    env = {**os.environ, 'OPENSSL_CONF': str(ssl)}
    key = base / 'private.pem'
    public = base / 'trust/test.pem'
    public.parent.mkdir()

    def run(args, **kwargs):
        result = subprocess.run([str(x) for x in args], capture_output=True, text=True,
                                env=env, **kwargs)
        assert result.returncode == 0, result.stderr + result.stdout
        return result

    run(['openssl', 'genpkey', '-algorithm', 'RSA', '-pkeyopt', 'rsa_keygen_bits:2048', '-out', key])
    run(['openssl', 'pkey', '-in', key, '-pubout', '-out', public])
    for name, depends, files in [
        ('base', '', {'usr/bin/core': 'core', 'lib/modules/test/core.ko': 'module'}),
        ('extra-dep', 'base=1.0-r0', {'usr/lib/extra-dep/data': 'dependency'}),
        ('extra-app', 'extra-dep=1.0-r0', {'usr/bin/extra-app': 'app', 'etc/config/extra-app': 'defaults'}),
    ]:
        payload = base / name
        for path, content in files.items():
            write(payload / path, content)
        command = [APK, '--sign-key', key, 'mkpkg', '--info', f'name:{name}',
                   '--info', 'version:1.0-r0', '--info', 'arch:aarch64_generic',
                   '--info', 'license:GPL-2.0-only', '--files', payload,
                   '--output', repo / f'{name}-1.0-r0.apk']
        if depends:
            command += ['--info', 'depends:' + depends]
        run(command)
    run([APK, '--keys-dir', public.parent, '--sign-key', key, 'mkndx', '--output', repo / 'packages.adb',
         *sorted(repo.glob('*.apk'))])
    # Reproduce the runner handoff with no access to the original repository.
    bundle_path = Path(sys.argv[2]) if len(sys.argv) == 3 else base / 'migration.tar'
    with tarfile.open(bundle_path, 'w') as bundle:
        bundle.add(public, arcname='test.pem')
        bundle.add(repo, arcname='repo')
    shutil.rmtree(repo)
    fixture = base / 'relocated'
    with tarfile.open(bundle_path) as bundle:
        bundle.extractall(fixture, filter='data')
    run(['bash', PROJECT / 'tests/prepare_migration.sh', fixture, APK])
    image = fixture / 'image'
    mode = [] if os.geteuid() == 0 else ['--usermode']
    live = base / 'live'
    write(live / 'etc/apk/world', 'base\nextra-app\n')
    stage = base / 'stage'
    stage.mkdir()
    wrappers = base / 'bin'
    wrappers.mkdir()
    # Non-root development hosts use APK's usermode database. Dependency
    # resolution, signatures, downloads and file extraction remain real APK.
    wrapper = '#!/bin/bash\n'
    if mode:
        wrapper += 'for arg in "$@"; do if [[ "$arg" == add ]]; then exec ' + shlex.quote(str(APK)) + ' "$@" --usermode; fi; done\n'
    wrapper += 'exec ' + shlex.quote(str(APK)) + ' "$@"\n'
    write(wrappers / 'apk', wrapper)
    (wrappers / 'apk').chmod(0o755)
    # This data-only fixture intentionally has no xattrs; the filesystem-copy
    # and service-script paths are covered separately by the upgrade tests.
    write(wrappers / 'getfattr', '#!/bin/sh\nexit 0\n')
    (wrappers / 'getfattr').chmod(0o755)
    write(wrappers / 'jsonfilter', '''#!/usr/bin/env python3
import json, sys
args=sys.argv
field=args[args.index('-e')+1].split('.')[1].replace('[*]','')
for item in json.load(open(args[args.index('-i')+1])):
    value=item[field]
    for result in value if isinstance(value,list) else [value]: print(result)
''')
    if 'N1_JSONFILTER_ROOT' in env:
        target_filter = next(p for p in Path(env['N1_JSONFILTER_ROOT']).rglob('jsonfilter') if p.is_file())
        write(wrappers / 'jsonfilter', '#!/bin/sh\nexec qemu-aarch64 -L "$N1_JSONFILTER_ROOT" ' +
              shlex.quote(str(target_filter)) + ' "$@"\n')
        print('Testing APK migration with the ImmortalWrt jsonfilter binary.')
    (wrappers / 'jsonfilter').chmod(0o755)
    env['PATH'] = str(wrappers) + ':' + os.environ['PATH']
    result = run(['bash', '-c', '''set -Eeuo pipefail
die() { echo "$*" >&2; exit 1; }
. "$1"
n1_extract_package_root "$3/.factory" "$4"
n1_prepare_packages "$2" "$4/prepared-root" "$4" "" "$3/.factory"
''', 'test', PROJECT / 'files/common/usr/libexec/n1/packages.sh', live, image, stage])
    target = stage / 'prepared-root'
    assert (target / 'usr/bin/extra-app').read_text() == 'app'
    assert (target / 'usr/lib/extra-dep/data').read_text() == 'dependency'
    assert (target / 'usr/bin/core').read_text() == 'core'
    world = (target / 'etc/apk/world').read_text().splitlines()
    assert 'extra-app' in world and 'base=1.0-r0' not in world
    # An unavailable app must abort without a destination-system switch.
    write(live / 'etc/apk/world', 'base\nmissing-application\n')
    result = subprocess.run(['bash', '-c', '''set -Eeuo pipefail
die() { exit 1; }
. "$1"
n1_extract_package_root "$3/.factory" "$4"
n1_prepare_packages "$2" "$4/prepared-root" "$4" "" "$3/.factory"
''', 'test', str(PROJECT / 'files/common/usr/libexec/n1/packages.sh'),
                             str(live), str(image), str(stage)], env=env,
                            capture_output=True, text=True)
    assert result.returncode != 0
print('Real APK: signed packages, dependencies, target-root restoration and missing-package rejection passed.')
