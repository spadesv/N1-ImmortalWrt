# SPDX-License-Identifier: GPL-2.0-only
# Content-addressed factory archives. Caller holds the install or upgrade
# lock and verifies the shared mount. No automatic deletion or extraction.
n1_factory_names() {
    printf '%s\n' SHA256SUMS boot-files.sha256 boot-mode boot.tar.gz rootfs.tar.gz system-files.sha256
}

n1_factory_hashes() (
    set -o pipefail
    local dir=$1 name
    [[ -d "$dir" && ! -L "$dir" ]] || exit 1
    for name in $(n1_factory_names); do
        [[ -f "$dir/$name" && ! -L "$dir/$name" && -s "$dir/$name" ]] || exit 1
    done
    # Accept only the five generated manifest entries, never arbitrary paths.
    LC_ALL=C awk 'NF!=2 || length($1)!=64 || $1 !~ /^[a-f0-9]+$/ {bad=1} {n[$2]++}
        END {exit !(NR==5 && !bad && n["boot-files.sha256"]==1 && n["boot-mode"]==1 && n["boot.tar.gz"]==1 && n["rootfs.tar.gz"]==1 && n["system-files.sha256"]==1)}' "$dir/SHA256SUMS" || exit 1
    (cd "$dir" && sha256sum -c SHA256SUMS >/dev/null) || exit 1
    [[ $(cat "$dir/boot-mode") =~ ^[01]$ ]] || exit 1
)

# Scan each archive's member list once. Stream selected regular files into a
# private directory in a single further rootfs pass, never using archive paths
# as extraction destinations. Reject missing or duplicate identity members.
n1_factory_verify() (
    set -o pipefail
    umask 077
    local dir=$1 commit=$2 revision=$3 kernel=$4 release=$5 name rootlist bootlist meta
    [[ "$commit" =~ ^[a-f0-9]{40}$ && "$release" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ && -n "$revision" && -n "$kernel" ]] || exit 1
    n1_factory_hashes "$dir" || exit 1
    rootlist=$(tar -tzf "$dir/rootfs.tar.gz") || exit 1
    bootlist=$(tar -tzf "$dir/boot.tar.gz") || exit 1
    ! grep -Eq '(^/|(^|/)\.\.(/|$))' <<<"$rootlist" || exit 1
    ! grep -Eq '(^/|(^|/)\.\.(/|$))' <<<"$bootlist" || exit 1
    local -a members=(etc/n1-build/source-commit etc/n1-build/build-revision etc/n1-build/build.env etc/n1-build/upgrade-abi etc/n1-build/transaction-abi etc/openwrt_release etc/apk/world)
    for name in "${members[@]}"; do
        [[ $(grep -Fxc "$name" <<<"$rootlist" || true) == 1 ]] || exit 1
    done
    meta=$(mktemp -d) || exit 1
    trap 'rm -rf -- "$meta"' EXIT
    trap 'exit 1' HUP INT TERM
    N1_FACTORY_META="$meta" tar -xzf "$dir/rootfs.tar.gz" --to-command='
        case "$TAR_FILENAME" in
            etc/n1-build/source-commit|etc/n1-build/build-revision|etc/n1-build/build.env|etc/n1-build/upgrade-abi|etc/n1-build/transaction-abi|etc/openwrt_release|etc/apk/world)
                cat >"$N1_FACTORY_META/${TAR_FILENAME##*/}" ;;
            *) exit 1 ;;
        esac
    ' -- "${members[@]}" || exit 1
    for name in "${members[@]}"; do
        [[ -f "$meta/${name##*/}" && ! -L "$meta/${name##*/}" ]] || exit 1
    done
    [[ $(cat "$meta/source-commit") == "$commit" &&
       $(cat "$meta/build-revision") == "$revision" &&
       $(cat "$meta/upgrade-abi") == 1 &&
       $(cat "$meta/transaction-abi") == 1 &&
       $(grep '^N1_SYSTEM=' "$meta/build.env") == N1_SYSTEM=immortalwrt &&
       $(grep '^KERNEL_RELEASE=' "$meta/build.env") == "KERNEL_RELEASE=$kernel" &&
       $(grep '^DISTRIB_RELEASE=' "$meta/openwrt_release") == "DISTRIB_RELEASE='$release'" ]]
)

