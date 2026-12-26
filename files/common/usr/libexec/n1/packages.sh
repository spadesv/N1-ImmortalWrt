#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-only
# SPDX-FileCopyrightText: 2026 SpadesV

n1_package_names() {
    local line
    while IFS= read -r line || [[ -n "$line" ]]; do
        [[ -n "$line" && "$line" != \#* ]] || continue
        [[ "$line" =~ ^([a-zA-Z0-9][a-zA-Z0-9_.+-]*)([^[:space:]]*)$ ]] || die "软件包约束无法识别：$line"
        printf '%s\n' "${BASH_REMATCH[1]}"
    done <"$1"
}

n1_is_base_key() {
    local live=$1 path=$2 expected actual
    [[ -f "$live/etc/n1-build/apk-keys.sha256" ]] || return 1
    expected=$(awk -v name="$path" '$2==name {print $1;exit}' "$live/etc/n1-build/apk-keys.sha256")
    [[ -n "$expected" ]] || return 1
    actual=$(sha256sum "$live/$path" | awk '{print $1}')
    [[ "$expected" == "$actual" ]]
}

n1_save_services() {
    local live=$1 output=$2 script name link state target
    local -A states=()
    # Scan once. K-only services (notably umount) have no startup link.
    for link in "$live"/etc/rc.d/[KS][0-9][0-9]*; do
        [[ -L "$link" ]] || continue
        target=$(readlink "$link") || die '无法读取服务链接'
        name=${target##*/}
        [[ "$name" =~ ^[a-zA-Z0-9_.+-]+$ ]] || die '无法识别服务链接'
        case "${link##*/}" in
            S*) states[$name]=enable ;;
            K*) [[ ${states[$name]:-} == enable ]] || states[$name]=stop-only ;;
        esac
    done
    : >"$output"
    for script in "$live"/etc/init.d/*; do
        [[ -f "$script" && -x "$script" ]] || continue
        name=${script##*/}
        [[ "$name" =~ ^[a-zA-Z0-9_.+-]+$ ]] || die "无法识别服务名称：$name"
        state=${states[$name]:-disable}
        printf '%s %s\n' "$name" "$state" >>"$output"
    done
}

n1_restore_services() {
    local root=$1 input=$2 name state action
    while read -r name state; do
        [[ -f "$root/etc/init.d/$name" && -x "$root/etc/init.d/$name" ]] || continue
        case "$state" in
            enable|disable) action=$state ;;
            stop-only) action=enable ;;
            *) die "无法识别服务状态：$name" ;;
        esac
        N1_SERVICE_STATE=2 IPKG_INSTROOT=/ chroot "$root" /bin/sh /etc/rc.common "/etc/init.d/$name" "$action" || die "服务启动设置恢复失败：$name"
        if [[ "$state" == stop-only ]]; then
            # An upgrade must not start a formerly shutdown-only service.
            rm -f -- "$root"/etc/rc.d/S[0-9][0-9]"$name"
        fi
    done <"$input"
}

# With config preservation, never silently downgrade a Carbon theme that the
# user already updated via its official LuCI page. The bundled version is
# authoritative for CLEAN installs; KEEP upgrades must be monotonic.
n1_check_carbon_transition() {
    local live=$1 image=$2 current next compare
    [[ -e "$live/usr/share/carbon/version" ]] || return 0
    [[ ! -L "$live/usr/share/carbon/version" &&
       -f "$live/usr/share/carbon/version" &&
       ! -L "$image/usr/share/carbon/version" &&
       -f "$image/usr/share/carbon/version" ]] ||
        die '无法验证 Carbon 主题版本，已停止保留配置升级'
    current=$(cat "$live/usr/share/carbon/version")
    next=$(cat "$image/usr/share/carbon/version")
    [[ "$current" =~ ^[0-9]+\.[0-9]+\.[0-9]+-r[0-9]+$ &&
       "$next" =~ ^[0-9]+\.[0-9]+\.[0-9]+-r[0-9]+$ ]] ||
        die 'Carbon 主题版本格式不兼容，已停止升级'
    compare=$(apk version -t "$current" "$next") ||
        die '无法比较 Carbon 主题版本，已停止升级'
    case "$compare" in
        '>') die "当前 Carbon 主题 ($current) 新于固件内置版本 ($next)。请重新构建固件，避免保留配置升级造成主题降级" ;;
        '='|'<') ;;
        *) die 'Carbon 主题版本比较结果不正确，已停止升级' ;;
    esac
}

n1_proxy_versions() {
    local root=$1 field value name='' records
    local -n versions_ref=$2
    records=$(LC_ALL=C apk --root "$root" --no-network query --installed --from installed --fields name,version '*') || return 1
    while read -r field value; do
        case "$field" in
            Name:) [[ -z $name && -n $value ]] || return 1; name=$value ;;
            Version:)
                [[ -n $name && -n $value ]] || return 1
                case "$name" in
                    base-files|luci-app-homeproxy|sing-box)
                        [[ $value =~ ^[0-9][a-zA-Z0-9._+~-]*$ && ! -v versions_ref[$name] ]] || return 1
                        versions_ref[$name]=$value ;;
                esac
                name='' ;;
            '') ;;
            *) return 1 ;;
        esac
    done <<<"$records"
    [[ -z $name && -n ${versions_ref[base-files]:-} ]]
}


