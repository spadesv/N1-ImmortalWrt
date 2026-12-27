#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
# SPDX-FileCopyrightText: 2026 SpadesV
"""Reserve IMM revisions on main and authenticate the original build at release."""
import argparse
import base64
import json
import os
import re
import subprocess
from pathlib import Path
from urllib.parse import quote

from build_metadata import read_settings

STATE_PATH = 'config/immortalwrt/revision-state.json'
NUMBER = r'[1-9][0-9]*(?:\.[1-9][0-9]*)?'
PREFIX = r'immortalwrt-[0-9]+\.[0-9]+\.[0-9]+-'
TAG = re.compile(PREFIX + r'r(' + NUMBER + r')-6\.18\.[0-9]+-flippy-[0-9]+\+o?')
LEGACY = re.compile(PREFIX + r'6\.18-[0-9]{8}-r(' + NUMBER + r')')
MAJOR, MINOR = '大版本更新', '小版本更新'


def require(ok, message):
    if not ok:
        raise ValueError(message)


def pair(number):
    require(re.fullmatch(NUMBER, number), '固件编号无效')
    major, _, minor = number.partition('.')
    return int(major), int(minor or 0)


def tag_number(name):
    match = TAG.fullmatch(name) or LEGACY.fullmatch(name)
    return match[1] if match else None


def message(number, run, commit):
    kind = MINOR if '.' in number else MAJOR
    return f'{kind}\n\nWorkflow run: {run}\nSource: {commit}'


def api(path, *args):
    return subprocess.check_output(['gh', 'api', f"repos/{os.environ['GH_REPO']}/{path}", *args], text=True)


def inventory(resource):
    raw = api(resource + '?per_page=100', '--paginate')
    pages = json.loads(subprocess.check_output(['jq', '-s', '.'], input=raw, text=True))
    require(pages and all(isinstance(p, list) for p in pages), '无法核对版本记录')
    return [item for page in pages for item in page]


def validate(data):
    require(set(data) == {'number', 'source', 'run', 'tag'}
            and re.fullmatch('[0-9a-f]{40}', data['source'])
            and re.fullmatch('[1-9][0-9]*', data['run'])
            and TAG.fullmatch(data['tag']) and tag_number(data['tag']) == data['number']
            and pair(data['number']) >= (26, 0), '固件编号记录无效')


def read_state():
    item = json.loads(api(f'contents/{STATE_PATH}?ref=main'))
    require(item['type'] == 'file' and item['path'] == STATE_PATH and item['encoding'] == 'base64'
            and re.fullmatch('[0-9a-f]{40}', item['sha']), '无法读取 main 上的编号记录')
    data = json.loads(base64.b64decode(''.join(item['content'].splitlines()), validate=True))
    validate(data)
    return data, item['sha']


def persist(previous, sha, data):
    validate(data)
    require(pair(data['number']) > pair(previous['number']), '固件编号必须递增')
    encoded = base64.b64encode((json.dumps(data, sort_keys=True) + '\n').encode()).decode()
    result = json.loads(api('contents/' + STATE_PATH, '--method', 'PUT', '-f', 'branch=main',
                            '-f', 'sha=' + sha, '-f', 'message=分配固件编号 r' + data['number'],
                            '-f', 'content=' + encoded))
    updated = result['content']['sha']
    require(updated != sha and read_state() == (data, updated), '固件编号回读校验失败')


def next_number(names, previous, kind):
    require(kind in (MAJOR, MINOR), '更新类型无效')
    used = [pair(previous)]
    used.extend(pair(n) for name in names if (n := tag_number(name)))
    major, minor = max(used)
    return str(major + 1) if kind == MAJOR else f'{major}.{minor + 1}'


