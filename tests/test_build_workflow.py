#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
# SPDX-FileCopyrightText: 2026 SpadesV
"""Exercise the workflow's release shell and privileged build handoff offline."""
import base64
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path

import yaml

project = Path(__file__).resolve().parents[1]
workflow = yaml.load((project / '.github/workflows/build.yml').read_text(), Loader=yaml.BaseLoader)
release_job = yaml.load((project / '.github/workflows/release.yml').read_text(),
                        Loader=yaml.BaseLoader)['jobs']['release']
release_script = next(step['run'] for step in release_job['steps']
                      if step['name'] == '发布正式固件')
build_steps = workflow['jobs']['build']['steps']
upstream = next(step for step in build_steps if step.get('id') == 'upstream')
preflight = next(step for step in build_steps if step.get('name') == '校验发布标签')
numbering = next(step for step in workflow['jobs']['revision']['steps'] if step.get('id') == 'series_number')
rootfs = next(step for step in build_steps if step.get('run') == 'bash scripts/build-rootfs.sh')
package_step = next(step for step in build_steps if step.get('run') == 'bash scripts/package-n1.sh .work/flippy')
plan = next(s for s in workflow['jobs']['preflight']['steps'] if s.get('id') == 'plan')
assert plan['run'] == 'python3 scripts/revision.py plan'
assert workflow['jobs']['revision']['permissions'] == {'contents': 'write'}
assert 'python3 scripts/revision.py release' in release_script
assert workflow['concurrency']['group'] == 'n1-firmware-6.18'
assert numbering['env']['UPDATE_TYPE'] == '${{ inputs.update_type }}'
assert numbering['env']['PLANNED_NUMBER'] == '${{ needs.preflight.outputs.planned }}'
assert preflight['env']['RESERVED_TAG'] == '${{ needs.revision.outputs.tag }}'
for step in (upstream, preflight, rootfs, package_step):
    assert step['env']['N1_BUILD_NUMBER'] == '${{ needs.revision.outputs.number }}'
for stage in (upstream, preflight, release_job):
    assert stage['env']['KERNEL_SERIES'] == '6.18'
kernels = {'6.18': '6.18.67-flippy-95+', '6.12': '6.12.121-flippy-95+o'}
tag = 'immortalwrt-25.12.2-6.18-20261117-r26'
tag_612 = 'immortalwrt-25.12.2-6.12-20261117-r26'
commit = 'a' * 40
artifact = 'n1-firmware-123-1'
marker = '<!-- n1-build: ' + artifact + ' -->'

# Exercise the exact download gate independently of the mocked gh commands.
verify_download = next(step['run'] for step in release_job['steps']
                       if step['name'] == '校验固件完整性')
for kernel in kernels.values():
    with tempfile.TemporaryDirectory() as directory:
        base = Path(directory)
        files = base / 'firmware/release'
        files.mkdir(parents=True)
        image = files / f'immortalwrt-25.12.2-r24.1-{kernel}.img.gz'
        image.write_bytes(b'checked download')
        sums = files / 'SHA256SUMS'
        valid = hashlib.sha256(image.read_bytes()).hexdigest() + '  ' + image.name + '\n'

        def verify(ok):
            result = subprocess.run(['bash', '-c', verify_download], cwd=base, capture_output=True)
            assert (result.returncode == 0) == ok, (kernel, sums.read_text(), result.stderr)

        for invalid in ('', valid * 2, valid.replace(image.name, '../' + image.name)):
            sums.write_text(invalid)
            verify(False)
        sums.write_text(valid)
        verify(True)
        extra = files / 'extra.img.gz'
        extra.write_bytes(b'extra')
        verify(False)
        extra.unlink()
        image.write_bytes(b'damaged')
        verify(False)
        image.unlink()
        verify(False)

