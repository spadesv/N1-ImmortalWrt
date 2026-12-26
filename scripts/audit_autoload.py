#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
# SPDX-FileCopyrightText: 2026 SpadesV
"""Check every configured boot module against the actual Flippy module index."""
import hashlib
import re
from pathlib import Path, PurePosixPath


def module_name(path):
    name = PurePosixPath(path).name
    if not name.endswith('.ko'):
        raise ValueError(f'Unsupported module format: {path}')
    return name[:-3].replace('-', '_')


def module_index(root, release):
    if not re.fullmatch(r'6[.]18[.][0-9]+-flippy-[A-Za-z0-9+_.-]+', release):
        raise ValueError(f'Unexpected release: {release}')
    base = root / 'lib/modules' / release
    if not base.resolve().is_relative_to(root.resolve()):
        raise ValueError('Unsafe module directory')
    if base.is_symlink() or not base.is_dir():
        raise ValueError('Missing Flippy module directory')
    builtins = {module_name(line) for line in (base / 'modules.builtin').read_text().splitlines() if line}
    dependencies = {}
    files = {}
    overlaps = set()
    for line in (base / 'modules.dep').read_text().splitlines():
        path, sep, rest = line.partition(':')
        if not sep:
            raise ValueError(f'Invalid module dependency row: {line}')
        for part in [path, *rest.split()]:
            p = PurePosixPath(part)
            if p.is_absolute() or '..' in p.parts or not p.parts:
                raise ValueError(f'Unsafe dependency path: {part}')
            candidate = base / part
            if not candidate.is_file() or not candidate.resolve().is_relative_to(base.resolve()):
                raise ValueError(f'Missing or unsafe dependency: {part}')
        name = module_name(path)
        # The index is path-based. A built-in name can coincide with a
        # loadable object's basename; these are separate kernel records.
        # A duplicate alias is harmless only if it resolves to the same file
        # and advertises the same dependencies.
        canonical = str((base / path).resolve().relative_to(base.resolve()))
        resolved_deps = sorted({str((base / part).resolve().relative_to(base.resolve())) for part in rest.split()})
        if name in files:
            if files[name] != canonical or dependencies[name] != resolved_deps:
                raise ValueError(f'Ambiguous module: {name}: {files[name]} vs {canonical}')
        else:
            files[name] = canonical
            dependencies[name] = resolved_deps
        if name in builtins:
            overlaps.add(name)
    for name, deps in dependencies.items():
        for path in deps:
            dep = module_name(path)
            if files.get(dep) != path:
                raise ValueError(f'{name}: missing indexed dependency {path}')
    return base, builtins, files, dependencies, overlaps


def audit(root, release, index=None):
    base, builtins, files, deps, overlaps = index or module_index(root, release)
    entries, checked, failures = {}, set(), []
    for folder in ('etc/modules.d', 'etc/modules-boot.d'):
        if (root / folder).is_symlink():
            raise ValueError(f'Unexpected module directory link: {folder}')
        for entry in sorted((root / folder).glob('*')):
            target = entry
            if entry.is_symlink():
                link = Path(entry.readlink())
                target = (root / str(link).lstrip('/') if link.is_absolute() else entry.parent / link).resolve()
                if not target.is_relative_to(root.resolve()):
                    raise ValueError(f'Unsafe autoload link: {entry}')
            if not target.is_file():
                raise ValueError(f'Invalid autoload entry: {entry}')
            for line in target.read_text().splitlines():
                fields = line.partition('#')[0].split()
                if not fields:
                    continue
                name = fields[0].replace('-', '_')
                if not re.fullmatch(r'[A-Za-z0-9_]+', name):
                    raise ValueError(f'Invalid module name: {line}')
                entries.setdefault(str(entry.relative_to(root)), []).append(name)
                pending = [name]
                while pending:
                    current = pending.pop()
                    if current in checked:
                        continue
                    checked.add(current)
                    # If both records exist, verify the loadable object too.
                    # A built-in record alone never hides an invalid .ko.
                    if current in builtins and current not in files:
                        continue
                    if current not in files:
                        failures.append(f'{entry.relative_to(root)}: {current}')
                        continue
                    payload = (base / files[current]).read_bytes()
                    if f'vermagic={release} '.encode() not in payload:
                        failures.append(f'ABI mismatch: {current}')
                    pending.extend(module_name(path) for path in deps[current])
    if not entries:
        raise ValueError('Empty module autoload list')
    if failures:
        raise ValueError('Invalid autoload modules: ' + '; '.join(failures))
    hashes = {files[name]: hashlib.sha256((base / files[name]).read_bytes()).hexdigest()
              for name in checked if name in files}
    for name in ('modules.dep', 'modules.builtin'):
        hashes[name] = hashlib.sha256((base / name).read_bytes()).hexdigest()
    return {'kernel': release, 'module_sha256': hashes, 'autoload': entries, 'dependency_closure': sorted(checked),
            'builtins': len(builtins), 'indexed_modules': len(files),
            'builtin_name_overlaps': {name: files[name] for name in sorted(overlaps)}, 'runtime_tested': False}


