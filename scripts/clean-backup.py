#!/usr/bin/env python3
"""Check backup and restore results before reporting success."""
from pathlib import Path
import sys
p = Path(sys.argv[1])
s = p.read_text()
s = s.replace('#!/bin/bash\n', '#!/bin/bash\n# SPDX-FileCopyrightText: 2026 SpadesV (backup checks)\n', 1)
# gen_fstab regenerates the /rom mount entry independently of the installer.
assert s.count('ZSTD_LEVEL=6\n') == 1, 'Unknown backup root compression setting'
s = s.replace('ZSTD_LEVEL=6\n', 'ZSTD_LEVEL=1\n')
a = s.index('# Customize backup list\n')
b = s.index('\nerror_msg() {', a)
s = s[:a] + '''mkdir -p /var/lock || exit 1
exec 9>>/var/lock/n1-upgrade.guard || exit 1
flock -n 9 || { echo "系统维护任务正在进行，请稍后再试" >&2; exit 1; }
if [[ -e "$BACKUP_DIR/.n1-restore" || -L "$BACKUP_DIR/.n1-restore" ]]; then
    echo '配置恢复未完成。请勿重启设备，请检查 /.reserved/.n1-restore。' >&2
    exit 1
fi
''' + s[b:]
assert s.count('    echo "${BACKUP_LIST}"') == 1
s = s.replace('    echo "${BACKUP_LIST}"', '    exec /usr/libexec/n1/backup discover')
a = s.index('    eval tar czf "${BACKUP_FILE}" "${BACKUP_LIST}" 2>/dev/null\n')
b = s.index('\n}\n', a)
s = s[:a] + '''    manifest=$(mktemp) || exit 1
    trap 'rm -f -- "$manifest"' EXIT
    temporary=$(mktemp "${BACKUP_FILE}.tmp.XXXXXX") || error_msg "备份保存失败"
    trap 'rm -f -- "$manifest" "$temporary"' EXIT
    /usr/libexec/n1/backup discover >"$manifest" || exit 1
    if ! (umask 077; tar --no-recursion --hard-dereference -czpf "$temporary" --verbatim-files-from -T "$manifest"); then
        error_msg "备份失败，原备份未覆盖"
    fi
    tar tzf "$temporary" >/dev/null || error_msg "备份完整性检查失败"
    mv -fT "$temporary" "$BACKUP_FILE" || error_msg "备份保存失败"
    sync || error_msg "备份同步失败"
    echo "备份已保存至 [ ${BACKUP_FILE} ]，请下载并妥善保管。"
    exit 0''' + s[b:]