mock_gh = '''#!/usr/bin/env python3
import base64, json, os, shutil, sys
from urllib.parse import unquote
from pathlib import Path
args = sys.argv[1:]
base = Path(os.environ['RELEASE_FIXTURE'])
config = json.loads((base / 'scenario.json').read_text())
with (base / 'calls.jsonl').open('a') as calls:
    calls.write(json.dumps(args) + '\\n')
if args[0] == 'api':
    if config.get('api_error'):
        print('HTTP ' + str(config['api_error']), file=sys.stderr)
        sys.exit(1)
    path = args[1]
    state = base / 'state.json'
    fields = dict(a.split('=',1) for a in args if '=' in a)
    if '/contents/' in path:
        if 'PUT' in args:
            assert fields['branch']=='main' and fields['sha']=='b'*40
            if config.get('conflict'): sys.exit(1)
            data = json.loads(base64.b64decode(fields['content']))
            if not config.get('stale'): state.write_text(json.dumps(data))
            print(json.dumps(dict(content=dict(sha='c'*40))))
        else:
            assert path.endswith('revision-state.json?ref=main')
            data = json.loads(state.read_text())
            print(json.dumps(dict(path='config/immortalwrt/revision-state.json',type='file',
                sha=('b' if data.get('run')!='456' else 'c')*40, encoding='base64',
                content=base64.b64encode(state.read_bytes()).decode())))
        sys.exit(0)
    if path.endswith('/git/tags'):
        assert 'POST' in args and fields['type']=='commit'
        if config.get('tag_error'): sys.exit(1)
        assert fields['tag']==json.loads(state.read_text())['tag']
        print(json.dumps(dict(tag=fields['tag'],sha='d'*40,object=dict(type='commit',sha=fields['object']))))
        sys.exit(0)
    if path.endswith('/git/refs'):
        assert 'POST' in args and fields['ref']=='refs/tags/'+json.loads(state.read_text())['tag']
        print(json.dumps(dict(ref=fields['ref'],object=dict(sha=fields['sha']))))
        sys.exit(0)
    if path.endswith('/tags?per_page=100'):
        print(json.dumps([{'name': name} for name in config.get('bare_tags', [])]))
        sys.exit(0)
    if path.endswith('/releases?per_page=100'):
        assert '--paginate' in args
        rows = [dict(value, tag_name=key) for key, value in config.get('releases', {}).items()]
        unrelated = {'tag_name': 'unrelated', 'draft': False, 'prerelease': False}
        pages = [[unrelated] + rows[:1], rows[1:] + (rows if config.get('duplicate') else [])]
        for page in config.get('pages', pages): print(json.dumps(page))
        sys.exit(0)
    if config.get('ref_error'):
        print('HTTP 403', file=sys.stderr)
        sys.exit(1)
    elif '/git/ref/tags/' in path:
        tag = unquote(path.split('/git/ref/tags/')[1])
        print(json.dumps(dict(ref='refs/tags/'+tag,object=dict(type=config.get('type','tag'),sha='d'*40))))
        sys.exit(0)
    elif path.endswith('/git/tags/'+'d'*40):
        tag = os.environ['RELEASE_TAG']
        kind = '小版本更新' if '.' in tag.split('-r')[1].split('-')[0] else '大版本更新'
        msg = kind+'\\n\\nWorkflow run: 123\\nSource: '+'a'*40
        print(json.dumps(dict(tag=tag,sha='d'*40,message=config.get('message',msg),
                              object=dict(type='commit',sha=config.get('source','a'*40)))))
        sys.exit(0)
    print('HTTP 404', file=sys.stderr)
    sys.exit(1)
if args[:2] == ['release', config.get('fail_operation')]:
    sys.exit(1)
if args[:2] == ['release', 'download']:
    target = Path(args[args.index('--dir') + 1])
    shutil.copytree(base / 'firmware/release', target)
    if config.get('corrupt_download'):
        next(target.glob('*.img.gz')).write_text('corrupt')
elif args[0] != 'release' or args[1] not in ('create', 'edit', 'upload'):
    sys.exit(99)
'''


def release(draft, body=marker, source=commit, prerelease=False):
    return {'draft': draft, 'prerelease': prerelease, 'body': body, 'target_commitish': source}


def fixture_env(base, config, series):
    (base / 'scenario.json').write_text(json.dumps(config))
    (base/'scripts').symlink_to(project/'scripts')
    (base/'state.json').write_text(json.dumps(config.get('state', dict(number='26',run='123',
        source=commit,tag='immortalwrt-25.12.2-r26-6.18.71-flippy-95+'))))
    tools = base / 'bin'
    tools.mkdir()
    gh = tools / 'gh'
    gh.write_text(mock_gh)
    gh.chmod(0o755)
    return {**os.environ, 'PATH': str(tools) + ':' + os.environ['PATH'],
            'RELEASE_FIXTURE': str(base), 'GH_REPO': 'spadesv/N1-ImmortalWrt',
            'GITHUB_OUTPUT': str(base / 'output'), 'KERNEL_SERIES': series,
            'GITHUB_RUN_NUMBER': '83', 'RUNNER_TEMP': str(base),
            'GITHUB_SHA': commit, 'GITHUB_EVENT_NAME':'workflow_dispatch',
            'GITHUB_RUN_ATTEMPT': config.get('attempt','1'), 'GITHUB_REF':'refs/heads/main',
            'GITHUB_JOB': 'revision', 'GITHUB_RUN_ID': config.get('run_id', '456'),
            'UPDATE_TYPE': config.get('kind', '大版本更新')}


