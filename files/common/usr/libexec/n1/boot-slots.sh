# stable Flippy boot entry, inactive slot payload, selector last.
# All arguments are paths under the verified BOOT and staging roots.
n1_boot_payload_paths() {
    printf '%s\n' zImage uInitrd dtb/amlogic/meson-gxl-s905d-phicomm-n1.dtb
}

n1_boot_validate_selector() {
    local file=$1 slot=$2 uuid=$3 legacy=${4:-0}
    [[ "$slot" =~ ^[23]$ && "$uuid" =~ ^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$ && -f "$file" && ! -L "$file" ]] || return 1
    LC_ALL=C awk -v slot="$slot" -v uuid="$uuid" -v legacy="$legacy" '
        /^[[:space:]]*($|#)/ {next}
        {sub(/\r$/, ""); if ($0 ~ /[[:cntrl:]]/) bad=1}
        /^LINUX=/ {linux=substr($0,7); l++; next}
        /^INITRD=/ {initrd=substr($0,8); i++; next}
        /^FDT=/ {fdt=substr($0,5); f++; next}
        /^APPEND=/ {
            a++; sub(/^APPEND=/, ""); n=split($0,args,/[[:space:]]+/)
            for (j=1;j<=n;j++) {
                if (args[j] ~ /^root=/) {r++; if (args[j]=="root=UUID="uuid) rv++}
                if (args[j] ~ /^rootfstype=/) {t++; if (args[j]=="rootfstype=btrfs") tv++}
                if (args[j] ~ /^rootflags=/) {g++; if (args[j]=="rootflags=compress=zstd:1") gv++}
            }
            next
        }
        {bad=1}
        END {
            p="/n1-slots/p"slot"/"; d="dtb/amlogic/meson-gxl-s905d-phicomm-n1.dtb"
            if (legacy && linux=="/zImage" && initrd=="/uInitrd" && fdt=="/"d) p="/"
            if (bad || l!=1 || i!=1 || f!=1 || a!=1 || r!=1 || rv!=1 || t!=1 || tv!=1 || g!=1 || gv!=1 || linux!=p"zImage" || initrd!=p"uInitrd" || fdt!=p d) exit 1
            print p
        }' "$file"
}

n1_boot_check_stable() {
    local boot=$1 next=$2 name
    # Vendor U-Boot enters emmc_autoscript before the overload or uEnv.
    for name in boot.ini boot.cmd boot.scr emmc_autoscript emmc_autoscript.cmd; do
        [[ -s "$boot/$name" && ! -L "$boot/$name" && -s "$next/$name" && ! -L "$next/$name" ]] || return 1
        cmp -s "$boot/$name" "$next/$name" || return 1
    done
    for name in u-boot.emmc u-boot.ext u-boot-n1.bin; do
        [[ ! -L "$boot/$name" && ! -L "$next/$name" ]] || return 1
        if [[ -e "$boot/$name" || -e "$next/$name" ]]; then
            [[ -f "$boot/$name" && -f "$next/$name" ]] && cmp -s "$boot/$name" "$next/$name" || return 1
        fi
    done
    [[ ! -e "$boot/extlinux" && ! -L "$boot/extlinux" && ! -e "$next/extlinux" && ! -L "$next/extlinux" ]]
}

n1_boot_preflight() {
    local boot=$1 next=$2 journal=$3 active=$4 inactive=$5 old_uuid=$6 new_uuid=$7 incoming_uuid=$8 free=$9
    local prefix name bytes=0 size dst
    [[ "$active:$inactive" == 2:3 || "$active:$inactive" == 3:2 ]] || return 1
    [[ "$free" =~ ^[0-9]+$ && ! -e "$journal" && ! -L "$journal" ]] || return 1
    n1_boot_check_stable "$boot" "$next" || return 1
    prefix=$(n1_boot_validate_selector "$boot/uEnv.txt" "$active" "$old_uuid" 1) || return 1
    [[ $(n1_boot_validate_selector "$next/uEnv.txt" "$inactive" "$incoming_uuid" 1) == / ]] || return 1
    [[ ! -L "$boot/n1-slots" && ! -L "$boot/n1-slots/p$inactive" && ! -L "$boot/n1-slots/p$active" ]] || return 1
    [[ ! -e "$boot/n1-slots" || -d "$boot/n1-slots" ]] || return 1
    dst=$boot/n1-slots/p$inactive
    [[ ! -e "$dst" || -d "$dst" ]] || return 1
    [[ ! -e "$boot/uEnv.next" && ! -L "$boot/uEnv.next" ]] || return 1
    while IFS= read -r name; do
        [[ -s "$boot$prefix$name" && -f "$boot$prefix$name" && ! -L "$boot$prefix$name" && -s "$next/$name" && -f "$next/$name" && ! -L "$next/$name" ]] || return 1
        size=$(stat -c %s "$next/$name") || return 1
        bytes=$((bytes+size))
    done < <(n1_boot_payload_paths)
    # Conservative: require space for a fresh inactive payload without relying
    # on reclaiming any existing files. FAT cluster overhead included in margin.
    (( free > bytes+8388608 )) || return 1
    [[ "$new_uuid" =~ ^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$ && "$old_uuid" != "$new_uuid" ]]
}

n1_boot_switch() {
    local boot=$1 next=$2 journal=$3 active=$4 inactive=$5 old_uuid=$6 new_uuid=$7 incoming_uuid=$8 free=$9
    local prefix name dst selector
    n1_boot_preflight "$@" || return 1
    prefix=$(n1_boot_validate_selector "$boot/uEnv.txt" "$active" "$old_uuid" 1) || return 1
    mkdir "$journal" || return 1
    cp "$boot/uEnv.txt" "$journal/previous.uEnv" || return 1
    printf '%s\n' "$active" "$old_uuid" "$inactive" "$new_uuid" >"$journal/slots" || return 1
    (cd "$boot$prefix" && sha256sum zImage uInitrd dtb/amlogic/meson-gxl-s905d-phicomm-n1.dtb) >"$journal/previous.sha256" || return 1
    (cd "$next" && sha256sum zImage uInitrd dtb/amlogic/meson-gxl-s905d-phicomm-n1.dtb) >"$journal/next.sha256" || return 1
    printf '%s\n' preparing >"$journal/phase" || return 1
    sync || return 1
    dst=$boot/n1-slots/p$inactive
    # Only remove the explicitly inactive directory; active legacy files stay.
    rm -rf -- "$dst" || return 1
    while IFS= read -r name; do
        mkdir -p "$(dirname "$dst/$name")" || return 1
        cp "$next/$name" "$dst/$name" || return 1
    done < <(n1_boot_payload_paths)
    (cd "$dst" && sha256sum -c "$journal/next.sha256") || return 1
    (cd "$boot$prefix" && sha256sum -c "$journal/previous.sha256") || return 1
    cmp -s "$boot/uEnv.txt" "$journal/previous.uEnv" || return 1
    selector=$journal/next.uEnv
    LC_ALL=C awk -v p="/n1-slots/p$inactive/" -v uuid="$new_uuid" '
        /^LINUX=/ {$0="LINUX="p"zImage"}
        /^INITRD=/ {$0="INITRD="p"uInitrd"}
        /^FDT=/ {$0="FDT="p"dtb/amlogic/meson-gxl-s905d-phicomm-n1.dtb"}
        /^APPEND=/ {sub(/root=UUID=[^[:space:]]+/,"root=UUID="uuid)}
        {print}' "$next/uEnv.txt" >"$selector" || return 1
    n1_boot_validate_selector "$selector" "$inactive" "$new_uuid" >/dev/null || return 1
    cp "$selector" "$boot/uEnv.next" || return 1
    cmp -s "$selector" "$boot/uEnv.next" || return 1
    printf '%s\n' switching >"$journal/phase" || return 1
    sync || return 1
    mv -f "$boot/uEnv.next" "$boot/uEnv.txt" || return 1
    sync || return 1
    cmp -s "$selector" "$boot/uEnv.txt" || return 1
    printf '%s\n' awaiting-boot-confirmation >"$journal/phase" || return 1
    sync
}
