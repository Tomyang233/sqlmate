#!/bin/sh
# 由 ssh-action 发送到生产主机执行。只更新本轮成功发布的服务。
set -eu
cd "${DEPLOY_PATH:?}"
: "${PUBLIC_HOST:?}"
umask 077
config=${DEPLOY_CONFIG:-.env}
[ -f "$config" ] && [ -w "$config" ] || { echo "部署配置缺失或不可写" >&2; exit 1; }

compose() {
  docker compose --env-file "$config" -f deploy/docker-compose.prod.yml "$@"
}

# 记录正在运行的镜像，避免从后端版本推算前端版本。
current_image() {
  container=$(compose ps -q "$1")
  if [ -n "$container" ]; then
    docker inspect --format '{{.Config.Image}}' "$container"
  fi
}

set_image() {
  if grep -q "^$1=" "$config"; then
    sed -i "s|^$1=.*|$1=$2|" "$config"
  else
    printf '\n%s=%s\n' "$1" "$2" >> "$config"
  fi
}

if [ "${ROLLBACK:-false}" = true ]; then
  API_IMAGE=$(sed -n '1p' .last-good-tag)
  previous_web=$(sed -n '2p' .last-good-tag)
  : "${API_IMAGE:?没有可回滚的 API 镜像}"
  RELEASE_WEB=false
  if [ -n "$previous_web" ]; then
    WEB_IMAGE=$previous_web
    RELEASE_WEB=true
  fi
else
  repo=$(printf '%s' "${RELEASE_REPO:?}" | tr '[:upper:]' '[:lower:]')
  API_IMAGE="ghcr.io/$repo/api:sha-${RELEASE_SHA:?}"
  if [ "${RELEASE_WEB:?}" = true ]; then
    WEB_IMAGE="ghcr.io/$repo/web:sha-$RELEASE_SHA"
  fi
fi

export API_IMAGE
set -- api
if [ "$RELEASE_WEB" = true ]; then
  export WEB_IMAGE
  set -- api web
fi

# 拉取失败时保留现有部署配置和回滚记录。
if [ "${ROLLBACK:-false}" != true ]; then
  compose pull "$@"
  old_api=$(current_image api)
  : "${old_api:?请先完成生产服务首次启动}"
  old_web=''
  if [ "$RELEASE_WEB" = true ]; then
    old_web=$(current_image web)
    : "${old_web:?请先完成前端首次启动}"
  fi
  if [ "$old_api" != "$API_IMAGE" ] || { [ "$RELEASE_WEB" = true ] && [ "$old_web" != "$WEB_IMAGE" ]; }; then
    printf '%s\n%s\n' "$old_api" "$old_web" > .last-good-tag.tmp
    mv .last-good-tag.tmp .last-good-tag
  fi
fi

set_image API_IMAGE "$API_IMAGE"
if [ "$RELEASE_WEB" = true ]; then
  set_image WEB_IMAGE "$WEB_IMAGE"
fi
compose up -d --no-deps --no-build --wait "$@"
# Nginx 需要重新解析重建后的容器地址。
compose exec -T proxy nginx -s reload
curl -fsS --retry 4 --retry-connrefused "https://$PUBLIC_HOST/api/health"