def resolve_number(base, env, failure=False):
    result = subprocess.run(['bash','-euc',plan['run']], cwd=base,
                            env=env, capture_output=True, text=True)
    output = base / 'output'
    if failure:
        assert result.returncode != 0 and not (output.exists() and output.read_text()), result.stderr
        return
    assert result.returncode == 0, result.stderr
    values = dict(line.split('=', 1) for line in output.read_text().splitlines())
    assert set(values) == {'number'}
    return values


def next_number(series, tags, kind='大版本更新', *, failure=False, **overrides):
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        config = {'releases': {name: release(False) for name in tags}, 'kind': kind, **overrides}
        values = resolve_number(base, fixture_env(base, config, series), failure)
        if not failure:
            return values['number']


def current_tag(old_tag):
    if '-6.18-2026' not in old_tag or '25.12.2' not in old_tag:
        return old_tag
    return f"immortalwrt-25.12.2-r{old_tag.rsplit('-r', 1)[1]}-{kernels['6.18']}"


def check_tag(series, expected, tags=(), kind='大版本更新'):
    # Run the actual output and validation steps against an offline upstream lock.
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        resolved = base / '.work/resolved.env'
        resolved.parent.mkdir()
        resolved.write_text(f'FIRMWARE_VERSION=25.12.2\nKERNEL_RELEASE={kernels[series]}\n'
                            f'PACKIT_COMMIT={commit}\nCARBON_PACKAGE_VERSION=1.1.6-r1\n')
        output = base / 'output'
        env = {**os.environ, 'KERNEL_SERIES': series, 'BUILD_DATE': '20261117',
               'GITHUB_OUTPUT': str(output), 'GITHUB_REF': 'refs/heads/main',
               'N1_RESOLVED_ENV': str(resolved), 'N1_BUILD_NUMBER': next_number(series, tags, kind)}
        script = upstream['run']
        subprocess.run(['bash', '-euc', script[script.index('source .work/resolved.env'):]],
                       cwd=base, env=env, check=True, capture_output=True)
        generated = dict(line.split('=', 1) for line in output.read_text().splitlines())['release_tag']
        expected = current_tag(expected)
        assert generated == expected, generated
        for candidate in (generated, generated.replace(series, '6.1'),
                          generated.replace('25.12.2', '25.12.3'), generated.replace('-flippy-', '-'),
                          generated + '.0', generated + '.01', generated + '.2', generated + '1'):
            result = subprocess.run(['bash', '-euc', preflight['run']], cwd=project,
                                    env={**env, 'RESERVED_TAG': expected, 'RELEASE_TAG': candidate}, capture_output=True)
            assert (result.returncode == 0) == (candidate == expected), (candidate, result.stderr)


def run_case(config, selected, state='create', build_attempt=1, run_attempt=1,
             series='6.18', release_tag=tag):
    config = dict(config)
    config['releases'] = {current_tag(k): v for k, v in config.get('releases', {}).items()}
    if selected:
        selected = current_tag(selected)
    kernel = config.get('kernel', kernels[series])
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        files = base / 'firmware/release'
        files.mkdir(parents=True)
        number = release_tag.rsplit('-r', 1)[1]
        revision = f'r{number}'
        release_tag = current_tag(release_tag)
        audited_kernel = config.get('audit_kernel', kernel)
        (base / 'firmware/image-audit.txt').write_text(f'Kernel: {audited_kernel}\n')
        identity = config.get('identity', revision)
        (base / 'firmware/build-revision.txt').write_text(f'{identity} · {commit[:7]}\n')
        image = files / f'immortalwrt-25.12.2-{revision}-{kernel}.img.gz'
        if config.get('wrong_revision'):
            image = files / image.name.replace(revision, 'r10')
        image.write_bytes(b'checked firmware fixture')
        digest = hashlib.sha256(image.read_bytes()).hexdigest()
        (files / 'SHA256SUMS').write_text(f'{digest}  {image.name}\n')
        (base / 'firmware/build.env').write_text(
            f'FIRMWARE_VERSION=25.12.2\nKERNEL_RELEASE={kernel}\n'
            'CARBON_PACKAGE_VERSION=1.1.6-r1\nN1_DEFAULT_LAN_IP=192.168.5.253\n')
        if config.get('extra_env'):
            with (base / 'firmware/build.env').open('a') as stream:
                stream.write(config['extra_env'] + '\n')
        (base / 'firmware/resolved-package-versions.txt').write_text(
            'luci-app-homeproxy=1.0\nsing-box=1.0\n')
        config.setdefault('bare_tags',[release_tag])
        env = {**fixture_env(base, config, series),
               'BUILD_SHA': commit, 'BUILD_RUN_ID': '123', 'GITHUB_JOB': 'release',
               'GITHUB_RUN_ID': '123', 'GITHUB_RUN_ATTEMPT': str(run_attempt),
               'FIRMWARE_ARTIFACT': f'n1-firmware-123-{build_attempt}',
               'RELEASE_TAG': release_tag}
        result = subprocess.run(['bash', '-euo', 'pipefail', '-c', release_script],
                                cwd=base, env=env, capture_output=True, text=True)
        if config.get('reject_before_api'):
            assert not (base / 'unexpected-execution').exists()
            assert result.returncode != 0 and not (base / 'calls.jsonl').exists(), result.stderr
            return
        if config.get('wrong_revision'):
            assert result.returncode != 0 and '固件文件名与构建编号不匹配' in result.stderr
            assert not (base / 'calls.jsonl').exists()
            return
        call_log = base / 'calls.jsonl'
        calls = [json.loads(line) for line in call_log.read_text().splitlines()] if call_log.exists() else []
        mutations = [call for call in calls if call[0] == 'release' and call[1] != 'download']
        if selected is None:
            assert result.returncode != 0, config
            assert not any('--draft=false' in call for call in mutations), calls
            if not (config.get('fail_operation') or config.get('corrupt_download')):
                assert not mutations, calls
            return
        assert result.returncode == 0, result.stderr
        assert all(call[2] == selected for call in calls if call[0] == 'release'), calls
        operations = [call[1] for call in mutations]
        if state == 'published':
            assert not mutations, calls
        else:
            assert ('create' in operations) == (state == 'create'), calls
            assert operations[-2:] == ['upload', 'edit'], calls
            titles = [call[call.index('--title') + 1] for call in mutations if '--title' in call]
            assert titles == [f'N1 · ImmortalWrt 25.12.2 · Flippy 6.18.67 (95+) · {revision}'], calls
            assert '--latest=true' in mutations[-1], calls
            assert str(image.relative_to(base)) in mutations[-2], calls
        assert any(call[:2] == ['release', 'download'] for call in calls)
        notes = (base / 'release-notes.md').read_text()
        assert kernel in notes
        assert f'<!-- n1-build: n1-firmware-123-{build_attempt} -->' in notes
        for package in ('kmod-nft-queue', 'kmod-nft-socket', 'kmod-dummy'):
            assert f'`{package}`' not in notes, package
        assert '默认地址：`192.168.5.253`' in notes


