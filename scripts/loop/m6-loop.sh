#!/usr/bin/env bash
# NanoPi M6 开发交付循环：提交 -> 推送触发 ARM64 CI -> 等待构建测试推送 -> 自动部署到 workbox 并健康检查
# 用法：scripts/loop/m6-loop.sh [ship ["提交信息"]|sync|deploy|check]
set -Eeuo pipefail

LOOP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "$LOOP_DIR/../.." && pwd)"
BRANCH=nanopi-m6
WORKFLOW=build-transcription-lite.yml
IMAGE_REPO=kindmitaishere/mitahill-better-video-transcription-lite
REMOTE_HOST="${M6_HOST:-workbox}"
REMOTE_DIR="${M6_REMOTE_DIR:-/opt/better-video}"

cd "$ROOT_DIR"

log() { prog_dirty; printf '\n==> %s\n' "$*"; }
die() { prog_fail_current; printf '错误：%s\n' "$*" >&2; exit 1; }

need_m6_branch() {
  [ "$(git branch --show-current)" = "$BRANCH" ] \
    || die "当前不在 $BRANCH 分支，请先 git switch $BRANCH"
}

remote_m6() {
  ssh -o ConnectTimeout=10 -o BatchMode=yes "$REMOTE_HOST" "$@"
}

check_m6_remote() {
  remote_m6 true 2>/dev/null \
    || die "无法连接 ${REMOTE_HOST}，请确认 ssh ${REMOTE_HOST} 免密登录可用"
}

# shellcheck source=scripts/loop/progress.sh
. "$LOOP_DIR/progress.sh"

check() {
  prog_next
  need_m6_branch
  gh auth status >/dev/null 2>&1 || die "gh 未登录，请先 gh auth login"
  check_m6_remote
  prog_end done "分支 ${BRANCH}，gh 已登录，${REMOTE_HOST} 可连接"
}

sync_branch() {
  prog_next
  need_m6_branch
  git diff --quiet && git diff --cached --quiet || die "有未提交的改动，请先提交或暂存"
  prog_dirty
  git pull --ff-only origin "$BRANCH"
  prog_end done
}

deploy() {
  local tag="${DEPLOY_TAG:-latest}"
  local image="${DEPLOY_IMAGE:-$IMAGE_REPO:$tag}"
  [[ "$image" =~ ^kindmitaishere/mitahill-better-video-transcription-lite:([a-zA-Z0-9_.-]+)$ ]] \
    || die "无效的部署镜像引用：$image"
  prog_next
  check_m6_remote
  prog_dirty
  local quoted_dir
  printf -v quoted_dir '%q' "$REMOTE_DIR"
  remote_m6 "cd $quoted_dir && IMAGE_REF=$image bash -s" < "$LOOP_DIR/m6-remote-run.sh"
  prog_end done "已部署 ${image} 到 ${REMOTE_HOST}（旧镜像已自动清理）"
}

ship() {
  local msg="${1:-}"
  check

  prog_next
  if ! git diff --quiet || ! git diff --cached --quiet; then
    [ -n "$msg" ] || die "有未提交的改动，请给出提交信息：scripts/loop/m6-loop.sh ship \"feat: ...\""
    prog_dirty
    git add -u
    git commit -m "$msg"
    prog_end done
  else
    prog_end skip "工作区干净，直接推送已有提交"
  fi

  prog_next
  git fetch origin "$BRANCH"
  git merge-base --is-ancestor "origin/$BRANCH" HEAD \
    || die "远程 $BRANCH 有本机没有的提交，请先执行 scripts/loop/m6-loop.sh sync"

  local sha
  sha=$(git rev-parse HEAD)
  if git log -1 --format=%B | grep -qF '[skip ci]'; then
    die "最新提交含 [skip ci]，不会触发构建，无镜像可部署"
  fi

  prog_dirty
  git push origin "$BRANCH"
  prog_end done "${sha:0:7}"

  prog_next
  local run_id=""
  for _ in $(seq 1 30); do
    run_id=$(gh run list --workflow "$WORKFLOW" --branch "$BRANCH" --commit "$sha" \
      --limit 1 --json databaseId --jq '.[0].databaseId // empty')
    [ -n "$run_id" ] && break
    sleep 4
  done
  [ -n "$run_id" ] || die "2 分钟内没有找到该提交触发的构建，请到 Actions 页面查看"

  prog_dirty
  if ! gh run watch "$run_id" --interval 15 --exit-status; then
    log "CI 未成功完成，失败步骤日志（末尾 80 行）"
    gh run view "$run_id" --log-failed | tail -80
    die "CI 未通过，未部署到 ${REMOTE_HOST}"
  fi
  prog_end done "ARM64 构建、测试与推送全部通过"

  DEPLOY_IMAGE="$IMAGE_REPO:sha-$sha" deploy
}

trap 'prog_fail_current' ERR INT TERM

case "${1:-ship}" in
  ship)
    prog_init "前置检查" "提交本地改动" "推送 ${BRANCH} 触发构建" \
              "等待 GitHub Actions ARM64 构建与测试" "自动部署到 ${REMOTE_HOST} 并健康检查"
    ship "${2:-}" ;;
  sync)
    prog_init "拉取 ${BRANCH} 最新提交"
    sync_branch ;;
  deploy)
    prog_init "自动部署到 ${REMOTE_HOST} 并健康检查"
    deploy ;;
  check)
    prog_init "前置检查"
    check ;;
  *) die "未知参数：$1（可用：ship sync deploy check）" ;;
esac
