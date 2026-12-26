# SPDX-License-Identifier: GPL-2.0-only
# orchestration. The caller owns the shared lock and verified mounts.
# A root writer/verifier must be supplied by the device adapter; no fallback.
n1_engine_ref() {
    local file=$1 digest
    n1_tx_file "$file" || return 1
    digest=$(cat "$file") || return 1
    [[ "$digest" =~ ^[a-f0-9]{64}$ ]] || return 1
    printf '%s\n' "$digest"
}
n1_engine_resolve() {
    local store=$1 ref=$2 commit=$3 revision=$4 kernel=$5 release=$6 digest path hash
    [[ -d "$store" && ! -L "$store" && $(stat -c '%u:%a' "$store") == "$EUID:700" ]] || return 1
    digest=$(n1_engine_ref "$ref") || return 1
    path=$store/$digest
    n1_factory_verify "$path" "$commit" "$revision" "$kernel" "$release" || return 1
    hash=$(sha256sum "$path/SHA256SUMS") || return 1
    [[ "${hash%% *}" == "$digest" ]] || return 1
    printf '%s\n' "$path"
}
n1_engine_boot_matches() {
    local dir=$1 next=$2 manifest
    manifest=$dir/boot-files.sha256
    # The three boot files must be from the same factory archive as the root.
    # No arbitrary checksum paths or duplicate entries.
    LC_ALL=C awk 'NF!=2 || length($1)!=64 || $1 !~ /^[a-f0-9]+$/ {bad=1} {n[$2]++}
      END {exit !(NR==3 && !bad && n["zImage"]==1 && n["uInitrd"]==1 && n["dtb/amlogic/meson-gxl-s905d-phicomm-n1.dtb"]==1)}' "$manifest" || return 1
    (cd "$next" && sha256sum -c "$manifest" >/dev/null)
}
n1_engine_begin() {
    local tx=$1 boot=$2 next=$3 store=$4 src=$5 active=$6 inactive=$7 old=$8 new=$9
    shift 9
    local free=$1 commit=$2 revision=$3 kernel=$4 bootid=$5 operation=$6 mode=$7 release=$8 reserve=$9
    shift 9
    local live_ref=${1:-} digest path
    [[ ! -e "$tx" && ! -L "$tx" ]] || return 1
    [[ "$mode" == clean || "$mode" == keep ]] || return 1
    case "$operation" in
        upgrade) ;;
        reset)
            [[ "$mode" == clean && -n "$live_ref" ]] || return 1
            # Reset can only reuse the archive referenced by the running root.
            # Caller supplies independently observed live build identity.
            path=$(n1_engine_resolve "$store" "$live_ref" "$commit" "$revision" "$kernel" "$release") || return 1
            [[ "$src" == "$path" ]] || return 1 ;;
        *) return 1 ;;
    esac
    n1_boot_preflight "$boot" "$next" "$tx/boot" "$active" "$inactive" "$old" "$new" "$new" "$free" ||
        { echo 'Transaction: BOOT preflight failed.' >&2; return 1; }
    n1_tx_identity "$commit" "$revision" "$kernel" && n1_tx_uuid "$bootid" ||
        { echo 'Transaction: target identity invalid.' >&2; return 1; }
    n1_engine_boot_matches "$src" "$next" ||
        { echo 'Transaction: incoming BOOT checksum mismatch.' >&2; return 1; }
    # Publication independently validates the source archive and copied bytes.
    digest=$(n1_factory_publish "$store" "$src" "$commit" "$revision" "$kernel" "$release" "$reserve") ||
        { echo 'Transaction: factory archive publication failed.' >&2; return 1; }
    n1_engine_boot_matches "$store/$digest" "$next" ||
        { echo 'Transaction: published BOOT checksum mismatch.' >&2; return 1; }
    n1_tx_begin "$tx" "$boot" "$next" "$active" "$inactive" "$old" "$new" "$free" "$commit" "$revision" "$kernel" "$bootid" "$operation" ||
        { echo 'Transaction: persistent record creation failed.' >&2; return 1; }
    printf '%s\n' "$digest" >"$tx/factory.ref" && printf '%s\n' "$release" "$mode" >"$tx/factory.options" && sync
}
n1_engine_load() {
    local tx=$1 store=$2
    local -a opts
    n1_tx_read "$tx" && n1_tx_file "$tx/factory.options" || return 1
    mapfile -t opts <"$tx/factory.options" || return 1
    [[ ${#opts[@]} == 2 && ( ${opts[1]} == keep || ${opts[1]} == clean ) ]] || return 1
    [[ ${n1_tx_meta[1]} != reset || ${opts[1]} == clean ]] || return 1
    n1_engine_mode=${opts[1]}
    n1_engine_release=${opts[0]}
    # Only the normal-boot path can opt in, and only after full confirmation.
    if [[ ${3:-full} == reboot && $(cat "$tx/phase") == confirmed ]]; then
        local digest sum
        digest=$(n1_engine_ref "$tx/factory.ref") || return 1
        n1_engine_archive=$store/$digest
        [[ -d "$store" && ! -L "$store" && $(stat -c '%u:%a' "$store") == "$EUID:700" &&
           -d "$n1_engine_archive" && ! -L "$n1_engine_archive" ]] || return 1
        n1_tx_file "$n1_engine_archive/SHA256SUMS" || return 1
        sum=$(sha256sum "$n1_engine_archive/SHA256SUMS") || return 1
        [[ "${sum%% *}" == "$digest" ]] || return 1
    else
        n1_engine_archive=$(n1_engine_resolve "$store" "$tx/factory.ref" "${n1_tx_meta[6]}" "${n1_tx_meta[7]}" "${n1_tx_meta[8]}" "$n1_engine_release") || return 1
    fi
    n1_engine_digest=${n1_engine_archive##*/}
}
n1_engine_write() {
    local tx=$1 store=$2
    local -a n1_tx_meta
    local n1_engine_mode n1_engine_release n1_engine_archive n1_engine_digest
    n1_engine_load "$tx" "$store" && [[ $(cat "$tx/phase") == preparing ]] || return 1
    [[ ! -e "$tx/root-started" && ! -L "$tx/root-started" && ! -e "$tx/root-ready" && ! -L "$tx/root-ready" ]] || return 1
    declare -F n1_engine_write_root >/dev/null && declare -F n1_engine_verify_root >/dev/null || return 1
    # A crash or failed write is a persistent stop, not permission to retry.
    printf '%s\n' "$n1_engine_digest" >"$tx/root-started" && sync || return 1
    n1_engine_write_root "$n1_engine_archive" "${n1_tx_meta[4]}" "${n1_tx_meta[5]}" "$n1_engine_mode" "$n1_engine_digest" || return 1
    n1_engine_verify_root "${n1_tx_meta[4]}" "${n1_tx_meta[5]}" "$n1_engine_digest" || return 1
    printf '%s\n' "$n1_engine_digest" >"$tx/root-ready" && sync
}
n1_engine_switch() {
    local tx=$1 boot=$2 next=$3 store=$4 free=$5
    local -a n1_tx_meta
    local n1_engine_mode n1_engine_release n1_engine_archive n1_engine_digest
    n1_engine_load "$tx" "$store" && [[ $(cat "$tx/phase") == preparing ]] || return 1
    [[ $(n1_engine_ref "$tx/root-started") == "$n1_engine_digest" && $(n1_engine_ref "$tx/root-ready") == "$n1_engine_digest" ]] || return 1
    n1_engine_verify_root "${n1_tx_meta[4]}" "${n1_tx_meta[5]}" "$n1_engine_digest" || return 1
    n1_engine_boot_matches "$n1_engine_archive" "$next" || return 1
    n1_tx_switch "$tx" "$boot" "$next" "$free"
}
n1_engine_confirm() {
    local tx=$1 boot=$2 store=$3 live_ref=$4 slot=$5 uuid=$6 commit=$7 revision=$8 kernel=$9
    shift 9
    local bootid=$1 release=$2
    local -a n1_tx_meta
    local n1_engine_mode n1_engine_release n1_engine_archive n1_engine_digest
    n1_engine_load "$tx" "$store" "${3:-full}" || return 1
    [[ "$release" == "$n1_engine_release" && $(n1_engine_ref "$live_ref") == "$n1_engine_digest" && $(n1_engine_ref "$tx/root-started") == "$n1_engine_digest" && $(n1_engine_ref "$tx/root-ready") == "$n1_engine_digest" ]] || return 1
    n1_tx_confirm "$tx" "$boot" "$slot" "$uuid" "$commit" "$revision" "$kernel" "$bootid"
}

n1_engine_archive_confirmed() {
    local tx=$1 history=$2 boot=$3 store=$4 live_ref=$5 slot=$6 uuid=$7 commit=$8 revision=$9
    shift 9
    local kernel=$1 bootid=$2 release=$3 dest
    [[ -d "$history" && ! -L "$history" && $(stat -c '%u:%a' "$history") == "$EUID:700" ]] || return 1
    [[ $(stat -c %d "$tx") == "$(stat -c %d "$history")" ]] || return 1
    [[ $(cat "$tx/phase") == confirmed ]] || return 1
    n1_engine_confirm "$tx" "$boot" "$store" "$live_ref" "$slot" "$uuid" "$commit" "$revision" "$kernel" "$bootid" "$release" || return 1
    dest=$history/$uuid
    [[ ! -e "$dest" && ! -L "$dest" ]] || return 1
    mv -T -- "$tx" "$dest" && sync
}
