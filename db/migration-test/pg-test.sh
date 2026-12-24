#!/usr/bin/env bash
# 隔离迁移验证库管理脚本：只操作 sqlmate-mig-test 这个 compose project，
# 不触碰主库（sqlmate / sqlmate-pg / 127.0.0.1:5432）。
set -euo pipefail
DIR="$(cd "$(dirname "$0")" && pwd)"
COMPOSE=(docker compose -f "$DIR/docker-compose.yml")
NAME=sqlmate-mig-test-pg

psql_admin() {
  # 从 .env 取口令，不在命令行回显
  set -a; # shellcheck disable=SC1091
  source "$DIR/.env" || { echo "缺少 $DIR/.env，先按 .env.example 创建" >&2; exit 1; }
  set +a
  PGPASSWORD="$MIG_TEST_PG_PASSWORD" "${COMPOSE[@]}" exec -T postgres \
    psql -U olist -d olist -v ON_ERROR_STOP=1 "$@"
}

case "${1:-status}" in
  start)
    "${COMPOSE[@]}" up -d --wait --wait-timeout 75
    ;;
  stop)
    "${COMPOSE[@]}" stop
    ;;
  reset)
    # 销毁数据卷并重建：用于重复应用 / 失败路径验证
    "${COMPOSE[@]}" down -v
    "${COMPOSE[@]}" up -d
    ;;
  apply09)
    # 幂等复验：对已有数据卷重新应用偏好迁移脚本
    docker exec -i "$NAME" psql -U olist -d olist -v ON_ERROR_STOP=1 \
      < "$DIR/../init/09_session_preferences.sql"
    ;;
  status)
    "${COMPOSE[@]}" ps
    ;;
  clean)
    "${COMPOSE[@]}" down -v
    echo "已销毁容器与数据卷（测试数据一并清除，主库不受影响）"
    ;;
  psql)
    shift
    psql_admin "$@"
    ;;
  *)
    echo "用法: $0 {start|stop|reset|apply09|status|clean|psql [psql 参数]}" >&2
    exit 1
    ;;
esac
