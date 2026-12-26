#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-only
# SPDX-FileCopyrightText: 2026 SpadesV
# Resolve actual stable feeds without install scripts. Signed UCI and jsonfilter
# binaries run under emulation, with temporary configuration and delta paths.
set -Eeuo pipefail
source .work/resolved.env
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
curl --fail --location --retry 3 --max-time 600 \
    "$IMAGEBUILDER_BASE/$IMAGEBUILDER_NAME" -o "$work/imagebuilder.tar.zst"
printf '%s  %s\n' "$IMAGEBUILDER_SHA256" "$work/imagebuilder.tar.zst" | sha256sum -c -
tar --zstd -xf "$work/imagebuilder.tar.zst" -C "$work"
ib="$work/${IMAGEBUILDER_NAME%.tar.zst}"
export OPENSSL_CONF=/dev/null
arch=$(sed -n 's/^CONFIG_TARGET_ARCH_PACKAGES="\([^"]*\)"/\1/p' "$ib/.config")
[[ -n "$arch" ]]
grep -v '/kmods/' "$ib/repositories" > "$work/runtime.list"
mkdir -p "$work/root" "$work/cache"
apk=("$ib/staging_dir/host/bin/apk" --root "$work/root" --keys-dir "$ib/keys"
     --arch "$arch" --cache-dir "$work/cache" --no-logfile)
mapfile -t kmods < <(awk '$1 ~ /^kmod-/ { print $1 }' config/common.packages config/immortalwrt/packages.txt)
"${apk[@]}" --repositories-file "$ib/repositories" add --usermode --initdb --no-scripts ip-full ca-bundle firewall4 btrfs-progs "${kmods[@]}"
"$ib/staging_dir/host/bin/apk" --root "$work/root" --no-network query --installed --from installed \
    --fields name --format json '*' | jq -r '.[].name' > "$work/manifest"
python3 scripts/network_deps.py "$work/root" "$work/manifest"
echo 'Optional kmods present, no optional applications or unexpected boot entries'
# The device cannot fetch generic kernel modules. Verify add-on installation
# plans with that repository disabled, without installing any of the apps.
status=0
for app in luci-proto-wireguard luci-app-dae luci-app-daed dockerd luci-app-dockerman; do
    echo "Checking $app without the generic kmods feed"
    "${apk[@]}" --repositories-file "$work/runtime.list" add --usermode --simulate --no-scripts "$app" || status=1
done
# Keep target CLI tests independent of the add-on dependency check.
"${apk[@]}" --repositories-file "$work/runtime.list" add --usermode --no-scripts uci jsonfilter coreutils-realpath mount-utils
N1_JSONFILTER_ROOT="$work/root" python3 tests/test_packages_real.py "$ib/staging_dir/host/bin/apk"
N1_UCI_ROOT="$work/root" python3 tests/test_network_sync.py
exit "$status"