# Historical 6.12 releases must not affect the 6.18 revision.
legacy = ['immortalwrt-25.12.2-20261213', 'immortalwrt-25.12.2-20261212']
check_tag('6.18', tag+'.1', legacy, '小版本更新')
check_tag('6.18', tag+'.1', [tag_612], '小版本更新')
tag_27 = tag.replace('-r26', '-r27')
check_tag('6.18', tag_27, [tag, tag_612])
r25 = 'immortalwrt-25.12.2-6.18-20261215-r25'
history = [r25, tag_612.replace('-r26', '-r99')]
series, own, sibling = '6.18', tag, tag_612
assert next_number(series, history, '小版本更新') == '26.1'
assert next_number(series, history, '大版本更新') == '27'
check_tag(series, own + '.1', [own, sibling + '.3'], '小版本更新')
previous_day = own.replace('20261117', '20261003')
check_tag(series, own + '.2', [previous_day, previous_day + '.1'], '小版本更新')
check_tag(series, own + '.10', [own, own + '.9', own + '.2'], '小版本更新')
assert next_number(series, [own + '.10', own + '.9'], '小版本更新') == '26.11'
assert next_number(series, [own + '.10', own + '.9']) == '27'
assert next_number(series, [own + '.10', own.replace('-r26', '-r27')], '小版本更新') == '27.1'
# Count reserved tags even if no release was ever published.
assert next_number(series, [], '小版本更新', bare_tags=[current_tag(own+'.2')]) == '26.3'
assert next_number(series, [], releases={own+'.3':release(True)}, kind='小版本更新') == '26.4'
assert next_number(series, [], releases={tag_27:release(False,prerelease=True)}) == '28'
assert next_number(series, [own + '.0', own + '.01', own + '.1.2', own + 'x']) == '27'
next_number('6.18', [tag], failure=True, run_id='123')
next_number('6.18', [], failure=True, attempt='2')
next_number('6.18', [], failure=True, state={})
next_number('6.18', [], 'unknown', failure=True)
next_number('6.18', [], failure=True, pages=[])
next_number('6.18', [], failure=True, api_error=403)
next_number('6.18', [], failure=True, api_error=503)

other = release(False, body='previous firmware', source='b' * 40)
run_case({}, tag)
run_case({'bare_tags': []}, None)
run_case({'bare_tags': [current_tag(tag)]*2}, None)
run_case({'type':'commit'}, None)
run_case({'source':'b'*40}, None)
run_case({'message':'wrong run'}, None)
run_case({'ref_error':True}, None)
run_case({'releases': {tag_612: other}}, tag)
run_case({'releases': {tag: other, tag_612: other}}, tag_27, release_tag=tag_27)
for invalid in ('touch unexpected-execution', 'FOO=$(touch unexpected-execution)',
                'FIRMWARE_VERSION=25.12.2', 'N1_DEFAULT_LAN_IP=999.0.0.0'):
    run_case({'reject_before_api': True, 'extra_env': invalid}, None)
