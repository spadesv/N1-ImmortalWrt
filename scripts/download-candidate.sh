#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-only
set -euo pipefail

fail() { echo "$1" >&2; exit 1; }
[[ "$CANDIDATE" =~ ^r[1-9][0-9]*(\.[1-9][0-9]*)?$ ]] || fail '请填写固件编号，例如 r26 或 r26.1。'
revision=$CANDIDATE
prefix="N1-ImmortalWrt-$revision"
api="repos/$GH_REPO/actions"

# Order by upload time, including reruns of older workflows. Match the
# previous naming scheme only when the embedded run ID is genuine.
gh api "$api/artifacts?per_page=100" --paginate > artifacts.json
jq -sr --arg prefix "$prefix" '
    [.[].artifacts[] | select(.workflow_run.head_branch == "main")
     | select(.name == ($prefix + "-test") or .name == ($prefix + "-arm64") or
         ((.name | startswith($prefix)) and
          (.name | ltrimstr($prefix) | test("^-[1-9][0-9]*-[1-9][0-9]*-test$"))))
    ] | sort_by(.created_at,.id) | reverse[]
      | [.workflow_run.id,.name,.expired] | @tsv
' artifacts.json > candidates.tsv
found=false
while IFS=$'\t' read -r run name expired; do
    [[ $run =~ ^[1-9][0-9]*$ ]] || fail '构建记录无效。'
    gh api "$api/runs/$run" > run.json
    jq -e --arg repo "$GH_REPO" --argjson id "$run" '
        .id == $id and .path == ".github/workflows/build.yml" and
        .event == "workflow_dispatch" and .head_branch == "main" and
        .head_repository.full_name == $repo and .conclusion == "success" and
        (.head_sha | test("^[0-9a-f]{40}$"))
    ' run.json >/dev/null || continue
    [[ $expired == false ]] || fail '最新测试包已过期，请重新构建并验收。'
    attempt=$(jq -r .run_attempt run.json)
    [[ $attempt =~ ^[1-9][0-9]*$ ]] || fail '构建记录无效。'
    sha=$(jq -r .head_sha run.json)
    found=true
    break
done < candidates.tsv
[[ $found == true ]] || fail '未找到该编号成功构建的测试包。'
echo "下载已通过检查的测试包 https://github.com/$GH_REPO/actions/runs/$run"
# Fetch immutable IDs. A missing half of the latest successful pair must
# stop publication, even if an older run has a complete pair.
if [[ $name == "$prefix-test" || $name == "$prefix-arm64" ]]; then
    pair=$(jq -ser --argjson run "$run" --arg prefix "$prefix" '
        [.[].artifacts[] | select(.workflow_run.id == $run and .expired == false)] |
        map(select(.name == ($prefix + "-test"))) as $fw |
        map(select(.name == ($prefix + "-arm64"))) as $arm |
        select(($fw|length) == 1 and ($arm|length) == 1) |
        [$fw[0].id, $fw[0].digest, $arm[0].id, $arm[0].digest] | @tsv
    ' artifacts.json) || fail '固件或 ARM64 验收报告缺失、重复或已过期，请重新构建并验收。'
    read -r firmware_id firmware_digest report_id report_digest <<< "$pair"
    download_zip() {
        local id=$1 sum=$2 file=$3
        [[ $id =~ ^[1-9][0-9]*$ && $sum =~ ^sha256:[0-9a-f]{64}$ ]] || fail '构建产物校验信息无效。'
        gh api "$api/artifacts/$id/zip" > "$file"
        echo "${sum#sha256:}  $file" | sha256sum -c - || fail '构建产物校验失败。'
    }
    download_zip "$report_id" "$report_digest" arm64.zip
    unzip -p arm64.zip arm64-report.txt > arm64-report.txt
    download_zip "$firmware_id" "$firmware_digest" firmware.zip
    unzip -q firmware.zip -d firmware
else
    [[ $name == "$prefix-$run-$attempt-test" ]] || fail '该构建已重新运行，请重新验收测试包。'
    gh run download "$run" --name "$name" --dir firmware
fi
tag=$(cat firmware/candidate.txt)
[[ $tag =~ ^immortalwrt-[0-9]+\.[0-9]+\.[0-9]+-(r[1-9][0-9]*(\.[1-9][0-9]*)?)-6\.18\.[0-9]+-flippy-[0-9]+\+o?$ ]]
[[ ${BASH_REMATCH[1]} == "$revision" ]]
grep -Fx "Project commit: $sha" firmware/image-audit.txt
digest=$(sha256sum "firmware/release/$tag.img.gz" | cut -d' ' -f1)
[[ "$digest" == "$(cat firmware/candidate-sha256.txt)" ]] || fail '测试包校验失败。'
if [[ -n ${firmware_id:-} ]]; then
    expected="N1-ARM64 $run $attempt $firmware_id $firmware_digest $digest"
    [[ $(head -n 1 arm64-report.txt) == "$expected" ]] || fail 'ARM64 验收报告与本次构建的固件不匹配。'
    grep -Fxq "dist/release/$tag.img.gz: OK" arm64-report.txt || fail 'ARM64 验收报告缺少镜像校验结果。'
fi
kind=大版本更新
if [[ $revision == *.* ]]; then kind=小版本更新; fi
{
    echo "BUILD_SHA=$sha"
    echo "BUILD_RUN_ID=$run"
    echo "FIRMWARE_ARTIFACT=n1-firmware-$run-$attempt"
    echo "RELEASE_TAG=$tag"
    echo "UPDATE_TYPE=$kind"
} >> "$GITHUB_ENV"
