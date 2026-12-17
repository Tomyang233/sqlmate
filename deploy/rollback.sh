#!/usr/bin/env bash
# 回滚到上一可用版本（阶段 7.1）。
# 依赖：部署目录 .env 中的 API_IMAGE / WEB_IMAGE，以及 CD 写入的 .last-good-tag。
# 用法：./deploy/rollback.sh            # 回到 .last-good-tag 记录的版本
set -euo pipefail

cd "$(dirname "$0")"

if [[ ! -f .last-good-tag ]]; then
  echo "缺少 .last-good-tag：还没有发布记录，无法自动回滚" >&2
  exit 1
fi

previous="$(cat .last-good-tag)"
if [[ -z "$previous" ]]; then
  echo ".last-good-tag 为空：没有可回滚的版本" >&2
  exit 1
fi

# 把 API_IMAGE 换回上一版；web 镜像同步换到同一次发布
web_previous="${previous%/api:*}/web:${previous##*:}"

set_env() {
  key="$1"
  value="$2"
  if grep -q "^${key}=" .env; then
    sed -i "s|^${key}=.*|${key}=${value}|" .env
  else
    echo "${key}=${value}" >> .env
  fi
}

set_env API_IMAGE "$previous"
set_env WEB_IMAGE "$web_previous"

docker compose -f docker-compose.prod.yml pull
docker compose -f docker-compose.prod.yml up -d --remove-orphans

echo "已回滚到：${previous}"
curl -fsS "https://${PUBLIC_HOST:?请设置 PUBLIC_HOST}/api/health"