run_case({'reject_before_api': True}, None, release_tag=tag_612)
run_case({'reject_before_api': True, 'kernel': kernels['6.12']}, None)
run_case({'reject_before_api': True, 'audit_kernel': kernels['6.12']}, None)
run_case({'reject_before_api': True, 'identity': 'r83'}, None)
run_case({'reject_before_api': True, 'identity': 'R24'}, None)
run_case({'reject_before_api': True, 'kernel': '6.180.1-flippy-95+'}, None)
run_case({'releases': {tag: other}}, None)
run_case({'releases': {tag: release(True, body='unrelated draft')}}, None)
run_case({'releases': {tag_27: other}}, None)
run_case({'releases': {tag: release(True)}, 'duplicate': True}, None)
run_case({'releases': {tag: release(True, source='b' * 40)}}, None)
run_case({'releases': {tag: release(True)}}, tag, state='resume')
run_case({'releases': {tag: release(False)}}, None)
earlier = tag.replace('25.12.2', '25.12.1')
run_case({'releases': {earlier: other}}, None, run_attempt=2)
run_case({'releases': {earlier: other, tag: release(True)}}, None)
# Never replace a newer release with an older test image.
run_case({'releases': {tag + '.2': other}}, None, release_tag=tag + '.1')
run_case({}, tag, run_attempt=2)
run_case({}, tag, build_attempt=2, run_attempt=3)
series, own = "6.18", tag
fixes = {'kind': '小版本更新', 'releases': {own: other}}
run_case(fixes, own + '.1', series=series, release_tag=own + '.1', build_attempt=2, run_attempt=3)
run_case({**fixes, 'releases': {own: other, own + '.9': other}}, own + '.10',
         series=series, release_tag=own + '.10')
run_case({**fixes, 'releases': {own: other, own + '.1': release(True)}}, own + '.1',
         state='resume', series=series, release_tag=own + '.1', run_attempt=2)
run_case({**fixes, 'releases': {own: other, own + '.1': release(False)}}, None, series=series, release_tag=own + '.1', run_attempt=2)
run_case(fixes, own + '.2', series=series, release_tag=own + '.2')
run_case({'releases': {tag: release(True, body='different build')}}, None)
run_case({'fail_operation': 'upload'}, None)
run_case({'corrupt_download': True}, None)
run_case({'wrong_revision': True}, None)

# Exercise both jobs with no shared checkout state. Only the live counter survives.
for case in ('ok','conflict','stale','tag_error','changed','wrong_kernel'):
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        env = fixture_env(base, {'kind':'小版本更新',case:True}, '6.18')
        number = resolve_number(base, env)['number']
        assert number=='26.1'
        lock = 'FIRMWARE_VERSION=25.12.2\nKERNEL_RELEASE=6.18.71-flippy-95+\n'
        receipt = dict(firmware=dict(FIRMWARE_VERSION='25.12.2'),kernel_series='6.18',
                       kernel=dict(release='bad' if case=='wrong_kernel' else '6.18.71-flippy-95+'))
        env.update(N1_LOCK=base64.b64encode(lock.encode()).decode(),
                   N1_RECEIPT=base64.b64encode(json.dumps(receipt).encode()).decode(),
                   PLANNED_NUMBER='26.2' if case=='changed' else number)
        output = base/'output'
        output.unlink()
        result = subprocess.run(['bash','-euc',numbering['run']],cwd=base,env=env,capture_output=True)
        assert (result.returncode==0)==(case=='ok'), (case,result.stderr)
        if case=='ok':
            assert output.read_text().splitlines()==['number=26.1','tag=immortalwrt-25.12.2-r26.1-6.18.71-flippy-95+']
            output.unlink()
        else:
            assert not output.exists()
        calls = [json.loads(line) for line in (base/'calls.jsonl').read_text().splitlines()]
        assert any('/git/refs' in c[1] for c in calls)==(case=='ok')
        assert any('/git/tags' in c[1] for c in calls)==(case in ('ok','tag_error'))
        env.update(GITHUB_RUN_ID='457')
        following = resolve_number(base,env)['number']
        assert following==('26.2' if case in ('ok','tag_error') else '26.1')

# sudo normally drops caller environment variables. Exercise the exact final
# verification command with a clean environment and a newer resolved lock.
package = (project / 'scripts/package-n1.sh').read_text().replace('\\\n', '')
handoff = 'source "$project/scripts/lib.sh"\nimages=("$project/input.img")\n' + \
          package[package.index('name="immortalwrt-'):]
