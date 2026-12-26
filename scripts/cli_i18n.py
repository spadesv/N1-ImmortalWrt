#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Localize quoted N1 messages in the finalized maintenance scripts."""
import json
import re
import subprocess
import sys
from pathlib import Path

FILES = ('sbin/firstboot', 'usr/sbin/n1-install', 'usr/sbin/openwrt-install-amlogic',
         'usr/sbin/openwrt-backup', 'usr/libexec/n1/backup', 'usr/libexec/n1/upgrade',
         'usr/libexec/n1/packages.sh', 'usr/libexec/n1/upgrade-device.sh')
HELPER = """n1_text() {
    case "${N1_LANG:-zh-cn}" in
        en|en-*|en_*) printf '%s' "$2" ;;
        *) printf '%s' "$1" ;;
    esac
}
"""
LITERAL = re.compile(r"""(['"])([^'"\n]*[一-鿿][^'"\n]*)\1""")
PARAM = re.compile(r'\$(?:\(\([0-9a-z_+()/]+\)\)|\{\w+\}|\w+)|%s|\\n')


def localize(source, messages):
    def translate(match):
        quote, zh = match.groups()
        en = messages[zh]
        # Allow only the substitutions already present in the source.
        if PARAM.findall(en) != PARAM.findall(zh) or re.search(
                r"""['"$`%\\\n]""", PARAM.sub('', en)):
            raise ValueError(f'Invalid translation: {zh}')
        return f'"$(n1_text {match[0]} {quote}{en}{quote})"'

    first, body = source.split('\n', 1)
    if not first.startswith('#!'):
        raise ValueError('Missing interpreter')
    return first + '\n' + HELPER + LITERAL.sub(translate, body)


if __name__ == '__main__':
    catalog = Path(__file__).resolve().parents[1] / 'config/cli-i18n.json'
    messages = json.loads(catalog.read_text())
    for name in FILES:
        target = Path(sys.argv[1]) / name
        code = localize(target.read_text(), messages)
        shell = 'sh' if code.startswith('#!/bin/sh\n') else 'bash'
        subprocess.run([shell, '-n'], input=code, text=True, check=True)
        target.write_text(code)
