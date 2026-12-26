#!/usr/bin/env python3
"""Adapt the pinned N1 installer for verified factory-only installation."""
from pathlib import Path
import re
import sys
sys.path.insert(0, str(Path(__file__).resolve().parent))
import n1_layout


def clean(source):
    def replace(old, new):
        nonlocal source
        assert source.count(old) == 1, f'Unknown installer layout: {old[:70]}'
        source = source.replace(old, new)

    a = source.index('        cat >etc/docker/daemon.json <<EOF\n')
    b = source.index('        echo "Edit configuration file ..."\n', a)
    source = source[:a] + source[b:]
    replace('        ln -sf ../init.d/dockerd S99dockerd\n', '')
    replace('mkdir -p /mnt/${EMMC_NAME}p4/docker /mnt/${EMMC_NAME}p4/AdGuardHome/data\n', '')
    replace('#!/bin/bash\n', '#!/bin/bash\n# SPDX-FileCopyrightText: 2026 SpadesV (N1 adaptations)\nset -o pipefail\n')
    # Direct calls cannot bypass confirmation and factory checks in the frontend.
    anchor = '# Encountered a serious error, abort the script execution\n'
    replace(anchor, '''if [[ "${N1_FACTORY_INSTALL:-}" != 1 ]]; then
    echo '请使用 emmc 命令安装。' >&2
    exit 1
fi

''' + anchor)
    # Discard the generic multi-board geometry. Keep only the known fdisk protocol.
    a = source.index('# Delete old partition if exists')
    b = source.index('cat >>/tmp/fdisk.script <<EOF', a)
    assert source[b:].split('EOF')[1].split() == (
        'n p 1 $start1 $end1 n p 2 $start2 $end2 n p 3 $start3 $end3 '
        'n p $start4 $end4 t 1 c t 2 83 t 3 83 t 4 83 w').split()
    source = source[:a] + '# Delete old partition if exists\n' + source[b:]
    layout = n1_layout.emmc()
    replace(next(line for line in source.splitlines() if line.startswith('EMMC_SIZE=')),
            '''EMMC_SIZE=$(lsblk -bdnr -o SIZE "$EMMC_DEVPATH") || error_msg "eMMC 容量读取失败"
[[ "$EMMC_SIZE" =~ ^[1-9][0-9]{0,11}$ ]] || error_msg "eMMC 容量读取失败"''')
    replace('# backup old bootloader\n', '''# N1 installation preflight
[[ "$AMLOGIC_SOC" == s905d && "$SHARED_FSTYPE" == btrfs ]] || error_msg "不支持的安装分区布局"
# Raw output avoids the column padding in lsblk's default table.
n1_log_sec=$(lsblk -bdnr -o LOG-SEC "$EMMC_DEVPATH") || error_msg "无法读取 eMMC 逻辑扇区大小"
[[ "$n1_log_sec" =~ ^[1-9][0-9]*$ ]] || error_msg "无法读取 eMMC 逻辑扇区大小"
[[ "$n1_log_sec" == 512 ]] || error_msg "仅支持逻辑扇区大小为 512 字节的 eMMC"
''' + layout + '''source /usr/libexec/n1/install-checks.sh || error_msg "出厂归档管理工具缺失"
echo "校验固件并检查安装空间…"
n1_kernel=$(uname -r) || error_msg "内核版本读取失败"
n1_digest=$(n1_factory_install_plan /.factory / "$n1_kernel" "$((end4-start4+1))" "$K510" "$((end2-start2+1))" "$((end1-start1+1))") ||
    error_msg "出厂归档校验失败或分区容量不足"
echo "固件校验通过，安装空间充足。"

# N1: preserve existing eMMC bootloader by default.
[[ -z "$MAINLINE_UBOOT" ]] || error_msg "不支持的引导配置"
if [[ "${N1_WRITE_VENDOR_BOOTLOADER:-0}" == 1 ]]; then
    [[ $ANDROID_UBOOT == /lib/u-boot/u-boot-2015-phicomm-n1.bin ]] &&
        n1_vendor_ok "$ANDROID_UBOOT" &&
        command cp "$ANDROID_UBOOT" /var/lock/n1-install/vendor.bin &&
        n1_vendor_ok /var/lock/n1-install/vendor.bin || error_msg "厂商引导文件缺失或校验失败，已停止安装。"
else
    ANDROID_UBOOT=""
fi
n1_disk_plan "$EMMC_DEVPATH" "$EMMC_SIZE" >/tmp/fdisk.script || error_msg "eMMC 分区表、分区边界或内核识别结果异常，已停止安装。"

# backup old bootloader
''')
    replace('EMMC_DEVPATH="/dev/${EMMC_NAME}"\n', '''EMMC_DEVPATH="/dev/${EMMC_NAME}"
[[ "$EMMC_DEVPATH" == "${N1_EMMC_DEVICE:?}" ]] || error_msg "目标 eMMC 与确认设备不一致"
[[ "$(cat /var/lock/n1-install/target 2>/dev/null)" == "$EMMC_NAME" ]] || error_msg "安装自动挂载保护未启用"
''')
    source = n1_layout.assign(source, 'ZSTD_LEVEL', 1, quoted=True)
    assert 'mount -t btrfs -o compress=zstd:${ZSTD_LEVEL} /dev/${EMMC_NAME}p2' in source
    assert 'UUID=${ROOTFS1_UUID} / btrfs compress=zstd:${ZSTD_LEVEL} 0 1' in source
    assert "option options 'compress=zstd:${ZSTD_LEVEL}'" in source
    assert 'rootflags=compress=zstd:${ZSTD_LEVEL}' in source
    a = source.index('#Mainline U-BOOT detection')
    b = source.index('# fix wifi macaddr', a)
    source = source[:a] + '''if [[ "${N1_WRITE_VENDOR_BOOTLOADER:-0}" == 1 ]]; then
    echo "正在写入厂商引导程序：${ANDROID_UBOOT}"
    n1_write_vendor /var/lock/n1-install/vendor.bin "$EMMC_DEVPATH" || error_msg "厂商引导写入或回读校验失败"
else
    n1_boot_matches /root/BackupOldBootloader.img "$EMMC_DEVPATH" ||
        error_msg "原有引导程序校验失败，已停止安装。"
    echo "Did not change the original bootloader."
fi
''' + source[b:]
    for name in ('ROOT_NAME', 'BOOT_NAME', 'install_emmc'):
        old = next(x for x in source.splitlines() if x.startswith(name+'='))
        if name == 'install_emmc':
            replace(old, r'''install_emmc=$(lsblk -nr -o NAME | sed -nE 's/^(mmcblk[0-9]+)boot0$/\1/p') || error_msg "未找到内置 eMMC。"''')
        else:
            mount = '/' if name == 'ROOT_NAME' else '/boot'
            replace(old, name + '''=$(awk '$2=="''' + mount + '''" {print $1}' /proc/mounts)''')
    replace('if lsblk -l |', 'if lsblk -nr -o NAME |')
    replace('partition_name=$(df "${path}" | awk \'NR==2 {print $1}\' | awk -F \'/\' \'{print $3}\')',
            '''partition_name=$(awk -v path="$path" '$2==path {print $1}' /proc/mounts)
        partition_name=${partition_name##*/}''')
    replace('if [[ ! -f "/root/BackupOldBootloader.img" ]]; then',
            '''[[ ! -e /root/BackupOldBootloader.img && ! -L /root/BackupOldBootloader.img ]] ||
    error_msg "引导备份文件异常，已停止安装。"
if [[ ! -f "/root/BackupOldBootloader.img" ]]; then''')
    replace('    echo "Backup bootloader complete."', '''    [[ $(stat -c %s /root/BackupOldBootloader.img) == 4194304 ]] &&
        n1_boot_matches /root/BackupOldBootloader.img "$EMMC_DEVPATH" ||
        error_msg "引导备份文件异常，已停止安装。"
    echo "Backup bootloader complete."''')
    # Never guess by mountpoint names.
    a = source.index('swapoff -a\n')
    b = source.index('# Delete old partition if exists', a)
    source = source[:a] + '''source /usr/libexec/n1/mounts.sh || error_msg "挂载检查工具缺失"
n1_unmount_target() {
    n1_unmount_device "/dev/${EMMC_NAME}" || error_msg "目标分区卸载或挂载核验失败，已停止安装"
}
n1_mount_matches() {
    local device="/dev/${EMMC_NAME}p$1" target="/mnt/${EMMC_NAME}p$1"
    awk -v device="$device" -v target="$target" -v fs="$2" '
        $2 == target {
            count++
            if ($1 == device && $3 == fs && $4 ~ /(^|,)rw(,|$)/) valid++
        }
        END { exit !(count == 1 && valid == 1) }
    ' /proc/mounts
}
swapoff -a || error_msg "无法停用交换分区"
n1_unmount_target
p=$(grep -c "^d$" /tmp/fdisk.script)
echo "重建 eMMC 分区（原有分区：$p）…"

''' + source[b:]
    # Require the exact source, destination, filesystem and write mode.
    for number, fs in [('1', 'vfat'), ('2', 'btrfs')]:
        replace('    mnt=$(lsblk -l -o MOUNTPOINT | grep /mnt/${EMMC_NAME}p' + number + ')',
                f'    mnt=""\n    if n1_mount_matches {number} {fs}; then mnt=mounted; fi')
    # Capture interactive fdisk chatter, not errors. Preserve diagnostics and
    # stop if the kernel did not observe the exact planned partition layout.
    replace('fdisk /dev/${EMMC_NAME} </tmp/fdisk.script 2>/dev/null\nif [ $? -ne 0 ]; then\n',
            'if ! fdisk_output=$(fdisk /dev/${EMMC_NAME} </tmp/fdisk.script 2>&1); then\n    printf "%s\\n" "$fdisk_output" >&2\n')
    # Partition changes and formatting both generate hotplug events. Check
    # again before writes, even with the frontend's target mount guard active.
    replace('echo "Partition complete."\n', '''n1_unmount_target
starts=("$start1" "$start2" "$start3" "$start4")
ends=("$end1" "$end2" "$end3" "$end4")
for part in 1 2 3 4; do
    node="/sys/class/block/${EMMC_NAME}p$part"
    actual_start=$(cat "$node/start") || error_msg "分区起始位置读取失败"
    actual_size=$(cat "$node/size") || error_msg "分区容量读取失败"
    [[ "$actual_start" == "${starts[part-1]}" &&
       "$actual_size" == "$((ends[part-1]-starts[part-1]+1))" ]] ||
        error_msg "分区布局与预期不一致，已停止安装"
done
echo "Partition complete."
''')
    replace('        rm -rf /boot/\'System Volume Information/\'\n', '')
    replace('        (cd /boot && tar cf - .) | tar xf -\n',
            '        tar -xzpf /.factory/boot.tar.gz || error_msg "出厂启动文件解压失败"\n        sha256sum -c /.factory/boot-files.sha256 >/dev/null || error_msg "启动文件校验失败"\n')
    a = source.index('        COPY_SRC=')
    b = source.index('        echo "Copy complete."', a)
    source = source[:a] + '''        echo "正在写入系统文件…"
        tar -xzpf /.factory/rootfs.tar.gz || error_msg "出厂系统解压失败"
        sha256sum -c /.factory/system-files.sha256 >/dev/null || error_msg "系统文件校验失败"
        echo "$n1_digest" >etc/n1-build/factory.ref || error_msg "保存出厂校验清单失败"
        # eMMC already has four partitions; do not run USB expansion again.
        cp -f etc/rc.local.orig etc/rc.local || error_msg "启动配置生成失败"
        rm -f etc/first_run.sh etc/part_size etc/rc.local.orig
        rm -f etc/dropbear/dropbear_*_host_key etc/ssh/ssh_host_* etc/uhttpd.crt etc/uhttpd.key etc/urandom.seed
        sync || error_msg "系统文件写入失败"
''' + source[b:]
    # The factory boot archive determines the image format, not a modified USB kernel.
    replace('K510="1"\n', 'K510="${N1_FACTORY_K510:?}"\n')
    replace('[[ "$(hexdump -n 15 -x "/boot/zImage" 2>/dev/null | head -n 1 | awk \'{print $7}\')" == "0108" ]] && K510="0"\n', '')
    replace('    dd if=/dev/zero of=/dev/${EMMC_NAME} bs=512 count=1 && sync\n', '')
    a = source.index('        cd /mnt/${EMMC_NAME}p2/etc/rc.d\n')
    b = source.index('        cd /mnt/${EMMC_NAME}p2/etc\n', a)
    source = source[:a] + source[b:]
    # Critical operations have explicit errors; do not add blanket set -e to legacy loops.
    lines = []
    for line in source.splitlines():
        stripped = line.strip()
        if stripped.startswith('mkfs.'):
            lines.append('n1_unmount_target')
        if re.match(r'^(mkfs\.|dd |cp |mv |mkdir |ln |btrfs subvolume create |btrfs subvolume snapshot )', stripped) and 'error_msg' not in line:
            line += ' || error_msg "安装写入步骤失败"'
        if stripped.startswith('cd '):
            if line.rstrip().endswith('&&'):
                line = line.rstrip()[:-2].rstrip()
            line += ' || error_msg "无法进入目标目录"'
        if stripped == 'sync':
            line += ' || error_msg "写入同步失败"'
        if stripped in ('uEnv.txt', 'extlinux/extlinux.conf'):
            line += ' || error_msg "启动参数写入失败"'
        if re.match(r'^cat >fstab <<EOF$', stripped):
            line += ' || error_msg "挂载配置写入失败"'
        lines.append(line)
    source = '\n'.join(lines) + '\n'
    # Confirm copied boot UUID and initial snapshot before reporting success.
    replace('        echo "complete."\n        cd / || error_msg "无法进入目标目录"\n        umount -f /mnt/${EMMC_NAME}p1',
            '''        grep -Fq "root=UUID=${ROOTFS1_UUID}" uEnv.txt || error_msg "启动 UUID 核验失败"
        grep -Eq '^APPEND=.*rootflags=compress=zstd:1( |$)' uEnv.txt || error_msg "启动参数写入失败"
        echo "complete."
        cd / || error_msg "无法进入目标目录"
        umount -f /mnt/${EMMC_NAME}p1''')
    replace('        sync || error_msg "写入同步失败"\n\n        cd / || error_msg "无法进入目标目录"\n        umount -f /mnt/${EMMC_NAME}p2',
            '''        btrfs property get -ts .snapshots/etc-000 ro | grep -qx 'ro=true' || error_msg "初始快照核验失败"
        sync || error_msg "根分区同步失败"
        btrfs device stats -c . || error_msg "根分区存在文件系统错误"
        grep -Fxq "UUID=${ROOTFS1_UUID} / btrfs compress=zstd:1 0 1" etc/fstab &&
            grep -Eq "^[[:space:]]*option options 'compress=zstd:1'$" etc/config/fstab ||
            error_msg "根分区 UUID 核验失败"
        sync || error_msg "写入同步失败"

        cd / || error_msg "无法进入目标目录"
        umount -f /mnt/${EMMC_NAME}p2''')
    # Check all target filesystems and leave no target mounted on success.
    replace('echo "Successful installed, please unplug the USB, re-insert the power supply to start the openwrt."',
            '''n1_mount_matches 4 btrfs || error_msg "共享分区挂载核验失败"
echo "正在保存并校验出厂文件…"
[[ $(sha256sum /.factory/SHA256SUMS | cut -d' ' -f1) == "$n1_digest" ]] || error_msg "出厂归档校验失败"
store=/mnt/${EMMC_NAME}p4/.n1-factory
mkdir -m 700 "$store" "$store/$n1_digest" || error_msg "创建出厂归档目录失败"
cp /.factory/{SHA256SUMS,boot-files.sha256,boot-mode,boot.tar.gz,rootfs.tar.gz,system-files.sha256} "$store/$n1_digest/" || error_msg "保存出厂归档失败"
(cd "$store/$n1_digest" && [[ $(sha256sum SHA256SUMS | cut -d' ' -f1) == "$n1_digest" ]] && sha256sum -c SHA256SUMS >/dev/null) || error_msg "出厂归档校验失败"
sync || error_msg "最终写入同步失败"
btrfs device stats -c /mnt/${EMMC_NAME}p4 || error_msg "共享分区存在文件系统错误"
umount /mnt/${EMMC_NAME}p4 || error_msg "共享分区卸载失败"
echo "安装完成。请执行 poweroff 关机，等待系统停止后断电，移除 U 盘，再重新上电。"''')
    source = source.replace('        umount -f /mnt/${EMMC_NAME}p1\n', '        umount /mnt/${EMMC_NAME}p1 || error_msg "启动分区卸载失败"\n')
    source = source.replace('        umount -f /mnt/${EMMC_NAME}p2\n', '        umount /mnt/${EMMC_NAME}p2 || error_msg "根分区卸载失败"\n')
    assert 'docker' not in source.lower() and 'adguard' not in source.lower()
    assert 'tar cf - $src' not in source and '(cd /boot &&' not in source
    # The N1 frontend supplies the model ID. List models only for manual selection.
    a = source.index('echo "Please select s9xxx box model:"')
    b = source.index('# For [luci-app-amlogic]', a)
    source = source[:a] + source[b:]
    replace('    echo -n "Please choose: "', '    display_database\n    echo -n "请选择设备型号："')
    # Translate only complete message literals. Preserve commands and device identifiers.
    messages = {
        "Cannot find the root partition!": "找不到根分区。",
        "The device name is empty and cannot be recognized.": "无法识别设备名称。",
        "The [ ${op_release} ] file is missing.": "找不到文件：${op_release}",
        "Current device: ${MYDEVICE_NAME} [ amlogic ]": "当前设备：${MYDEVICE_NAME} [ amlogic ]",
        "you are running in emmc mode, please boot system with usb or tf card!": "请先从本固件的 U 盘系统启动。",
        "No emmc can be found to install the openwrt system!": "未找到内置 eMMC。",
        "[ /etc/model_database.txt ] file is missing.": "找不到设备型号数据库 /etc/model_database.txt。",
        "Input error, exit!": "设备型号无效，已停止安装。",
        "/boot/dtb/amlogic/${FDTFILE} does not exist!": "找不到设备树文件 /boot/dtb/amlogic/${FDTFILE}。",
        "Backup bootloader -> [ BackupOldBootloader.img ] ... ": "备份原有引导程序…",
        "Backup bootloader complete.": "引导程序备份完成。",
        "The fdisk partition fails, Please try again.": "分区表写入失败，请检查错误信息。",
        "Partition complete.": "分区表写入完成。",
        "Did not change the original bootloader.": "已保留原有引导程序。",
        "Start creating file system ... ": "创建文件系统…",
        "Create a boot file system ... ": "格式化启动分区及两个系统分区。",
        "format boot partiton...": "  BOOT     · FAT32",
        "format rootfs1 partiton...": "  ROOTFS1  · Btrfs",
        "format rootfs2 partiton...": "  ROOTFS2  · Btrfs",
        "Wait for the boot file system to mount ... ": "安装启动文件…",
        "Not mounted successfully, try again ...": "正在等待目标分区挂载…",
        "Cannot mount the boot file system, give up!": "无法挂载启动分区，已停止安装。",
        "Successfully mounted.": "目标分区挂载成功。",
        "Successfully mounted": "目标分区挂载成功。",
        "copy boot ...": "正在写入启动文件…",
        "Edit uEnv.txt ...": "正在配置启动参数…",
        "complete.": "完成。",
        "Wait for the rootfs file system to mount ... ": "安装系统文件…",
        "Cannot mount rootfs file system, give up!": "无法挂载根分区，已停止安装。",
        "Create folder ... ": "正在初始化根文件系统…",
        "Copy complete.": "系统文件写入完成。",
        "Edit configuration file ...": "正在配置挂载点…",
        "Create initial etc snapshot -> .snapshots/etc-000": "正在创建初始只读快照…",
        "Create a shared file system.": "创建共享分区并保存出厂文件…"
    }
    for original, translated in messages.items():
        literal = f'"{original}"'
        assert literal in source, f'Unknown installer message: {original}'
        source = source.replace(literal, f'"{translated}"')
    replace('fdisk /dev/${EMMC_NAME} </tmp/fdisk.script', 'fdisk -B -w never -W never /dev/${EMMC_NAME} </tmp/fdisk.script')
    replace('cat >>/tmp/fdisk.script <<EOF', 'cat >>/tmp/fdisk.script <<EOF || error_msg "分区计划写入失败"')
    source = source.replace('/tmp/fdisk.script', '/var/lock/n1-install/fdisk.script')
    # Only report completion after unmounting, and keep snapshot output on its own line.
    replace('        echo "完成。"\n        cd / || error_msg "无法进入目标目录"\n        umount /mnt/${EMMC_NAME}p1',
            '        cd / || error_msg "无法进入目标目录"\n        umount /mnt/${EMMC_NAME}p1')
    replace('done\necho "完成。"\n\necho "安装系统文件…"',
            'done\necho "启动文件安装完成。"\n\necho "安装系统文件…"')
    replace('done\necho "完成。"\n\necho "创建共享分区并保存出厂文件…"',
            'done\necho "系统分区安装完成。"\n\necho "创建共享分区并保存出厂文件…"')
    replace('echo -n "正在创建初始只读快照…"', 'echo "正在创建初始只读快照…"')
    return source


if __name__ == '__main__':
    path = Path(sys.argv[1])
    path.write_text(clean(path.read_text()))