def reserve(plan):
    env = os.environ
    require(env['GITHUB_EVENT_NAME'] == 'workflow_dispatch' and env['GITHUB_REF'] == 'refs/heads/main'
            and env['GITHUB_RUN_ATTEMPT'] == '1', '请从 main 发起新的固件构建')
    commit, run = env['GITHUB_SHA'], env['GITHUB_RUN_ID']
    previous, sha = read_state()
    require(previous['run'] != run and re.fullmatch('[0-9a-f]{40}', commit)
            and re.fullmatch('[1-9][0-9]*', run), '构建记录重复或无效')
    names = [x['name'] for x in inventory('tags')] + [x['tag_name'] for x in inventory('releases')]
    number = next_number(names, previous['number'], env['UPDATE_TYPE'])
    output = f'number={number}\n'
    if not plan:
        require(number == env['PLANNED_NUMBER'], '预检后编号已变化，请重新构建')
        cfg = read_settings(Path('.work/resolved.env'))
        receipt = json.loads(Path('dist/resolved-upstreams.json').read_text())
        version, kernel = cfg['FIRMWARE_VERSION'], cfg['KERNEL_RELEASE']
        require(receipt['firmware']['FIRMWARE_VERSION'] == version and receipt['kernel']['release'] == kernel
                and receipt['kernel_series'] == '6.18', '预检版本不一致')
        tag = f'immortalwrt-{version}-r{number}-{kernel}'
        # Commit the counter first. A failed tag creation must never recycle a number.
        persist(previous, sha, dict(number=number, source=commit, run=run, tag=tag))
        obj = json.loads(api('git/tags', '--method', 'POST', '-f', 'tag=' + tag,
                             '-f', 'message=' + message(number, run, commit),
                             '-f', 'object=' + commit, '-f', 'type=commit'))
        require(re.fullmatch('[0-9a-f]{40}', obj['sha']) and obj['tag'] == tag
                and obj['object']['sha'] == commit and obj['object']['type'] == 'commit', '标签对象无效')
        ref = json.loads(api('git/refs', '--method', 'POST', '-f', 'ref=refs/tags/' + tag,
                             '-f', 'sha=' + obj['sha']))
        require(ref['ref'] == 'refs/tags/' + tag and ref['object']['sha'] == obj['sha'], '标签创建失败')
        output += f'tag={tag}\n'
    with open(env['GITHUB_OUTPUT'], 'a') as stream:
        stream.write(output)
    print(('预计使用' if plan else '已分配') + '固件编号 r' + number)


def release_state():
    env = os.environ
    tag, run, commit = env['RELEASE_TAG'], env['BUILD_RUN_ID'], env['BUILD_SHA']
    match = TAG.fullmatch(tag)
    require(match and re.fullmatch('[1-9][0-9]*', run) and re.fullmatch('[0-9a-f]{40}', commit),
            '待发布固件信息无效')
    number = match[1]
    tags = [t['name'] for t in inventory('tags') if tag_number(t['name']) == number]
    require(tags == [tag], '构建标签缺失或编号重复')
    ref = json.loads(api('git/ref/tags/' + quote(tag, safe='')))
    obj = ref['object']
    require(ref['ref'] == 'refs/tags/' + tag and obj['type'] == 'tag'
            and re.fullmatch('[0-9a-f]{40}', obj['sha']), '无法确认构建标签')
    record = json.loads(api('git/tags/' + obj['sha']))
    require(record['sha'] == obj['sha'] and record['tag'] == tag
            and record['object']['type'] == 'commit' and record['object']['sha'] == commit
            and record['message'].strip() == message(number, run, commit), '标签与测试包来源不一致')
    state = 'create'
    for item in inventory('releases'):
        n = tag_number(item['tag_name'])
        if n and not item['draft'] and not item['prerelease']:
            require(pair(n) < pair(number), '同一编号或更高版本已发布')
        if n == number:
            marker = f"<!-- n1-build: {env['FIRMWARE_ARTIFACT']} -->"
            require(state == 'create' and item['tag_name'] == tag and item['draft']
                    and not item['prerelease'] and item['target_commitish'] in (commit, 'main')
                    and marker in (item.get('body') or ''), '该编号已被其他版本占用')
            state = 'resume'
    return state


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['plan', 'reserve', 'release'])
    action = parser.parse_args().action
    if action == 'release':
        print(release_state())
    else:
        reserve(action == 'plan')