with tempfile.TemporaryDirectory() as tmp:
    base = Path(tmp)
    fixture = base / 'project'
    (fixture / 'scripts').mkdir(parents=True)
    release_dir = fixture / 'dist/release'
    release_dir.mkdir(parents=True)
    (fixture / 'input.img').write_bytes(b'test N1 image')
    shutil.copytree(project / 'config', fixture / 'config')
    shutil.copy2(project / 'scripts/lib.sh', fixture / 'scripts/lib.sh')
    (fixture / 'scripts/verify-image.sh').write_text('''#!/bin/bash
set -eu
source "$(dirname "$0")/lib.sh"
printf '%s %s %s\\n' "$FIRMWARE_VERSION" "$KERNEL_RELEASE" "$PACKIT_COMMIT"
''')
    resolved = base / 'resolved.env'
    resolved.write_text('FIRMWARE_VERSION=25.12.3\nKERNEL_RELEASE=6.18.100-flippy-96+\nPACKIT_COMMIT=' + 'b' * 40 + '\n')
    tools = base / 'bin'
    tools.mkdir()
    sudo = tools / 'sudo'
    sudo.write_text('#!/bin/sh\nexec env -i PATH="$PATH" "$@"\n')
    sudo.chmod(0o755)
    env = {**os.environ, 'PATH': str(tools) + ':' + os.environ['PATH'],
           'project': str(fixture), 'N1_SYSTEM': 'immortalwrt',
           'N1_RESOLVED_ENV': str(resolved)}
    for revision, suffix in [('r24', '-r24'), ('r24.1', '-r24.1'), ('r24.10', '-r24.10'), ('local', '')]:
        env['GITHUB_RUN_NUMBER'] = '88' if suffix else ''
        env['N1_BUILD_NUMBER'] = revision[1:] if suffix else ''
        (fixture / 'dist/build-revision.txt').write_text(f'{revision} · 09ffd36\n')
        result = subprocess.run(['bash', '-euc', handoff], env=env, capture_output=True, text=True)
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == '25.12.3 6.18.100-flippy-96+ ' + 'b' * 40
        image = release_dir / f'immortalwrt-25.12.3{suffix}-6.18.100-flippy-96+.img.gz'
        digest = hashlib.sha256(image.read_bytes()).hexdigest()
        assert (release_dir / 'SHA256SUMS').read_text() == f'{digest}  {image.name}\n'
        image.unlink()
    env.update(GITHUB_RUN_NUMBER='88', N1_BUILD_NUMBER='24.1')
    for invalid in ('r24.2', 'R24.1'):
        (fixture / 'dist/build-revision.txt').write_text(f'{invalid} · 09ffd36\n')
        result = subprocess.run(['bash', '-euc', handoff], env=env, capture_output=True, text=True)
        assert result.returncode != 0 and not list(release_dir.glob('*.img.gz'))

print('6.18 releases, revision numbering, titles, image names, checksums and retries passed.')

# Simulate the boundary between manual builds and releases without contacting GitHub.
migration = workflow['jobs']['migration']
assert workflow['jobs']['revision']['needs'] == 'preflight'
assert workflow['jobs']['preflight']['needs'] == 'platform'
assert workflow['jobs']['build']['needs'] == ['preflight', 'revision']
probe = workflow['jobs']['preflight']['steps']
assert any(step.get('run') == 'bash scripts/build-rootfs.sh --preflight' for step in probe)
assert not any('resolve-upstreams.py' in step.get('run', '') for step in build_steps)
assert rootfs['env']['N1_MANIFEST_SHA256'] == '${{ needs.preflight.outputs.manifest }}'
assert upstream['env']['N1_LOCK'] == '${{ needs.preflight.outputs.lock }}'
assert upstream['env']['N1_RECEIPT'] == '${{ needs.preflight.outputs.receipt }}'
# Exercise the actual job outputs with separate workspaces and no runner cache.
with tempfile.TemporaryDirectory() as tmp:
    producer, consumer = Path(tmp) / 'preflight', Path(tmp) / 'build'
    (producer / '.work').mkdir(parents=True)
    (producer / 'dist').mkdir()
    lock = ''.join(line + '\n' for path in ('config/common.env', 'config/immortalwrt/build.env')
                   for line in (project / path).read_text().splitlines()
                   if line.startswith(('FIRMWARE_VERSION=', 'IMAGEBUILDER_', 'PACKIT_COMMIT=', 'KERNEL_VERSION=',
                                       'KERNEL_RELEASE=', 'KERNEL_SHA256='))) + 'CARBON_PACKAGE_VERSION=1.2.4-r1\n'
    (producer / '.work/resolved.env').write_text(lock)
    receipt = '{"kernel_series":"6.18"}'
    (producer / 'dist/resolved-upstreams.json').write_text(receipt)
    (producer / 'dist/preflight.sha256').write_text('a' * 64 + '\n')
    emit = next(step for step in probe if step.get('id') == 'inputs')
    env = dict(os.environ, GITHUB_OUTPUT=str(producer / 'output'))
    subprocess.run(['bash', '-euc', emit['run']], cwd=producer, env=env, check=True)
    values = dict(line.split('=', 1) for line in (producer / 'output').read_text().splitlines())
    assert values['manifest'] == 'a' * 64
    consumer.mkdir()
    (consumer / 'scripts').symlink_to(project / 'scripts')
    env.update(N1_LOCK=values['lock'], N1_RECEIPT=values['receipt'], N1_BUILD_NUMBER='26',
               GITHUB_OUTPUT=str(consumer / 'output'), GITHUB_WORKSPACE=str(consumer),
               GITHUB_ENV=str(consumer / 'env'))
    subprocess.run(['bash', '-euc', upstream['run']], cwd=consumer, env=env, check=True)
    assert (consumer / '.work/resolved.env').read_text() == lock
    assert (consumer / 'dist/resolved-upstreams.json').read_text() == receipt
    for key in ('N1_LOCK', 'N1_RECEIPT'):
        invalid = subprocess.run(['bash', '-euc', upstream['run']], cwd=consumer,
                                 env={**env, key: ''}, capture_output=True)
        assert invalid.returncode, key

