#!/usr/bin/env bash
# 由 m6-loop.sh 通过 SSH 送到 NanoPi M6 (/opt/better-video) 执行。
set -euo pipefail

REPO=kindmitaishere/mitahill-better-video-transcription-lite
LOCAL_REPO=better-video
LOCAL_IMAGE="${LOCAL_REPO}:latest"
ROLLBACK_IMAGE="${LOCAL_REPO}:rollback"
CONTAINER_NAME=better-video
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
  printf 'services:\n  %s:\n    container_name: %s\n    image: %s\n' "$SERVICE" "$CONTAINER_NAME" "$1" > "$OVERRIDE.tmp"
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
  local ref
  while read -r ref; do
    [ -n "$ref" ] || continue
    docker rmi "$ref" 2>/dev/null || true
  done < <(docker images --no-trunc --format '{{.Repository}}:{{.Tag}}' "$REPO" | awk '$1 !~ /:<none>$/')
  while read -r ref; do
    [ -n "$ref" ] || continue
    [ "$ref" = "$LOCAL_IMAGE" ] && continue
    docker rmi "$ref" 2>/dev/null || true
  done < <(docker images --no-trunc --format '{{.Repository}}:{{.Tag}}' "$LOCAL_REPO" | awk '$1 !~ /:<none>$/')
  rm -f .deploy-rollback-image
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

has_rollback=0
if [ -n "$old" ] && [ "$old" != "$new" ]; then
  docker tag "$old" "$ROLLBACK_IMAGE"
  printf '%s\n' "$ROLLBACK_IMAGE" > .deploy-rollback-image
  has_rollback=1
fi

docker tag "$new" "$LOCAL_IMAGE"
write_image "$LOCAL_IMAGE"
echo "-- 切换到 $LOCAL_IMAGE ($digest)"
if compose up -d --pull never --force-recreate "$SERVICE" && wait_healthy; then
  cleanup_old_images
  echo "部署成功：$IMAGE_REF -> $LOCAL_IMAGE ($digest)"
  compose ps
  exit 0
fi

echo "新版本启动或健康检查失败" >&2
compose logs --tail=50 "$SERVICE" >&2 || true
if [ "$has_rollback" = "1" ]; then
  docker tag "$ROLLBACK_IMAGE" "$LOCAL_IMAGE"
  write_image "$LOCAL_IMAGE"
  if compose up -d --pull never --force-recreate "$SERVICE" && wait_healthy; then
    cleanup_old_images
    echo "已恢复上一版本：$LOCAL_IMAGE" >&2
  else
    echo "回滚失败，需要人工处理；上一镜像保留为 $ROLLBACK_IMAGE" >&2
  fi
fi
exit 1
