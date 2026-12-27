#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-only
# SPDX-FileCopyrightText: 2026 SpadesV
set -Eeuo pipefail
export LC_ALL=C
[[ $# == 0 || ( $# == 1 && $1 == --preflight ) ]] || exit 2
project=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
source "$project/scripts/lib.sh"
[[ -n "${N1_RESOLVED_ENV:-}" ]] || {
    echo 'Resolve stable upstream versions before building (scripts/resolve-upstreams.py)' >&2
    exit 1
}
work=${N1_WORK_DIR:-"$project/.work/$N1_SYSTEM"}
output="$project/dist"
mkdir -p "$work" "$output"
ib="$work/imagebuilder"
archive="$work/imagebuilder.tar.zst"
base="$IMAGEBUILDER_BASE"
filename="$IMAGEBUILDER_NAME"
fetch() { curl --fail --location --retry 3 --connect-timeout 30 --max-time 600 "$1" -o "$2"; }
verify() { printf '%s  %s\n' "$1" "$2" | sha256sum -c -; }

# A retry may reuse verified downloads, never a partially modified tree.
for path in "$ib" "$work/rootfs-audit" "$work/${filename%.tar.zst}" "$work/carbon-keys" "$output/release"; do
    [[ ! -e "$path" && ! -L "$path" ]] || { echo "Fresh build directory required: $path exists" >&2; exit 1; }
done
if [[ ! -f "$archive" ]]; then
    fetch "$base/$filename" "$archive.partial"
    verify "$IMAGEBUILDER_SHA256" "$archive.partial"
    mv "$archive.partial" "$archive"
else
    verify "$IMAGEBUILDER_SHA256" "$archive"
fi
tar --zstd -xf "$archive" -C "$work"
mv "$work/${filename%.tar.zst}" "$ib"
mkdir -p "$ib/tmp" "$ib/files" "$ib/packages"
# ImageBuilder's bundled LibreSSL cannot load the runner's OpenSSL 3 provider
# modules. Use a minimal compatible config for key generation; keep all APK
# signature verification enabled.
export OPENSSL_CONF="$work/openssl-host.cnf"
printf '%s\n' '# Minimal config for bundled ImageBuilder host crypto tools.' > "$OPENSSL_CONF"

# Carbon: check its signed release APK against the independently pinned key.
carbon="https://github.com/mrjoechen/luci-theme-carbon/releases/download/v$CARBON_VERSION"
mkdir -p "$work/carbon-keys"
fetch "$carbon/$CARBON_KEY" "$work/carbon-keys/$CARBON_KEY"
verify "$CARBON_KEY_SHA256" "$work/carbon-keys/$CARBON_KEY"
fetch "$carbon/$CARBON_APK" "$ib/packages/$CARBON_APK"
verify "$CARBON_APK_SHA256" "$ib/packages/$CARBON_APK"
make -C "$ib" _check_keys
"$ib/staging_dir/host/bin/apk" --keys-dir "$work/carbon-keys" verify "$ib/packages/$CARBON_APK"
make -C "$ib" package_index
python3 "$project/tests/test_packages_real.py" "$ib/staging_dir/host/bin/apk" "$output/migration.tar"
[[ -s "$ib/keys/local-private-key.pem" && -s "$ib/keys/local-public-key.pem" && -s "$ib/packages/packages.adb" ]] || {
    echo 'Local signed APK index was not generated; refusing to continue' >&2
    exit 1
}

cp -a "$project/files/common/." "$ib/files/"
cp -a "$project/files/$N1_SYSTEM/." "$ib/files/"
# The Carbon updater uses the signing key embedded in its own package.
# Do not globally trust third-party APK signatures on the router.
mkdir -p "$ib/files/usr/share/n1"
cp "$project/NOTICE" "$ib/files/usr/share/n1/NOTICE"
mkdir -p "$ib/files/etc/n1-build"
python3 "$project/scripts/build_metadata.py" "$N1_SYSTEM" "$N1_RESOLVED_ENV" > "$ib/files/etc/n1-build/build.env"

git -C "$project" rev-parse HEAD > "$ib/files/etc/n1-build/source-commit" 2>/dev/null || printf 'local-uncommitted\n' > "$ib/files/etc/n1-build/source-commit"
chmod 0755 "$ib/files/etc/uci-defaults/zz-spadesv-n1" "$ib/files/usr/bin/n1-diagnose" "$ib/files/usr/libexec/n1/proxy-preset.sh"

# Produce rootfs archives only. N1 images are made separately by Flippy packit.
sed -i -E \
    -e 's/^CONFIG_TARGET_ROOTFS_(CPIOGZ|EXT4FS|SQUASHFS)=y/# CONFIG_TARGET_ROOTFS_\1 is not set/' \
    -e 's/^CONFIG_TARGET_IMAGES_GZIP=y/# CONFIG_TARGET_IMAGES_GZIP is not set/' "$ib/.config"
grep -q '^CONFIG_TARGET_ROOTFS_TARGZ=y$' "$ib/.config"
# Pin the Carbon artifact for this BUILD only (release SHA256, signature and
# manifest), not the runtime /etc/apk/world. Carbon's own LuCI updater must
# be free to replace the package with a newer signed stable APK.
# HomeProxy and sing-box continue to use this ImmortalWrt release's feeds.
packages=$(sed -e 's/#.*//' -e '/^[[:space:]]*$/d' "$project/config/common.packages" "$project/config/$N1_SYSTEM/packages.txt" | tr '\n' ' ')
if [[ ${1:-} == --preflight ]]; then
    # Disposable, unprivileged APK tree only. No postinst scripts or image.
    # Never reuse this modified ImageBuilder in the actual build.
    [[ $(grep -Fc '$(APK) add --arch' "$ib/Makefile") == 2 ]]
    grep -Fq '$(FAKEROOT) $(STAGING_DIR_HOST)/bin/apk' "$ib/include/rootfs.mk"
    sed -i 's/$(APK) add --arch/$(APK) add --usermode --arch/' "$ib/Makefile"
    sed -i 's|$(FAKEROOT) $(STAGING_DIR_HOST)/bin/apk|$(STAGING_DIR_HOST)/bin/apk|' "$ib/include/rootfs.mk"
    manifest="$output/preflight.manifest"
    make --no-print-directory -s -C "$ib" manifest PROFILE=generic PACKAGES="$packages" >"$manifest"
else
    make -C "$ib" image PROFILE=generic PACKAGES="$packages" FILES="$ib/files" 2>&1 | tee "$output/imagebuilder.log"

    # Verify resolved package versions before packaging.
    manifest_dir="$ib/bin/targets/armsr/armv8"
    mapfile -t manifests < <(find "$manifest_dir" -maxdepth 1 -type f -name '*.manifest' | sort)
    [[ ${#manifests[@]} -eq 1 ]] || {
        echo 'Expected exactly one ImageBuilder manifest' >&2
        exit 1
    }
    manifest="${manifests[0]}"
fi
manifest_version() {
    awk -v pkg="$1" '$1 == pkg && $2 == "-" { print $3 }' "$manifest"
}
[[ "$(manifest_version luci-theme-carbon)" == "$CARBON_PACKAGE_VERSION" ]] || {
    echo "Unexpected Carbon version: $(manifest_version luci-theme-carbon)" >&2
    exit 1
}
for obsolete in luci-theme-argon luci-i18n-argon-config-zh-cn luci-app-argon-config; do
    [[ -z "$(manifest_version "$obsolete")" ]] || {
        echo "Retired Argon package present: $obsolete" >&2
        exit 1
    }
done
# No hardcoded proxy versions: use the official ImmortalWrt package resolver,
# then record the exact installed versions for audit and future comparisons.
: >"$output/resolved-package-versions.txt"
for pkg in "$PROXY_APP_PACKAGE" "$PROXY_CORE_PACKAGE" luci-theme-carbon; do
    installed=$(manifest_version "$pkg")
    [[ -n "$installed" ]] || {
        echo "Missing required package in ImageBuilder manifest: $pkg" >&2
        exit 1
    }
    printf '%s=%s\n' "$pkg" "$installed" >>"$output/resolved-package-versions.txt"
done
[[ -z "$(manifest_version luci-app-amlogic)" ]]
[[ -z "$(manifest_version luci-i18n-amlogic-zh-cn)" ]]
[[ -n "$(manifest_version autocore)" ]]
[[ -n "$(manifest_version coremark)" ]]

for pkg in luci-app-ttyd luci-i18n-ttyd-zh-cn btrfs-progs pv dosfstools e2fsprogs chattr uuidgen losetup tar blkid \
           ca-bundle curl firewall4 ip-full ucode-mod-digest kmod-inet-diag kmod-netlink-diag kmod-tun \
           kmod-nft-core kmod-nf-tproxy kmod-nft-tproxy kmod-nf-socket kmod-nft-socket kmod-dummy \
           kmod-nfnetlink kmod-nfnetlink-queue kmod-nft-queue; do
    [[ -n "$(manifest_version "$pkg")" ]] || {
        echo "Required package missing in manifest: $pkg" >&2
        exit 1
    }
done

if [[ ${1:-} == --preflight ]]; then
    targets=("$ib"/build_dir/target-*/root-armsr)
    [[ ${#targets[@]} == 1 && -d ${targets[0]} ]]
    tree=${targets[0]}
    python3 "$project/scripts/runtime_tools.py" "$tree"
    cp -a "$ib/files/etc/n1-build" "$tree/etc/"
    # The manifest tree has no FILES overlay. Supply only our shutdown entry.
    for asset in usr/share/{rpcd/acl.d,luci/menu.d}/n1-poweroff.json www/luci-static/resources/view/system/n1-poweroff.js; do
        [[ ! -e "$tree/$asset" && ! -L "$tree/$asset" ]]
        install -D -m 0644 "$ib/files/$asset" "$tree/$asset"
    done
else
    mapfile -t roots < <(find "$manifest_dir" -maxdepth 1 -type f -name '*rootfs.tar.gz' ! -name '*-targz-rootfs.tar.gz')
    [[ ${#roots[@]} -eq 1 ]] || { echo 'Expected exactly one rootfs archive' >&2; exit 1; }
    tree="$work/rootfs-audit"
    [[ ! -e "$tree" ]] || { echo "Fresh work directory required: $tree exists" >&2; exit 1; }
    mkdir -p "$tree"
    tar -xzpf "${roots[0]}" -C "$tree"
    python3 "$project/scripts/rootfs_attributes.py" "${roots[0]}" "$tree" "$output/rootfs-attributes.json"

fi

# Keep optional VPN and traffic-control drivers available for kernel requests
# without adding them to the default boot workload.
python3 "$project/scripts/network_deps.py" "$tree" "$manifest"

# Register the dummy driver without creating an unused dummy0 on every boot.
# Nikki creates its own named device on demand.
dummy="$tree/etc/modules.d/34-dummy"
[[ "$(cat "$dummy")" == dummy ]] || { echo 'Unexpected kmod-dummy autoload entry' >&2; exit 1; }
printf '%s\n' 'dummy numdummies=0' > "$dummy"

# Check the selected Flippy kernel, never the generic ImageBuilder ABI.
kernel="$project/.work/kernel-$KERNEL_VERSION.tar.gz"
if [[ ! -f "$kernel" ]]; then
    fetch "https://github.com/ophub/kernel/releases/download/kernel_flippy/$KERNEL_VERSION.tar.gz" "$kernel.partial"
    verify "$KERNEL_SHA256" "$kernel.partial"
    mv "$kernel.partial" "$kernel"
fi
python3 "$project/scripts/check-kernel.py" "$kernel" "$output/kernel-audit.json" "$tree"

# Preserve the tested default fallback when the configured hostname is empty.
# Patch the unpacked rootfs, not upstream LuCI or the entire init script.
system_init="$tree/etc/init.d/system"
[[ -f "$system_init" ]] || { echo 'Missing system init script' >&2; exit 1; }
if grep -Fq 'hostname:string:OpenWrt' "$system_init"; then
    sed -i "s/hostname:string:OpenWrt/hostname:string:$DISTRIBUTION/" "$system_init"
elif ! grep -Fq "hostname:string:$DISTRIBUTION" "$system_init"; then
    echo 'Unknown hostname fallback; refusing to patch' >&2
    exit 1
fi
grep -Fq "hostname:string:$DISTRIBUTION" "$system_init"

if [[ ${1:-} == --preflight ]]; then
    python3 "$project/tests/test_luci_updates.py" "$tree" "$manifest"
fi
python3 "$project/scripts/luci_assets.py" "$tree"
python3 "$project/tests/test_network_sync.py" "$tree/lib/functions/network.sh"
python3 "$project/tests/test_native_flash.py" \
    "$tree/www/luci-static/resources/view/system/flash.js" \
    "$tree/usr/share/rpcd/acl.d/luci-mod-system.json"
for script in "$tree"/www/luci-static/resources/{n1/*.js,view/system/n1_flash_*.js,view/status/include/11_n1_*.js}; do
    node --check "$script"
done
node --check "$tree/www/luci-static/resources/view/system/flash.js"
node --check "$tree/www/luci-static/resources/ui.js"
# Detect changes to the resolved APK set between runners, even with unchanged feed URLs.
manifest_hash=$(sort "$manifest" | sha256sum | cut -d' ' -f1)
if [[ ${1:-} == --preflight ]]; then
    printf '%s\n' "$manifest_hash" >"$output/preflight.sha256"
    exit 0
fi
if [[ -n ${N1_MANIFEST_SHA256+x} && "$manifest_hash" != "$N1_MANIFEST_SHA256" ]]; then
    echo 'Package versions changed after preflight' >&2
    exit 1
fi
(cd "$tree"; find etc/apk/keys -type f -exec sha256sum {} \;) >"$tree/etc/n1-build/apk-keys.sha256"

# Retain official source identifiers for provenance.
sed -i -E '/^DISTRIB_(SOURCEREPO|SOURCECODE|SOURCEBRANCH)=/d' "$tree/etc/openwrt_release"
cat >> "$tree/etc/openwrt_release" <<EOF2
DISTRIB_SOURCEREPO='$SOURCE_REPOSITORY'
DISTRIB_SOURCECODE='$N1_SYSTEM'
DISTRIB_SOURCEBRANCH='$FIRMWARE_VERSION'
EOF2

# Generic official .ko files are used only during dependency resolution.
# Flippy replaces /lib/modules with matching N1 modules at packaging time.
# Disable the generic kmods feed on the device to prevent later installation
# of an official armsr module into the different Flippy runtime kernel.
while IFS= read -r -d '' feed; do
    sed -i '\|^[^#].*/kmods/|s|^|# Disabled on N1 (Flippy runtime kernel): |' "$feed"
done < <(find "$tree/etc/apk" -type f \( -name '*.list' -o -name '*.conf' \) -print0)

cp "$ib/.config" "$output/imagebuilder.config"
find "$manifest_dir" -maxdepth 1 -type f -name '*.manifest' -exec cp {} "$output/" \;
cp "$ib/files/etc/n1-build/build.env" "$output/build.env"
cp "$tree/etc/n1-build/build-revision" "$output/build-revision.txt"
cp "$ib/repositories" "$output/imagebuilder-repositories.txt"
(cd "$ib"; find dl packages -type f -name '*.apk' -print0 | sort -z | xargs -0 -r sha256sum) > "$output/package-sha256sums.txt"
python3 "$project/scripts/check-rootfs.py" "$tree" "$output/rootfs-audit.json"

# A non-root extraction changes archive ownership. Restore root ownership
# numerically when re-packing, as verified by the earlier N1 investigation.
tar --numeric-owner --owner=0 --group=0 -czf "$output/n1-$N1_SYSTEM-$FIRMWARE_VERSION-rootfs.tar.gz" -C "$tree" .
python3 - "$output/n1-$N1_SYSTEM-$FIRMWARE_VERSION-rootfs.tar.gz" <<'PY'
import sys, tarfile
with tarfile.open(sys.argv[1]) as archive:
    wrong = [m.name for m in archive if m.uid != 0 or m.gid != 0]
assert not wrong, wrong[:10]
PY
echo 'Rootfs ready. This archive is not itself a bootable N1 disk image.'