old = '        tar xzf "${BACKUP_FILE}" 2>/dev/null && sync\n'
assert s.count(old) == 1
s = s.replace(old, '''        n1_restore_config \\
            --exclude='./etc/amlogic_backup_list.conf' --exclude='etc/amlogic_backup_list.conf' \\
            --exclude='./etc/fstab' --exclude='etc/fstab' \\
            --exclude='./etc/config/fstab' --exclude='etc/config/fstab' \\
            --exclude='./etc/rc.local*' --exclude='etc/rc.local*' \\
            --exclude='./etc/rc.common' --exclude='etc/rc.common' \\
            --exclude='./etc/rc.d/*' --exclude='etc/rc.d/*' \\
            --exclude='./boot/*' --exclude='boot/*' \\
            --exclude='./etc/n1-build/*' --exclude='etc/n1-build/*' \\
            --exclude='./usr/*' --exclude='usr/*' \\
            --exclude='./bin/*' --exclude='bin/*' \\
            --exclude='./sbin/*' --exclude='sbin/*' \\
            --exclude='./lib/*' --exclude='lib/*' \\
            --exclude='./etc/init.d/*' --exclude='etc/init.d/*' \\
            --exclude='./etc/uci-defaults/*' --exclude='etc/uci-defaults/*' \\
            || exit 1
        if [[ "$restore_file" != "$BACKUP_FILE" ]]; then
            rm -f "$restore_file" || error_msg "无法清理已恢复的备份"
            trap - EXIT
            if [[ -n "${N1_RESTORE_SHA256:-}" ]]; then
                # Another browser may already have uploaded its own archive.
                /usr/libexec/n1/backup discard "$N1_RESTORE_SHA256" >/dev/null 2>&1 || true
            else
                rm -f "$candidate" || error_msg "无法清理已恢复的备份"
            fi
        fi
''')
# An explicitly uploaded archive takes priority over an older data-partition copy.
old = '''    [ -f "/tmp/upload/${BACKUP_NAME}" ] && mv -f "/tmp/upload/${BACKUP_NAME}" ${BACKUP_FILE}
    [ -f "/mnt/${EMMC_NAME}${PARTITION_NAME}4/${BACKUP_NAME}" ] && mv -f "/mnt/${EMMC_NAME}${PARTITION_NAME}4/${BACKUP_NAME}" ${BACKUP_FILE}
'''
assert s.count(old) == 1
s = s.replace(old, '''    local candidate="$BACKUP_FILE" restore_file="$BACKUP_FILE" tmp
    if [[ -n "${N1_RESTORE_SHA256:-}" ]]; then
        # Never fall back to an unrelated local archive for a LuCI request.
        candidate=/tmp/n1-config.tar.gz
        [[ -f "$candidate" ]] || error_msg "未找到有效的上传归档"
    elif [ -f "/tmp/upload/${BACKUP_NAME}" ]; then
        candidate="/tmp/upload/${BACKUP_NAME}"
    elif [ -f "/mnt/${EMMC_NAME}${PARTITION_NAME}4/${BACKUP_NAME}" ]; then
        candidate="/mnt/${EMMC_NAME}${PARTITION_NAME}4/${BACKUP_NAME}"
    fi
    if [[ "$candidate" == "$BACKUP_FILE" ]]; then
        /usr/libexec/n1/backup check-local >/dev/null || error_msg "备份文件校验失败，未执行恢复"
    else
        # Verify a private copy on the destination filesystem before the
        # atomic rename. A bad upload must not replace the last good backup.
        [[ ! -L "$candidate" ]] || error_msg "备份文件校验失败，未执行恢复"
        tmp=$(mktemp "${BACKUP_FILE}.XXXXXX") || error_msg "上传备份保存失败"
        trap 'rm -f -- "$tmp"' EXIT
        cp "$candidate" "$tmp" || error_msg "上传备份保存失败"
        # Verify the exact bytes tar will read, under the maintenance lock.
        /usr/libexec/n1/backup check-local "$tmp" ${N1_RESTORE_SHA256:+"$N1_RESTORE_SHA256"} >/dev/null ||
            error_msg "备份文件校验失败，未执行恢复"
        restore_file="$tmp"
    fi
''')
old = '    if [ -f "${BACKUP_FILE}" ]; then'
assert s.count(old) == 1
s = s.replace(old, '    if [ -f "$restore_file" ]; then')
old = '        sleep 3\n        reboot\n        exit 0\n'
assert s.count(old) == 1
s = s.replace(old, '''        if [[ "${N1_BACKUP_NO_REBOOT:-0}" != 1 ]]; then
            echo "设备即将重启。"
            sleep 3
            reboot
        fi
        exit 0
''')
# Keep progress out of LuCI restore errors. Only the standalone command
# schedules its own reboot. Send failures to stderr for rpcd callers.
messages = {
    'echo -e " [ERROR] ${1}"': """printf '%s\\n' "$1" >&2""",
    'echo -n "Backup config files ... "': 'echo "正在备份配置…"',
    'echo -n "restore config files ... "': '[[ "${N1_BACKUP_NO_REBOOT:-0}" == 1 ]] || echo "正在恢复配置…"',
    'echo "Successful recovery. Will start automatically, please refresh later!"':
        'echo "配置已恢复。"',
    '"Cannot find the root partition!"': '"找不到根分区。"',
    '"Unable to recognize the disk type of ${ROOT_PTNAME}!"': '"无法识别磁盘类型：${ROOT_PTNAME}"',
    '"The backup file [ ${BACKUP_FILE} ] not found!"': '"找不到备份文件：${BACKUP_FILE}"',
}
for old, new in messages.items():
    assert old in s, f'Unknown backup message: {old}'
    s = s.replace(old, new)
# Keep the help in sync with the pinned Flippy option dispatcher.
options = {
    'b': ('backup', '备份配置'),
    'r': ('restore', '恢复配置并重启'),
    'g': ('gen_fstab', '生成挂载配置'),
    'p': ('print_list', '显示备份文件列表'),
    'l': ('list_snapshot', '列出快照'),
    'c': ('create_snapshot', '创建快照'),
    'R': ('restore_snapshot', '恢复快照'),
    'd': ('delete_snapshot', '删除快照'),
    'm': ('migrate_snapshot', '迁移快照'),
    's': ('snapshot_help', '查看快照帮助'),
    'h': ('help', '显示帮助'),
    'q': ('quit', '退出'),
}
dispatcher = s[s.index("getopts 'brgplcRmsdhq' opts"):]
start = s.index('print_help() {')
end = s.index('\nmenu() {', start)
lines = ['print_help() {', '    echo "用法：openwrt-backup [选项]"']
for flag, (action, label) in options.items():
    assert f'{flag} | {action})' in dispatcher
    lines.append(f"    printf '  -{flag}  %s\\n' \"{label}\"")
s = s[:start] + '\n'.join(lines + ['    exit 0', '}', '']) + s[end:]
helper = Path(__file__).with_name('restore-config.sh').read_text()
assert s.count('\ngen_fstab() {') == 1
assert '        cd /\n        n1_restore_config' in s
s = s.replace('        cd /\n        n1_restore_config', '        cd / || exit 1\n        n1_restore_config')
s = s.replace('\ngen_fstab() {', '\n' + helper + '\ngen_fstab() {')
p.write_text(s)