# Copy a verified manifest-bound payload into private scratch storage, not
# into the persistent factory store. No archive extraction or slot writes.
n1_factory_stage() (
    set -o pipefail
    umask 077
    local src=$1 dest=$2 reserve=$3 name bytes=0 size free digest actual
    [[ ! -e "$dest" && ! -L "$dest" && "$reserve" =~ ^[0-9]+$ ]] || exit 1
    [[ -d "$src" && ! -L "$src" ]] || exit 1
    for name in $(n1_factory_names); do
        [[ -f "$src/$name" && ! -L "$src/$name" ]] || exit 1
        size=$(stat -c %s "$src/$name") || exit 1
        bytes=$((bytes+size))
    done
    free=$(df -Pk "$(dirname "$dest")" | awk 'NR==2 {printf "%.0f",$4*1024}') || exit 1
    [[ "$free" =~ ^[0-9]+$ ]] && (( free > bytes+reserve )) || {
        printf 'Factory staging requires %s bytes; available %s bytes.\n' "$((bytes+reserve))" "$free" >&2
        exit 1
    }
    digest=$(sha256sum "$src/SHA256SUMS") || exit 1
    digest=${digest%% *}
    mkdir -m 700 "$dest" || exit 1
    for name in $(n1_factory_names); do
        cp -- "$src/$name" "$dest/$name" && chmod 600 "$dest/$name" || exit 1
    done
    actual=$(sha256sum "$dest/SHA256SUMS") || exit 1
    [[ "${actual%% *}" == "$digest" ]] && n1_factory_hashes "$dest" || exit 1
    actual=$(sha256sum "$src/SHA256SUMS") || exit 1
    [[ "${actual%% *}" == "$digest" ]] && sync
)

n1_factory_publish() (
    set -o pipefail
    umask 077
    local store=$1 src=$2 commit=$3 revision=$4 kernel=$5 release=$6 reserve=$7
    local name digest dst bytes=0 size free tmp=''
    [[ -d "$store" && ! -L "$store" && "$reserve" =~ ^[0-9]+$ ]] || exit 1
    [[ $(stat -c '%u:%a' "$store") == "$EUID:700" ]] || exit 1
    digest=$(sha256sum "$src/SHA256SUMS") || exit 1
    digest=${digest%% *}
    [[ "$digest" =~ ^[a-f0-9]{64}$ ]] || exit 1
    n1_factory_verify "$src" "$commit" "$revision" "$kernel" "$release" || exit 1
    [[ $(sha256sum "$src/SHA256SUMS" | cut -d ' ' -f1) == "$digest" ]] || exit 1
    dst=$store/$digest
    if [[ -e "$dst" || -L "$dst" ]]; then
        # Identical verified manifests bind identical archive bytes and identity.
        [[ $(sha256sum "$dst/SHA256SUMS" | cut -d ' ' -f1) == "$digest" ]] &&
            cmp -s "$src/SHA256SUMS" "$dst/SHA256SUMS" && n1_factory_hashes "$dst" || exit 1
        printf '%s\n' "$digest"
        exit 0
    fi
    for name in $(n1_factory_names); do
        size=$(stat -c %s "$src/$name") || exit 1
        bytes=$((bytes+size))
    done
    free=$(df -Pk "$store" | awk 'NR==2 {printf "%.0f", $4*1024}') || exit 1
    [[ "$free" =~ ^[0-9]+$ ]] && (( free > bytes+reserve )) || {
        printf 'Factory publication requires %s bytes; available %s bytes.\n' "$((bytes+reserve))" "$free" >&2
        exit 1
    }
    tmp=$(mktemp -d "$store/.incoming.XXXXXX") || exit 1
    trap '[[ -z "$tmp" ]] || rm -rf -- "$tmp"' EXIT
    trap 'exit 1' HUP INT TERM
    for name in $(n1_factory_names); do
        cp -- "$src/$name" "$tmp/$name" || exit 1
        chmod 600 "$tmp/$name" || exit 1
    done
    # Read back every copied byte; no second decompression of verified bytes.
    [[ $(sha256sum "$tmp/SHA256SUMS" | cut -d ' ' -f1) == "$digest" ]] || exit 1
    n1_factory_hashes "$tmp" || exit 1
    [[ $(sha256sum "$tmp/SHA256SUMS" | cut -d ' ' -f1) == "$digest" ]] || exit 1
    sync || exit 1
    [[ ! -e "$dst" && ! -L "$dst" ]] || exit 1
    mv -T -- "$tmp" "$dst" || exit 1
    tmp=''
    sync || exit 1
    printf '%s\n' "$digest"
)

