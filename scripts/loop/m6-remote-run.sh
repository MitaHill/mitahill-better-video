#!/usr/bin/env bash
# 由 m6-loop.sh 通过 SSH 送到 NanoPi M6 (/opt/better-video) 执行。
set -euo pipefail

REPO=kindmitaishere/mitahill-better-video-transcription-lite
SERVICE=transcription-lite
COMPOSE_FILE="${COMPOSE_FILE:-compose.yaml}"
IMAGE_REF="${IMAGE_REF:-$REPO:${TAG:-latest}}"
OVERRIDE=.deploy-image.yml

# 防止并发部署互相覆盖。
exec 9>.deploy.lock
flock -n 9 || { echo "已有部署正在进行" >&2; exit 1; }

compose() {
  if [ -f "$OVERRIDE" ]; then
    docker compose -f "$COMPOSE_FILE" -f "$OVERRIDE" "$@"
  else
    docker compose -f "$COMPOSE_FILE" "$@"
  fi
}

write_image() {
  printf 'services:\n  %s:\n    image: %s\n' "$SERVICE" "$1" > "$OVERRIDE.tmp"
  mv "$OVERRIDE.tmp" "$OVERRIDE"
}

read_env_var() {
  local key="$1" default_val="$2" val=""
  if [ -f .env ]; then
    val=$(awk -F= -v k="$key" '$1 == k {sub(/^[^=]*=/, ""); print; exit}' .env | tr -d "\"'[:space:]")
  fi
  printf '%s' "${val:-$default_val}"
}

wait_healthy() {
  local host port deadline out
  host=$(read_env_var BETTERVIDEO_BIND_ADDRESS 127.0.0.1)
  [ "$host" = "0.0.0.0" ] && host=127.0.0.1
  port=$(read_env_var BETTERVIDEO_PORT 8501)
  deadline=$((SECONDS + ${HEALTH_TIMEOUT_SECONDS:-120}))
  while [ "$SECONDS" -lt "$deadline" ]; do
    if out=$(curl -fsS -m 3 "http://${host}:${port}/api/health" 2>/dev/null) &&
       printf '%s' "$out" | python3 -c 'import json,sys; d=json.load(sys.stdin); sys.exit(0 if d.get("status")=="ok" and d.get("db")=="ok" and d.get("worker")=="running" else 1)'; then
      echo "健康检查通过：$out"
      return 0
    fi
    sleep 2
  done
  return 1
}

current_container_id() {
  compose ps -q "$SERVICE" 2>/dev/null | head -n 1 || true
}

check_idle() {
  local cid
  cid=$(current_container_id)
  if [ -n "$cid" ]; then
    docker exec "$cid" python3 -c 'import os,sqlite3,sys; p=os.getenv("DB_PATH", "/workspace/storage/data/tasks.db"); c=sqlite3.connect("file:"+p+"?mode=ro", uri=True); n=c.execute("SELECT COUNT(*) FROM task_queue WHERE status IN (\"PENDING\", \"PROCESSING\")").fetchone()[0]; print("活动任务:", n); sys.exit(1 if n else 0)' \
      || { echo "服务仍有活动任务或无法确认任务状态，暂缓部署" >&2; exit 1; }
  fi
}

cleanup_old_images() {
  local active_id="$1"
  local keep_id="${2:-}"
  local ref id
  while read -r ref id; do
    [ -n "$ref" ] || continue
    [ "$id" = "$active_id" ] && continue
    [ -n "$keep_id" ] && [ "$id" = "$keep_id" ] && continue
    docker rmi "$ref" 2>/dev/null || true
  done < <(docker images --no-trunc --format '{{.Repository}}:{{.Tag}} {{.ID}}' "$REPO" | awk '$1 !~ /:<none>$/')
  docker image prune -f >/dev/null 2>&1 || true
}

[ -f "$COMPOSE_FILE" ] || { echo "缺少 $COMPOSE_FILE" >&2; exit 1; }
[ -f .env ] || { echo ".env 必须是文件" >&2; exit 1; }

old_cid=$(current_container_id)
old=""
if [ -n "$old_cid" ]; then
  old=$(docker inspect "$old_cid" --format '{{.Image}}' 2>/dev/null || true)
fi

check_idle
echo "-- 拉取 ${IMAGE_REF}"
docker pull "$IMAGE_REF"
new=$(docker image inspect "$IMAGE_REF" --format '{{.Id}}')
digest=$(docker image inspect "$IMAGE_REF" --format '{{range .RepoDigests}}{{println .}}{{end}}' | awk -v repo="$REPO@" 'index($0, repo)==1 {print; exit}')
[ -n "$digest" ] || { echo "无法取得候选镜像 digest" >&2; exit 1; }
[ "$(docker image inspect "$digest" --format '{{.Id}}')" = "$new" ] \
  || { echo "候选镜像 digest 不匹配" >&2; exit 1; }
compose config --quiet
check_idle

rollback_tag=""
if [ -n "$old" ]; then
  rollback_tag="$REPO:rollback-$(date +%Y%m%d-%H%M%S)"
  docker tag "$old" "$rollback_tag"
  printf '%s\n' "$rollback_tag" > .deploy-rollback-image
  echo "回滚镜像已保留：$rollback_tag ($old)"
fi

write_image "$digest"
echo "-- 切换到 $digest"
if compose up -d --pull never --force-recreate "$SERVICE" && wait_healthy; then
  cleanup_old_images "$new" "$old"
  echo "部署成功：$IMAGE_REF -> $digest"
  compose ps
  exit 0
fi

echo "新版本启动或健康检查失败" >&2
compose logs --tail=50 "$SERVICE" >&2 || true
if [ -n "$rollback_tag" ]; then
  write_image "$rollback_tag"
  if compose up -d --pull never --force-recreate "$SERVICE" && wait_healthy; then
    echo "已恢复上一版本：$rollback_tag" >&2
  else
    echo "回滚失败，需要人工处理；上一镜像保留为 $rollback_tag" >&2
  fi
fi
exit 1