# Exact generic armsr-only entries observed in the final image audit.
# These controllers are not part of the N1 Ethernet/PHY boot path.
OTHER_BOARD_MODULES = {
    '12-amazon-ena': {'ena'},
    '18-phy-aquantia': {'aquantia'},
    '18-phy-broadcom': {'broadcom'},
    '18-phy-marvell': {'marvell'},
    '18-phy-marvell-10g': {'marvell10g'},
    '30-bcmgenet': {'genet'},
    '30-fsl-mc-dpio': {'fsl_mc_dpio'},
    '30-fsl-pcs-lynx': {'pcs_lynx'},
    '30-fsl-xgmac-mdio': {'xgmac_mdio'},
    '30-marvell-mdio': {'marvell_mdio'},
    '30-mvneta': {'mvneta'},
    '35-fsl-dpaa1-net': {'fsl_dpa'},
    '35-fsl-dpaa2-net': {'fsl_dpaa2_eth'},
    '35-fsl-enetc-net': {'fsl_enetc'},
    '35-fsl-fec': {'fec'},
    '40-mvpp2': {'mvpp2'},
    '40-octeontx2-net': {'otx2_ptp', 'rvu_af', 'rvu_mbox', 'rvu_nicpf', 'rvu_nicvf'},
    '45-dwmac-imx': {'dwmac_imx'},
    'atlantic': {'atlantic'},
    'renesas-net-avb': {'ravb'},
    'sfp': {'mdio_i2c', 'sfp'},
}
# Linux v6.18 crypto/Makefile, lib/crc/Makefile and net/netfilter/Makefile.
# A rename is only accepted if the replacement really exists in Flippy's
# authenticated module index (and then passes the full dependency audit).
RENAMED_MODULES = {
    ('04-crypto-crc32', 'crc32_generic'): 'crc32_cryptoapi',
    ('04-crypto-crc32c', 'crc32c_generic'): 'crc32c_cryptoapi',
    ('09-crypto-sha512', 'sha512_generic'): 'sha512',
    ('09-crypto-sha512', 'sha512_arm64'): 'sha512',
    ('lib-crc32c', 'libcrc32c'): 'crc32',
    # Linux v6.18.69 arch/arm64/lib/Makefile links xor-neon into xor-neon-arm64.
    ('lib-xor', 'xor_neon'): 'xor_neon_arm64',
    ('nf-flow', 'nf_flow_table_hw'): 'nf_flow_table',
}


def adapt_autoload(root, release):
    index = module_index(root, release)
    _, builtins, files, _, _ = index
    if (root / 'etc/modules.d').is_symlink():
        raise ValueError('Unexpected module directory link')
    available = builtins | files.keys()
    changes = []
    for entry in sorted((root / 'etc/modules.d').glob('*')):
        if not entry.is_file() or entry.is_symlink():
            continue  # Final audit checks every link, including boot links.
        original = entry.read_text()
        output, emitted = [], set()
        for line in original.splitlines():
            fields = line.partition('#')[0].split()
            if not fields:
                output.append(line)
                continue
            name = fields[0].replace('-', '_')
            if name in available:
                output.append(line)
                emitted.add(name)
                continue
            key = (entry.name, name)
            reason, replacement = None, None
            if key in RENAMED_MODULES:
                replacement = RENAMED_MODULES[key]
                if replacement not in available:
                    raise ValueError(f'Missing Linux 6.18 replacement: {name} -> {replacement}')
                if len(fields) != 1:
                    raise ValueError(f'Unreviewed arguments on renamed module: {line}')
                reason = 'Linux 6.18 module rename or merge'
            elif key == ('usb-storage-uas', 'uas') and len(fields) == 1 and 'usb_storage' in builtins:
                # ImmortalWrt includes the optional UAS entry even on Flippy
                # kernels with only the built-in USB mass storage driver.
                reason = 'optional UAS unavailable, usb-storage built in'
            elif name in OTHER_BOARD_MODULES.get(entry.name, ()):
                if len(fields) != 1:
                    raise ValueError(f'Unreviewed arguments on unrelated module: {line}')
                reason = 'generic armsr controller absent from N1 kernel'
            elif entry.name == '09-crypto-sha512' and name in ('0', '09') and len(fields) == 1:
                reason = 'generic SHA512 autoload metadata, not a module name'
            if reason is None:
                output.append(line)
                continue
            if replacement and replacement not in emitted:
                output.append(replacement)
                emitted.add(replacement)
            changes.append({'file': str(entry.relative_to(root)), 'old': line,
                            'replacement': replacement, 'reason': reason})
        if changes and output != original.splitlines():
            # Keep the file (and its boot-directory link) even when empty.
            entry.write_text('\n'.join(output) + ('\n' if output else ''))
    result = audit(root, release, index)
    result['adaptations'] = changes
    return result


def prepare(root, release, archive, members):
    """Use only verified Flippy objects. Never ship ImageBuilder modules."""
    import shutil
    import tempfile

    with tempfile.TemporaryDirectory() as temp:
        stage = Path(temp)
        for folder in ('etc/modules.d', 'etc/modules-boot.d'):
            source = root / folder
            if source.is_symlink():
                raise ValueError(f'Unexpected module directory link: {folder}')
            if source.exists():
                shutil.copytree(source, stage / folder, symlinks=True)
        for name, entry in members.items():
            if name.endswith('.ko') or name in (release + '/modules.dep', release + '/modules.builtin'):
                target = stage / 'lib/modules' / name
                target.parent.mkdir(parents=True, exist_ok=True)
                with target.open('xb') as out:
                    shutil.copyfileobj(archive.extractfile(entry), out)
        result = adapt_autoload(stage, release)
        for name in {change['file'] for change in result['adaptations']}:
            (root / name).write_bytes((stage / name).read_bytes())
        return result


if __name__ == '__main__':
    import json
    import sys
    root, release, report = Path(sys.argv[1]), sys.argv[2], Path(sys.argv[3])
    expected = json.loads(report.read_text())
    expected.pop('adaptations')
    if audit(root, release) != expected:
        raise ValueError('Final autoload configuration differs from the verified kernel audit')