assert 'GITHUB_STEP_SUMMARY' not in str(workflow)
assert 'n1-audit-' not in str(workflow)
assert migration['needs'] == 'build' and migration['runs-on'] == 'ubuntu-24.04-arm'
arm_steps = migration['steps']
verify = next(i for i, s in enumerate(arm_steps) if 'test_image_arm64.sh' in s.get('run', ''))
assert 'set -o pipefail' in arm_steps[verify]['run']
assert 'if' not in arm_steps[verify] and 'continue-on-error' not in arm_steps[verify]
uploads = [s for s in build_steps + arm_steps if 'upload-artifact@' in s.get('uses', '')]
firmware, report = [s for s in uploads if 'if' not in s]
assert firmware in build_steps and report in arm_steps[verify+1:]
assert firmware['with']['name'] == 'N1-ImmortalWrt-r${{ needs.revision.outputs.number }}-test'
assert report['with']['name'] == 'N1-ImmortalWrt-r${{ needs.build.outputs.number }}-arm64'
assert all(s['with']['retention-days'] == '7' for s in uploads)
assert sum('dist/release/' in s['with']['path'] for s in uploads) == 1
assert report['with']['path'] == '${{ runner.temp }}/arm64-report.txt'
assert 'cleanup' not in workflow['jobs']
assert next(s for s in arm_steps if 'download-artifact@' in s.get('uses', ''))['with']['artifact-ids'] == '${{ needs.build.outputs.artifact }}'
candidate_step = next(s for s in build_steps if s.get('id') == 'digest')
report_step = next(s for s in arm_steps[verify+1:] if s.get('id') == 'report')
assert 'register' not in workflow['jobs'] and workflow['permissions']['contents'] == 'read'
download = next(s for s in release_job['steps'] if 'CANDIDATE' in s.get('env', {}))
assert download['run'] == 'bash scripts/download-candidate.sh'
success_cases = ('valid', 'multiple', 'retry_arm')
for case in (*success_cases, 'legacy', 'rerun', 'expired', 'wrong_branch', 'failed', 'changed', 'wrong_number', 'invalid',
             'missing_report', 'missing_firmware', 'old_report', 'bad_report', 'wrong_id',
             'wrong_digest', 'wrong_image', 'corrupt_zip', 'duplicate', 'no_check'):
    with tempfile.TemporaryDirectory() as directory:
        base = Path(directory)
        env = fixture_env(base, {}, '6.18')
        revision = 'r26.1' if case == 'valid' else 'r26'
        label = f'immortalwrt-25.12.2-{revision}-6.18.68-flippy-95+'
        env.update(TAG=label, NUMBER=revision[1:], GITHUB_SHA=commit, KIND='小版本更新',
                   GITHUB_REPOSITORY=env['GH_REPO'], GITHUB_STEP_SUMMARY=str(base / 'summary'),
                   GITHUB_ENV=str(base / 'env'), CASE=case, GITHUB_RUN_ATTEMPT="1", CANDIDATE=revision)
        release_dir = base / 'dist/release'
        release_dir.mkdir(parents=True)
        image = release_dir / (label + '.img.gz')
        image.write_bytes(b'tested image')
        (base / 'dist/image-audit.txt').write_text('Project commit: ' + commit + '\n')
        (base / 'bin/gh').write_text(r'''#!/usr/bin/env python3
import json, os, sys, shutil
from pathlib import Path
args = sys.argv[1:]
path = args[1]
case = os.environ['CASE']
prefix = 'N1-ImmortalWrt-' + os.environ['CANDIDATE']
name = prefix + ('-456-1' if case == 'legacy' else '') + '-test'
if '/actions/artifacts?' in path:
    def record(run, filename=name, report=False):
        return dict(id=run*10+int(report), created_at=str(run), name=filename,
                    digest='sha256:'+os.environ['REPORT_HASH' if report else 'ZIP_HASH'],
                    expired=case=='expired' or (report and case=='old_report'),
                    workflow_run=dict(id=run, head_branch='main'))
    rows = [] if case=='missing_firmware' else [record(456)]
    if case not in ('missing_report','legacy'):
        rows.append(record(456, prefix+'-arm64', True))
    if case == 'duplicate':
        rows.append(rows[-1])
    if case in ('multiple','missing_firmware','missing_report','old_report'):
        rows.extend([record(455), record(457), record(458, prefix+'.1-test')])
    print(json.dumps(dict(artifacts=rows)))
elif path.endswith('/zip'):
    filename = {'4560': 'bundle.zip', '4561': 'report.zip'}[path.split('/')[-2]]
    sys.stdout.buffer.write(Path(filename).read_bytes())
elif '/runs/' in path:
    run = int(path.split('/')[-1])
    print(json.dumps(dict(id=run, path='.github/workflows/build.yml', event='workflow_dispatch',
        head_branch='other' if case=='wrong_branch' else 'main', run_attempt=2 if case in ('rerun','retry_arm') else 1,
        head_repository=dict(full_name=os.environ['GH_REPO']), head_sha=os.environ['GITHUB_SHA'],
        conclusion='failure' if case=='failed' or run == 457 else 'success')))
elif args[:3] == ['run', 'download', '456']:
    assert args[4] == name
    shutil.copytree('dist', 'firmware')
else:
    raise AssertionError(args)
''')
        (base/'dist/migration.tar').write_bytes(b'fixture')
        (release_dir/'SHA256SUMS').write_text(hashlib.sha256(image.read_bytes()).hexdigest()+'  '+image.name+'\n')
        subprocess.run(['bash', '-ec', candidate_step['run']], cwd=base, env=env, check=True)
        outputs = dict(line.split('=', 1) for line in (base / 'output').read_text().splitlines())
        if case == 'changed':
            image.write_bytes(b'other image')
        with zipfile.ZipFile(base/'bundle.zip', 'w') as z:
            for path in (base/'dist').rglob('*'):
                if path.is_file():
                    z.write(path, path.relative_to(base/'dist'))
        env['ZIP_HASH'] = hashlib.sha256((base/'bundle.zip').read_bytes()).hexdigest()
        if case == 'corrupt_zip':
            (base/'bundle.zip').write_bytes(b'truncated')
        env.update(FIRMWARE_ID='4569' if case=='wrong_id' else '4560',
                   FIRMWARE_DIGEST='0'*64 if case=='wrong_digest' else env['ZIP_HASH'],
                   IMAGE_SHA256='1'*64 if case=='wrong_image' else outputs['sha256'])
        if case == 'retry_arm':
            env.update(GITHUB_RUN_ATTEMPT='2', FIRMWARE_DIGEST='sha256:'+env['ZIP_HASH'])
        audit = 'ARM64 test passed\n'
        if case != 'no_check':
            audit += f'dist/release/{image.name}: OK\n'
        (base/'dist/migration-audit.txt').write_text(audit)
        subprocess.run(['bash', '-ec', report_step['run']], cwd=base, env=env, check=True)
        if case == 'bad_report':
            (base/'arm64-report.txt').write_text('wrong run\n')
        with zipfile.ZipFile(base/'report.zip', 'w') as z:
            z.write(base/'arm64-report.txt','arm64-report.txt')
        (base/'arm64-report.txt').unlink()
        env['REPORT_HASH'] = hashlib.sha256((base/'report.zip').read_bytes()).hexdigest()
        if case == 'wrong_number':
            env['CANDIDATE'] = 'r27'
        if case == 'invalid':
            env['CANDIDATE'] = 'r26-rc1'
        result = subprocess.run(['bash', str(project / 'scripts/download-candidate.sh')],
                                cwd=base, env=env, capture_output=True, text=True)
        assert (result.returncode == 0) == (case in success_cases), (case, result.stderr)
        if case in success_cases:
            assert f'RELEASE_TAG={label}' in (base / 'env').read_text().splitlines()
        else:
            assert not (base / 'env').exists()
print('Candidate registration, download and rejection checks passed.')
