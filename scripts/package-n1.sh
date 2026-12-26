#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-only
# SPDX-FileCopyrightText: 2026 SpadesV
set -Eeuo pipefail
project=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
source "$project/scripts/lib.sh"
[[ -n "${N1_RESOLVED_ENV:-}" && -s "$N1_RESOLVED_ENV" ]] || {
    echo 'Missing resolved-upstream build lock; refusing to package N1 firmware' >&2
    exit 1
}
if [[ -n "${N1_WORK_DIR:-}" ]]; then N1_WORK_DIR=$(realpath "$N1_WORK_DIR"); fi
upstream=$(realpath "${1:?Pass the pinned Flippy checkout directory}")
[[ $(git -C "$upstream" rev-parse HEAD) == "$PACKIT_COMMIT" ]]
mkdir -p "$project/.work" "$project/dist"
mkdir "$project/dist/release" "$project/.work/kernel"
kernel="$project/.work/kernel-$KERNEL_VERSION.tar.gz"
if [[ ! -f "$kernel" ]]; then
    curl --fail --location --retry 3 --max-time 600 \
        "https://github.com/ophub/kernel/releases/download/kernel_flippy/$KERNEL_VERSION.tar.gz" -o "$kernel"
fi
python3 "$project/scripts/check-kernel.py" "$kernel" "$project/dist/kernel-audit.json"
tar -xzf "$kernel" -C "$project/.work/kernel"
cp "$project/dist/n1-immortalwrt-$FIRMWARE_VERSION-rootfs.tar.gz" "$upstream/openwrt-armsr-armv8-generic-rootfs.tar.gz"
python3 "$project/scripts/prepare-flippy.py" "$upstream"
# This file overrides upstream defaults; there is no latest-version selection.
cat > "$upstream/whoami" <<EOF
WHOAMI=spadesv
OPENWRT_VER=$FIRMWARE_VERSION
KERNEL_VERSION=$KERNEL_RELEASE
KERNEL_PKG_HOME=$project/.work/kernel/$KERNEL_VERSION
SW_FLOWOFFLOAD=1
HW_FLOWOFFLOAD=0
SFE_FLOW=0
EOF
(
    cd "$upstream"
    sudo env N1_PROJECT="$project" N1_PACKIT="$upstream" N1_WORK_DIR="${N1_WORK_DIR:-}" N1_RESOLVED_ENV="$N1_RESOLVED_ENV" bash ./mk_s905d_n1.sh
) 2>&1 | tee "$project/dist/packaging.log"
mapfile -t images < <(find "$upstream/output" -maxdepth 1 -type f -name "openwrt_s905d_n1_*k${KERNEL_RELEASE}*.img")
[[ ${#images[@]} -eq 1 ]] || { echo 'Expected exactly one N1 disk image' >&2; exit 1; }
python3 "$project/scripts/n1_layout.py" "${images[0]}"
image_bytes=$(stat -c %s "${images[0]}")
[[ $image_bytes -ge 536870912 && $image_bytes -le 2147483648 ]] || {
    echo '镜像大小超出 N1 升级程序支持范围，已停止打包。' >&2
    exit 1
}
# The package name must agree with the revision already embedded in LuCI.
name="immortalwrt-${FIRMWARE_VERSION}"
if [[ -n "${N1_BUILD_NUMBER:-}" || -n "${GITHUB_RUN_NUMBER:-}" ]]; then
    read -r revision _ < "$project/dist/build-revision.txt"
    [[ "$revision" =~ ^r[1-9][0-9]*(\.[1-9][0-9]*)?$ && "$revision" == "r${N1_BUILD_NUMBER:-}" ]] || {
        echo '固件构建编号无效，已停止打包。' >&2
        exit 1
    }
    name+="-$revision"
fi
name+="-${KERNEL_RELEASE}.img.gz"
gzip -c "${images[0]}" > "$project/dist/release/$name"
sudo env N1_SYSTEM="$N1_SYSTEM" N1_RESOLVED_ENV="$N1_RESOLVED_ENV" \
    bash "$project/scripts/verify-image.sh" "$project/dist/release/$name"
(cd "$project/dist/release"; sha256sum -- *.img.gz > SHA256SUMS)