# An older IMM writer can install a transaction-capable image with only
# factory.sha256. Import its matching archive without duplicating its bytes.
n1_import_legacy() (
    set -o pipefail
    local src=$1 build=$2 store=$3 digest dst name tmp='' ref=''
    shift 3
    [[ ! -L "$build" && ! -L "$build/factory.ref" && ! -e "$build/factory.ref" &&
       -f "$build/factory.sha256" && ! -L "$build/factory.sha256" &&
       -d "$store" && ! -L "$store" && $(stat -c '%u:%a' "$store") == "$EUID:700" ]] || exit 1
    cmp -s "$build/factory.sha256" "$src/SHA256SUMS" || exit 1
    n1_factory_verify "$src" "$@" || exit 1
    digest=$(sha256sum "$build/factory.sha256" | cut -d' ' -f1) || exit 1
    [[ "$digest" =~ ^[a-f0-9]{64}$ ]] || exit 1
    dst=$store/$digest
    trap 'if [[ -n "$tmp" ]]; then rm -rf -- "$tmp"; fi; if [[ -n "$ref" ]]; then rm -f -- "$ref"; fi' EXIT
    if [[ ! -e "$dst" && ! -L "$dst" ]]; then
        tmp=$(mktemp -d "$store/.legacy.XXXXXX") || exit 1
        for name in $(n1_factory_names); do
            ln -- "$src/$name" "$tmp/$name" || exit 1
        done
        sync && mv -T -- "$tmp" "$dst" || exit 1
        tmp=''
    fi
    n1_factory_hashes "$dst" && cmp -s "$build/factory.sha256" "$dst/SHA256SUMS" || exit 1
    ref=$(mktemp "$build/.factory.XXXXXX") || exit 1
    echo "$digest" >"$ref" && sync && mv -T -- "$ref" "$build/factory.ref" && sync || exit 1
    ref=''
)

# Only remove managed objects once both roots have readable references.
n1_factory_prune() (
    local store=$1 current=$2 previous=$3 path name digest count
    [[ "$current" =~ ^[0-9a-f]{64}$ && "$previous" =~ ^[0-9a-f]{64}$ ]] || exit 1
    for digest in "$current" "$previous"; do
        [[ -f "$store/$digest/SHA256SUMS" && ! -L "$store/$digest/SHA256SUMS" &&
           $(sha256sum "$store/$digest/SHA256SUMS" | cut -d' ' -f1) == "$digest" ]] || exit 1
    done
    [[ $(stat -c '%u:%a' "$store") == "$EUID:700" && ! -L "$store" &&
       -d "$store/$current" && ! -L "$store/$current" &&
       -d "$store/$previous" && ! -L "$store/$previous" ]] || exit 1
    n1_factory_hashes "$store/$current" || exit 1
    [[ "$current" == "$previous" ]] || n1_factory_hashes "$store/$previous" || exit 1
    # No deletion below an unexpected nested mount or a non-private store.
    awk -v base="$store" '$5==base || index($5,base"/")==1 {bad=1} END {exit bad}' /proc/self/mountinfo || exit 1
    # Retire only recognized legacy directories after BOTH installed roots
    # have switched to the digest store. Never follow mounts or links.
    local legacy=${store%/*}/.n1-upgrade
    if [[ "$store" == */.n1-factory && -d "$legacy" && ! -L "$legacy" ]]; then
        for path in "$legacy/factory-2" "$legacy/factory-3"; do
            [[ -d "$path" && ! -L "$path" && $(stat -c '%u:%a' "$path") == "$EUID:700" ]] || continue
            awk -v p="$path" -v parent="$legacy" '$5==parent || $5==p || index($5,p"/")==1 {bad=1} END {exit bad}' /proc/self/mountinfo || continue
            [[ $(find "$path" -mindepth 1 -maxdepth 1 -print0 | tr -cd '\000' | wc -c) == 6 ]] || continue
            n1_factory_hashes "$path" || continue
            for name in $(n1_factory_names); do rm -- "$path/$name" || exit 1; done
            rmdir "$path" || exit 1
        done
    fi
    for path in "$store"/*; do
        digest=${path##*/}
        [[ "$digest" =~ ^[0-9a-f]{64}$ && "$digest" != "$current" && "$digest" != "$previous" ]] || continue
        [[ -d "$path" && ! -L "$path" && $(stat -c '%u:%a' "$path") == "$EUID:700" ]] || continue
        count=$(find "$path" -mindepth 1 -maxdepth 1 -print0 | tr -cd '\000' | wc -c) || exit 1
        [[ "$count" == 6 ]] || continue
        for name in $(n1_factory_names); do
            [[ -f "$path/$name" && ! -L "$path/$name" ]] || continue 2
        done
        [[ $(sha256sum "$path/SHA256SUMS" | cut -d ' ' -f1) == "$digest" ]] || continue
        for name in $(n1_factory_names); do rm -- "$path/$name" || exit 1; done
        rmdir "$path" || exit 1
    done
    sync
)