# Compare the installed APK databases, including independent updates outside world.
n1_check_proxy_transition() {
    local live=$1 image=$2 name compare old new
    local -A current=() next=()
    n1_proxy_versions "$live" current && n1_proxy_versions "$image" next ||
        die '无法核验 HomeProxy 和 sing-box 版本，已停止更新。'
    for name in luci-app-homeproxy sing-box; do
        [[ -v next[$name] ]] || die '无法核验 HomeProxy 和 sing-box 版本，已停止更新。'
        new=${next[$name]}
        apk version -c "$new" >/dev/null || die '无法核验 HomeProxy 和 sing-box 版本，已停止更新。'
        [[ -v current[$name] ]] || continue
        old=${current[$name]}
        apk version -c "$old" >/dev/null && compare=$(apk version -t "$old" "$new") ||
            die '无法核验 HomeProxy 和 sing-box 版本，已停止更新。'
        case "$compare" in
            '>') die "保留配置会将 $name 从 $old 降级到 $new，已停止更新。" ;;
            '='|'<') ;;
            *) die '无法核验 HomeProxy 和 sing-box 版本，已停止更新。' ;;
        esac
    done
}

n1_list_extra_packages() {
    local live=$1 image=$2 line name base_names
    local -A base=()
    local retiring_bundled_argon=0
    [[ -f "$live/etc/apk/world" && -f "$image/etc/apk/world" ]] || die '软件包清单缺失，不能保留软件升级'
    base_names=$(n1_package_names "$image/etc/apk/world")
    n1_package_names "$live/etc/apk/world" >/dev/null
    while IFS= read -r name; do
        [[ -z "$name" ]] || base[$name]=1
    done <<<"$base_names"
    # Retire only themes bundled by our former Argon-based firmware.
    if [[ -f "$live/etc/n1-build/build.env" ]] &&
       grep -q '^ARGON_VERSION=' "$live/etc/n1-build/build.env" &&
       [[ ${base[luci-theme-carbon]:-0} == 1 ]]; then
        retiring_bundled_argon=1
    fi
    while IFS= read -r line || [[ -n "$line" ]]; do
        [[ -n "$line" && "$line" != \#* ]] || continue
        [[ "$line" =~ ^([a-zA-Z0-9][a-zA-Z0-9_.+-]*) ]] || die '软件包清单无法识别'
        name=${BASH_REMATCH[1]}
        [[ ${base[$name]:-0} == 0 ]] || continue
        if [[ "$retiring_bundled_argon" == 1 ]]; then
            case "$name" in
                luci-theme-argon|luci-i18n-argon-config-zh-cn) continue ;;
            esac
        fi
        printf '%s\n' "$line"
    done <"$live/etc/apk/world"
}

n1_extract_package_root() {
    local archive=$1 work=$2 size=${3:-} root free
    root=$work/prepared-root
    rm -rf -- "$root"
    sync
    [[ -n "$size" ]] || size=$(tar -tvzf "$archive/rootfs.tar.gz" | awk '{s+=$3} END {printf "%.0f",s}')
    free=$(df -Pk "$work" | awk 'NR==2 {printf "%.0f",$4*1024}')
    [[ "$size" =~ ^[0-9]+$ && "$free" =~ ^[0-9]+$ && $free -gt $((size+268435456)) ]] ||
        die '空间不足以预装软件，尚未写入 eMMC 系统分区'
    mkdir -p "$root"
    tar --numeric-owner -xzpf "$archive/rootfs.tar.gz" -C "$root"
}

n1_prepare_packages() {
    local live=$1 image=$2 work=$3 size=${4:-} name file free i
    local root=$work/prepared-root archive=${5:-"$image/.factory"} values
    local -a names=() versions=() pins=() requests=()
    prepared_root=''
    package_count=0
    n1_list_extra_packages "$live" "$image" >"$work/packages.list"
    mapfile -t requests <"$work/packages.list"
    [[ ${#requests[@]} -gt 0 ]] || return 0
    package_count=${#requests[@]}
    echo "正在准备重新安装 $package_count 个额外软件包及其依赖…"
    if [[ "$image" != "$root" ]]; then
        n1_extract_package_root "$archive" "$work" "$size"
    else
        [[ -d "$root" && ! -L "$root" && -f "$archive/rootfs.tar.gz" ]] || die '出厂文件不完整'
    fi
    find "$image/lib/modules" -type f -name '*.ko' | sed "s|^$image/||" | sort >"$work/image-modules"
    mkdir -p "$root"/{tmp/apk-cache,dev,proc,sys,run,boot,mnt}
    ln -s lib "$root/lib64"
    ln -s tmp "$root/var"
    # Keep target-release feeds. Carry only user-added feeds and trusted keys.
    mkdir -p "$root/etc/apk/keys"
    for file in "$live"/etc/apk/repositories.d/*.list; do
        [[ -f "$file" ]] || continue
        name=${file##*/}
        [[ "$name" != distfeeds.list ]] || continue
        [[ ! -L "$file" ]] || die "软件源不能使用符号链接：$name"
        if [[ -e "$root/etc/apk/repositories.d/$name" || -L "$root/etc/apk/repositories.d/$name" ]]; then
            [[ ! -L "$root/etc/apk/repositories.d/$name" ]] || die "新版软件源是符号链接：$name"
            cmp -s "$file" "$root/etc/apk/repositories.d/$name" ||
                die "软件源同名冲突：$name；请先检查自定义软件源"
            continue
        fi
        cp -- "$file" "$root/etc/apk/repositories.d/$name"
    done
    for file in "$live"/etc/apk/keys/*; do
        [[ -f "$file" ]] || continue
        name=${file##*/}
        [[ ! -L "$file" && ! -L "$root/etc/apk/keys/$name" ]] || die "软件源密钥冲突：$name"
        n1_is_base_key "$live" "etc/apk/keys/$name" && continue
        if [[ -e "$root/etc/apk/keys/$name" ]]; then
            cmp -s "$file" "$root/etc/apk/keys/$name" || die "软件源密钥冲突：$name"
        else
            cp "$file" "$root/etc/apk/keys/$name"
        fi
    done
    apk --root "$root" --no-network query --installed --from installed --fields name,version --format json '*' >"$work/base-packages.json"
    # Process substitutions hide a parser failure after partial output.
    jsonfilter -i "$work/base-packages.json" -e '@[*].name' >"$work/base-installed" ||
        die '新版软件包数据库无法读取'
    mapfile -t names <"$work/base-installed"
    values=$(jsonfilter -i "$work/base-packages.json" -e '@[*].version') ||
        die '新版软件包数据库无法读取'
    mapfile -t versions <<<"$values"
    [[ -n "$values" && ${#names[@]} -gt 0 && ${#names[@]} == ${#versions[@]} ]] || die '新版软件包数据库无法读取'
    for ((i=0; i<${#names[@]}; i++)); do pins+=("${names[i]}=${versions[i]}"); done
    cp "$root/etc/apk/world" "$work/new-world"
    # Freeze the image's packages for this transaction only. Additional apps
    # must fit the new image; they cannot downgrade or replace its components.
    printf '%s\n' "${pins[@]}" >"$root/etc/apk/world"
    apk --root "$root" --cache-dir tmp/apk-cache update || die '新版软件源不可用，已停止升级'
    apk --root "$root" --cache-dir tmp/apk-cache query --recursive --world --from system --format json --fields name "${requests[@]}" >"$work/package-plan.json" || die '额外软件与新版不兼容，已停止升级'
    values=$(jsonfilter -i "$work/package-plan.json" -e '@[*].name') ||
        die '额外软件依赖清单读取失败，已停止升级'
    [[ -n "$values" ]] || die '额外软件依赖清单为空，已停止升级'
    mapfile -t names <<<"$values"
    for name in "${names[@]}"; do
        case "$name" in
            kernel|kmod-*)
                grep -Fxq "$name" "$work/base-installed" || die "无法迁移额外内核模块：$name；需要与 Flippy 内核匹配的版本"
                ;;
        esac
    done
    # apk chroots its scripts by default. IPKG_INSTROOT suppresses service
    # starts and runtime defaults in OpenWrt's offline post-install handlers.
    IPKG_INSTROOT=/ PKG_UPGRADE=1 apk --root "$root" --preserve-env --no-commit-hooks \
        --cache-dir tmp/apk-cache --cache-packages --cache-predownload \
        add "${requests[@]}" || die '额外软件下载或预安装失败，原系统未切换'
    apk --root "$root" --no-network query --installed --from installed --fields status --format json '*' >"$work/package-status.json"
    values=$(jsonfilter -i "$work/package-status.json" -e '@[*].status[*]') ||
        die '预安装软件状态读取失败，已停止升级'
    if [[ -z "$values" ]] || grep -q '^broken' <<<"$values"; then
        die '预安装软件状态异常，已停止升级'
    fi
    (cd "$root"; sha256sum -c "$archive/system-files.sha256" >&2) || die '额外软件修改了固件核心文件，已停止升级'
    find "$root/lib/modules" -type f -name '*.ko' | sed "s|^$root/||" | sort >"$work/prepared-modules"
    cmp -s "$work/image-modules" "$work/prepared-modules" || die '额外软件携带不匹配的内核模块，已停止升级'
    cat "$work/new-world" >"$root/etc/apk/world"
    printf '%s\n' "${requests[@]}" >>"$root/etc/apk/world"
    (cd "$root"; getfattr -R -P -h -d -m - root etc bin sbin lib opt usr www) >"$work/package-xattrs" || die '读取软件包扩展属性失败'
    prepared_root=$root
}
