# transaction record. Caller must hold the shared upgrade lock and
# verify device/mount identity before passing paths or observed runtime facts.
# No device writes, reboot, or recovery deletion in this library.
n1_tx_uuid() { [[ "$1" =~ ^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$ ]]; }
n1_tx_identity() {
    [[ "$1" =~ ^[0-9a-f]{40}$ && "$2" =~ ^r[1-9][0-9]*(\.[1-9][0-9]*)?[[:space:]]·[[:space:]][0-9a-f]{7}$ && "$2" == *"${1:0:7}" && "$3" =~ ^[0-9][0-9A-Za-z.+_-]*$ ]]
}
n1_tx_file() { [[ -f "$1" && ! -L "$1" ]]; }
n1_tx_phase() {
    local tx=$1 phase=$2 tmp
    [[ -d "$tx" && ! -L "$tx" && ! -L "$tx/phase" ]] || return 1
    tmp=$(mktemp "$tx/.phase.XXXXXX") || return 1
    printf '%s\n' "$phase" >"$tmp" && sync && mv -T -- "$tmp" "$tx/phase" && sync
}
n1_tx_begin() {
    local tx=$1 boot=$2 next=$3 active=$4 inactive=$5 old=$6 new=$7 free=$8 commit=$9
    shift 9
    local revision=$1 kernel=$2 bootid=$3 operation=$4 prefix
    [[ "$operation" == upgrade || "$operation" == reset ]] || return 1
    n1_tx_identity "$commit" "$revision" "$kernel" && n1_tx_uuid "$bootid" && n1_tx_uuid "$old" && n1_tx_uuid "$new" || return 1
    [[ ! -e "$tx" && ! -L "$tx" ]] || return 1
    # The incoming selector has already been rewritten to the target root UUID.
    n1_boot_preflight "$boot" "$next" "$tx/boot" "$active" "$inactive" "$old" "$new" "$new" "$free" || return 1
    prefix=$(n1_boot_validate_selector "$boot/uEnv.txt" "$active" "$old" 1) || return 1
    (umask 077; mkdir "$tx") || return 1
    printf '%s\n' 1 "$operation" "$active" "$old" "$inactive" "$new" "$commit" "$revision" "$kernel" "$bootid" >"$tx/record" || return 1
    cp -- "$boot/uEnv.txt" "$tx/original.uEnv" || return 1
    cp -- "$next/uEnv.txt" "$tx/incoming.uEnv" || return 1
    (cd "$boot$prefix" && sha256sum zImage uInitrd dtb/amlogic/meson-gxl-s905d-phicomm-n1.dtb) >"$tx/original.sha256" || return 1
    (cd "$next" && sha256sum zImage uInitrd dtb/amlogic/meson-gxl-s905d-phicomm-n1.dtb) >"$tx/incoming.sha256" || return 1
    n1_tx_phase "$tx" preparing
}
n1_tx_read() {
    local tx=$1
    [[ -d "$tx" && ! -L "$tx" ]] && n1_tx_file "$tx/record" && n1_tx_file "$tx/phase" || return 1
    mapfile -t n1_tx_meta <"$tx/record" || return 1
    [[ ${#n1_tx_meta[@]} == 10 && ${n1_tx_meta[0]} == 1 && ( ${n1_tx_meta[1]} == upgrade || ${n1_tx_meta[1]} == reset ) ]] || return 1
    [[ "${n1_tx_meta[2]}:${n1_tx_meta[4]}" == 2:3 || "${n1_tx_meta[2]}:${n1_tx_meta[4]}" == 3:2 ]] || return 1
    n1_tx_uuid "${n1_tx_meta[3]}" && n1_tx_uuid "${n1_tx_meta[5]}" && n1_tx_uuid "${n1_tx_meta[9]}" && [[ ${n1_tx_meta[3]} != "${n1_tx_meta[5]}" ]] && n1_tx_identity "${n1_tx_meta[6]}" "${n1_tx_meta[7]}" "${n1_tx_meta[8]}"
}
n1_tx_switch() {
    local tx=$1 boot=$2 next=$3 free=$4 prefix
    local -a n1_tx_meta
    n1_tx_read "$tx" && [[ $(cat "$tx/phase") == preparing ]] || return 1
    prefix=$(n1_boot_validate_selector "$boot/uEnv.txt" "${n1_tx_meta[2]}" "${n1_tx_meta[3]}" 1) || return 1
    cmp -s "$boot/uEnv.txt" "$tx/original.uEnv" && cmp -s "$next/uEnv.txt" "$tx/incoming.uEnv" || return 1
    (cd "$boot$prefix" && sha256sum -c "$tx/original.sha256") && (cd "$next" && sha256sum -c "$tx/incoming.sha256") || return 1
    # Caller has finished writing and verifying the inactive root. Persist the
    # transition before allowing the selector to change.
    n1_tx_phase "$tx" switching || return 1
    n1_boot_switch "$boot" "$next" "$tx/boot" "${n1_tx_meta[2]}" "${n1_tx_meta[4]}" "${n1_tx_meta[3]}" "${n1_tx_meta[5]}" "${n1_tx_meta[5]}" "$free" || return 1
    n1_tx_phase "$tx" awaiting-boot-confirmation
}
n1_tx_confirm() {
    local tx=$1 boot=$2 slot=$3 uuid=$4 commit=$5 revision=$6 kernel=$7 bootid=$8
    local -a n1_tx_meta
    local prefix phase name
    n1_tx_read "$tx" || return 1
    phase=$(cat "$tx/phase") || return 1
    [[ "$phase" == awaiting-boot-confirmation || "$phase" == switching || "$phase" == confirmed ]] || return 1
    n1_tx_uuid "$bootid" && [[ "$bootid" != "${n1_tx_meta[9]}" && "$slot" == "${n1_tx_meta[4]}" && "$uuid" == "${n1_tx_meta[5]}" && "$commit" == "${n1_tx_meta[6]}" && "$revision" == "${n1_tx_meta[7]}" && "$kernel" == "${n1_tx_meta[8]}" ]] || return 1
    [[ -d "$tx/boot" && ! -L "$tx/boot" ]] || return 1
    for name in phase next.uEnv next.sha256 previous.uEnv previous.sha256; do n1_tx_file "$tx/boot/$name" || return 1; done
    [[ $(cat "$tx/boot/phase") == awaiting-boot-confirmation ]] || return 1
    prefix=$(n1_boot_validate_selector "$boot/uEnv.txt" "$slot" "$uuid") || return 1
    cmp -s "$boot/uEnv.txt" "$tx/boot/next.uEnv" && cmp -s "$tx/incoming.sha256" "$tx/boot/next.sha256" && cmp -s "$tx/original.uEnv" "$tx/boot/previous.uEnv" && cmp -s "$tx/original.sha256" "$tx/boot/previous.sha256" || return 1
    (cd "$boot$prefix" && sha256sum -c "$tx/incoming.sha256") || return 1
    # The runtime adapter must implement this check against real mounts,
    # first-boot defaults and local services. No default success fallback.
    n1_tx_runtime_ready || return 1
    [[ "$phase" != confirmed ]] || return 0
    n1_tx_phase "$tx" confirmed
}
