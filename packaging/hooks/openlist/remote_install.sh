#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

SOURCE_DIR="${1:-}"
CONFIG_FILE="${2:-}"
INSTALL_DIR="${INSTALL_DIR:-/opt/tg2cloud-openlist}"
BACKUP_DIR="/opt/tg2cloud-openlist-backups"
BOT_SERVICE="tg2cloud-openlist-bot"
BOT_CONTAINER="tg2cloud-openlist-bot"
OPENLIST_SERVICE="openlist"
OPENLIST_CONTAINER="tg2cloud-openlist"
BACKUP=""
DATABASE_BACKUP=""
DATABASE_NAME=""
DATABASE_BACKUP_CANDIDATE=""
ROLLBACK_DATABASE=""
OPENLIST_BACKUP=""
RELEASE_STAGE=""
CANDIDATE_TAG=""
OLD_BOT_IMAGE_ID=""
OLD_BOT_IMAGE_TAG=""
OLD_OPENLIST_IMAGE_ID=""
OLD_OPENLIST_IMAGE_TAG=""
DB_TEMP_NAME=""
ROLLBACK_ARMED=false
BOT_STARTED=false
COMPACT_INITIAL_FREE=""
OPENLIST_WAS_NEW=false

PROGRAM_PATHS=(
  app .dockerignore backup_retention.sh Dockerfile docker-compose.yml manage.sh
  openlist_admin.sh preserve_runtime_config.sh preserve_webdav_config.sh remote_install.sh requirements.txt
)

log() {
  printf '[TG2Cloud-OpenList] %s\n' "$*"
}

remove_program_files() {
  local relative
  for relative in "${PROGRAM_PATHS[@]}"; do
    rm -rf -- "${INSTALL_DIR:?}/$relative" || return 1
  done
}

wait_container_healthy() {
  local health=""
  for _ in $(seq 1 40); do
    health="$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "$BOT_CONTAINER" 2>/dev/null || true)"
    [[ "$health" == healthy ]] && return 0
    [[ "$health" != unhealthy && "$health" != exited ]] || break
    sleep 3
  done
  return 1
}

wait_openlist_http() {
  for _ in $(seq 1 40); do
    curl -fsS --max-time 5 http://127.0.0.1:5244/ >/dev/null 2>&1 && return 0
    [[ "$(docker inspect --format '{{.State.Running}}' "$OPENLIST_CONTAINER" 2>/dev/null || true)" == true ]] \
      || break
    sleep 3
  done
  return 1
}

validate_database_backup() {
  # Snapshots must be self-contained: never create a missing database or rely
  # on a live WAL alongside a truncated backup. Keep failures free of row data.
  python3 - "$1" <<'PY'
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

try:
    path = Path(sys.argv[1])
    if path.is_symlink() or not path.is_file() or path.stat().st_size == 0:
        raise ValueError("invalid snapshot")
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)) as database:
        if database.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
            raise ValueError("invalid snapshot")
except Exception:
    print("TG2CLOUD_DATABASE_CHECK=FAILED", file=sys.stderr)
    sys.exit(1)
PY
}

restore_image_reference() {
  local image_id="$1" reference="$2" resolved_id
  if [[ "$reference" == *@sha256:* || "$reference" == sha256:* ]]; then
    # An immutable digest is already a reference, not a tag Docker can create.
    resolved_id="$(docker image inspect --format '{{.Id}}' "$reference")" || return 1
    [[ "$resolved_id" == "$image_id" ]] || return 1
  else
    docker tag "$image_id" "$reference" || return 1
  fi
}

snapshot_stopped_database() (
  local stage="" output="" committed=false
  cleanup_snapshot_stage() {
    if [[ "$committed" != true && -n "$output" ]]; then
      rm -f -- "$output"
      output=""
    fi
    if [[ -n "$stage" && "$stage" == "$BACKUP_DIR/.post-start-"* && -d "$stage" && ! -L "$stage" ]]; then
      rm -f -- "$stage"/snapshot.db* "$stage"/.snapshot.db* || true
      rmdir -- "$stage" 2>/dev/null || true
      stage=""
    fi
  }
  trap cleanup_snapshot_stage EXIT
  trap 'exit 130' INT
  trap 'exit 143' TERM
  trap 'exit 129' HUP
  stage="$(mktemp -d "$BACKUP_DIR/.post-start-XXXXXXXX")" || return 1
  chown 10001:10001 "$stage" || return 1
  docker run --rm --network none --read-only --tmpfs /tmp --user 10001:10001 \
    --volume "$INSTALL_DIR/data:/data" --volume "$stage:/snapshot" \
    --entrypoint python "$CANDIDATE_TAG" -m app.backup_database "/data/$DATABASE_NAME" /snapshot/snapshot.db || return 1
  [[ -f "$stage/snapshot.db" && ! -L "$stage/snapshot.db" ]] || return 1
  validate_database_backup "$stage/snapshot.db" || return 1
  output="$(mktemp "$BACKUP_DIR/database-post-start-XXXXXXXX.db")" || return 1
  if ! install -m 600 "$stage/snapshot.db" "$output" || ! validate_database_backup "$output"; then
    return 1
  fi
  committed=true
  cleanup_snapshot_stage
)

rollback_install() {
  ROLLBACK_ARMED=false
  [[ -n "$BACKUP" && -f "$BACKUP" ]] || return 1
  if [[ "$BOT_STARTED" == true ]]; then
    if ! (cd "$INSTALL_DIR" && docker compose stop --timeout 30 "$BOT_SERVICE") ||
       [[ "$(docker inspect --format '{{.State.Running}}' "$BOT_CONTAINER")" != false ]]; then
      log "无法确认新 Bot 已停止；保留当前数据和升级前备份，请人工核对。"
      return 1
    fi
    if [[ -n "$DATABASE_NAME" && -f "$INSTALL_DIR/data/$DATABASE_NAME" ]]; then
      if ! snapshot_stopped_database; then
        log "Bot 已停止，升级后数据库快照校验失败；请保留原实例和升级前备份。"
        return 1
      fi
      log "Bot 已停止，升级后数据库一致性快照已校验；请人工核对后再决定回滚。"
    else
      log "Bot 已停止，未找到可快照的业务库；请核对当前数据与升级前备份。"
    fi
    return 1
  fi
  if [[ -n "$DATABASE_BACKUP" ]]; then
    validate_database_backup "$DATABASE_BACKUP" || return 1
    # Stage and validate before touching the live database or its WAL/SHM.
    ROLLBACK_DATABASE="$(mktemp "$INSTALL_DIR/data/.rollback-XXXXXXXX.db")" || return 1
    install -m 600 "$DATABASE_BACKUP" "$ROLLBACK_DATABASE" || return 1
    validate_database_backup "$ROLLBACK_DATABASE" || return 1
    chown 10001:10001 "$ROLLBACK_DATABASE" || return 1
  fi
  if [[ -n "$OLD_BOT_IMAGE_ID" && -n "$OLD_BOT_IMAGE_TAG" ]]; then
    restore_image_reference "$OLD_BOT_IMAGE_ID" "$OLD_BOT_IMAGE_TAG" || return 1
  fi
  if [[ -n "$OLD_OPENLIST_IMAGE_ID" && -n "$OLD_OPENLIST_IMAGE_TAG" ]]; then
    restore_image_reference "$OLD_OPENLIST_IMAGE_ID" "$OLD_OPENLIST_IMAGE_TAG" || return 1
  fi
  log "新版本未通过验收，开始恢复升级前的程序、配置和 Bot 数据库"
  if [[ -f "$INSTALL_DIR/docker-compose.yml" ]]; then
    (cd "$INSTALL_DIR" && docker compose rm -sf "$BOT_SERVICE") || return 1
  fi
  remove_program_files || return 1
  tar -xzf "$BACKUP" -C "$INSTALL_DIR" || return 1
  if [[ -n "$DATABASE_BACKUP" ]]; then
    rm -f -- "$INSTALL_DIR/data/$DATABASE_NAME-wal" "$INSTALL_DIR/data/$DATABASE_NAME-shm" || return 1
    mv -f -- "$ROLLBACK_DATABASE" "$INSTALL_DIR/data/$DATABASE_NAME" || return 1
    ROLLBACK_DATABASE=""
  fi
  cd "$INSTALL_DIR" || return 1
  docker compose up -d "$OPENLIST_SERVICE" || return 1
  wait_openlist_http || return 1
  docker compose up -d --no-deps --force-recreate "$BOT_SERVICE" || return 1
  wait_container_healthy
}

cleanup_release_stage() {
  if [[ -n "$RELEASE_STAGE" && "$RELEASE_STAGE" == /opt/tg2cloud-openlist-release-* && -d "$RELEASE_STAGE" ]]; then
    rm -rf -- "$RELEASE_STAGE"
  fi
  if [[ -n "$CANDIDATE_TAG" ]]; then
    docker image rm "$CANDIDATE_TAG" >/dev/null 2>&1 || true
  fi
  if [[ "$DB_TEMP_NAME" == .upgrade-backup-*.db ]]; then
    rm -f -- "$INSTALL_DIR/data/$DB_TEMP_NAME"
  fi
  if [[ "$DATABASE_BACKUP_CANDIDATE" == "$BACKUP_DIR"/database-*.db \
    && "$DATABASE_BACKUP_CANDIDATE" != "$DATABASE_BACKUP" ]]; then
    rm -f -- "$DATABASE_BACKUP_CANDIDATE"
  fi
  if [[ "$ROLLBACK_DATABASE" == "$INSTALL_DIR"/data/.rollback-*.db ]]; then
    rm -f -- "$ROLLBACK_DATABASE"
  fi
}

fail() {
  trap - ERR INT TERM HUP
  local message="$*"
  if [[ "$ROLLBACK_ARMED" == true ]]; then
    if rollback_install; then
      message+=" 已自动恢复升级前版本。"
    else
      message+=" 自动恢复未完成，请保留备份并人工处理。"
    fi
  fi
  printf '[TG2Cloud-OpenList][ERROR] %s\n' "$message" >&2
  [[ -z "$OPENLIST_BACKUP" ]] \
    || printf '[TG2Cloud-OpenList] OpenList 状态备份：%s\n' "$OPENLIST_BACKUP" >&2
  printf 'TG2CLOUD_RESULT=FAILED\n' >&2
  exit 1
}

trap 'fail "安装在第 ${LINENO} 行失败。请保留完整日志。"' ERR
trap 'fail "安装被中断。请保留完整日志。"' INT TERM HUP
trap cleanup_release_stage EXIT

[[ "$(id -u)" -eq 0 ]] || fail "remote_install.sh 必须以 root 或 sudo 运行"
[[ -d "$SOURCE_DIR" ]] || fail "找不到部署源目录"
[[ -f "$CONFIG_FILE" ]] || fail "找不到配置文件"
[[ "$INSTALL_DIR" =~ ^/opt/[A-Za-z0-9._-]+(/[A-Za-z0-9._-]+)*$ ]] \
  || fail "安装目录必须是 /opt/ 下的安全绝对路径"
[[ "/$INSTALL_DIR/" != *"/../"* && "/$INSTALL_DIR/" != *"/./"* ]] \
  || fail "安装目录不能包含 . 或 .. 路径段"
[[ "$(realpath -m -- "$INSTALL_DIR")" == "$INSTALL_DIR" ]] \
  || fail "安装目录不能经过符号链接"
[[ "$INSTALL_DIR" != /opt/tg115-openlist ]] \
  || fail "检测到旧 TG115 安装目录 /opt/tg115-openlist；TG2Cloud 不会静默覆盖，请先按迁移文档处理"
SOURCE_DIR="$(realpath -e -- "$SOURCE_DIR")"
CONFIG_FILE="$(realpath -e -- "$CONFIG_FILE")"
native_check() (
  # Resolve Python modules from the verified payload, never the caller's cwd.
  cd -- "$SOURCE_DIR"
  PYTHONPATH="$SOURCE_DIR/app" python3 -B -m tg2cloud.deployment.architecture "$@"
)
compact_disk_checkpoint() {
  [[ -n "${TG2CLOUD_COMPACT_NGINX:-}" ]] || return 0
  local available
  available="$(cd -- "$SOURCE_DIR" && PYTHONPATH="$SOURCE_DIR/app" python3 -B \
    -m tg2cloud.deployment.resources --compact-checkpoint "$INSTALL_DIR" \
    "$TG2CLOUD_COMPACT_NGINX" "$CONFIG_FILE" "$COMPACT_INITIAL_FREE")" \
    || fail "小盘首次安装容量复检未通过"
  [[ "$available" =~ ^[0-9]+$ ]] || fail "小盘首次安装容量结果无法识别"
  COMPACT_INITIAL_FREE="${COMPACT_INITIAL_FREE:-$available}"
}
NATIVE_PLATFORM="$(native_check host)" || fail "需要原生 64 位 Debian/Ubuntu AMD64 或 ARM64"
native_check docker --allow-missing || fail "本机 Docker 平台检查失败"
PRESERVE_CONFIG_HELPER="$SOURCE_DIR/preserve_webdav_config.sh"
[[ -f "$PRESERVE_CONFIG_HELPER" ]] || fail "部署包缺少 WebDAV 配置保留脚本"
[[ -f "$SOURCE_DIR/preserve_runtime_config.sh" ]] \
  || fail "部署包缺少现有配置保护脚本"
# shellcheck disable=SC1090
source "$PRESERVE_CONFIG_HELPER"
# shellcheck source=packaging/hooks/clouddrive2/preserve_runtime_config.sh
# shellcheck disable=SC1090
source "$SOURCE_DIR/preserve_runtime_config.sh"
[[ "$SOURCE_DIR/" != "$INSTALL_DIR/"* && "$INSTALL_DIR/" != "$SOURCE_DIR/"* ]] \
  || fail "部署源目录和安装目录不能重叠"
[[ "$CONFIG_FILE" != "$INSTALL_DIR/"* ]] || fail "请将输入配置放在安装目录之外"
export INSTALL_DIR

[[ ! -e /opt/tg115-openlist ]] || log "检测到旧目录 /opt/tg115-openlist；保留不动，新安装继续"
if command -v docker >/dev/null 2>&1; then
  for legacy_container in tg115-openlist-bot tg115-openlist; do
    if docker container inspect "$legacy_container" >/dev/null 2>&1; then
      log "检测到旧容器 $legacy_container；保留不动，不参与新部署"
    fi
  done
  if docker network inspect tg115-openlist-net >/dev/null 2>&1; then
    log "检测到旧 TG115 Network tg115-openlist-net；新部署不会使用或修改它"
  fi
fi
if [[ -d "$INSTALL_DIR" && ! -f "$INSTALL_DIR/docker-compose.yml" ]] \
  && [[ -n "$(find "$INSTALL_DIR" -mindepth 1 -maxdepth 1 -print -quit)" ]]; then
  fail "目标安装目录已有非 TG2Cloud 文件：$INSTALL_DIR；不会覆盖，请检查后重新检测"
fi
if [[ -f "$INSTALL_DIR/docker-compose.yml" ]]; then
  if ! grep -Fq "container_name: $BOT_CONTAINER" "$INSTALL_DIR/docker-compose.yml" \
    || ! grep -Fq "container_name: $OPENLIST_CONTAINER" "$INSTALL_DIR/docker-compose.yml"; then
    fail "目标安装目录不是可识别的 TG2Cloud OpenList 部署；不会覆盖，请检查后重新检测"
  fi
fi
sed -i 's/\r$//' "$CONFIG_FILE"
if [[ -f "$INSTALL_DIR/docker-compose.yml" ]]; then
  if grep -Fxq 'TG2CLOUD_REDEPLOY_APPLY_CONFIG=true' "$CONFIG_FILE"; then
    tg2cloud_preserve_existing_webdav_config "$CONFIG_FILE" "$INSTALL_DIR/.env" \
      || fail "无法安全保留 VPS 上的现有 WebDAV 配置"
  fi
  tg2cloud_prepare_redeploy_config "$CONFIG_FILE" "$INSTALL_DIR/.env" \
    || fail "无法安全保留现有 TG2Cloud 配置"
fi

if [[ -r /etc/os-release ]]; then
  # shellcheck disable=SC1091
  source /etc/os-release
else
  fail "无法识别 Linux 系统"
fi
case "${ID:-}" in
  ubuntu|debian) ;;
  *) fail "目前只自动支持 Ubuntu 或 Debian，当前系统：${ID:-unknown}" ;;
esac
[[ -n "${VERSION_CODENAME:-}" ]] || fail "系统缺少 VERSION_CODENAME，无法配置软件源"

TOTAL_MEM_MB="$(awk '/MemTotal/ {print int($2/1024)}' /proc/meminfo)"
CPU_CORES="$(getconf _NPROCESSORS_ONLN 2>/dev/null || nproc)"
INSTALL_PROBE_PATH="$INSTALL_DIR"
while [[ ! -e "$INSTALL_PROBE_PATH" ]]; do
  PARENT_PATH="$(dirname -- "$INSTALL_PROBE_PATH")"
  [[ "$PARENT_PATH" != "$INSTALL_PROBE_PATH" ]] || break
  INSTALL_PROBE_PATH="$PARENT_PATH"
done
[[ -e "$INSTALL_PROBE_PATH" ]] || INSTALL_PROBE_PATH=/
INSTALL_TOTAL_KB="$(df -Pk -- "$INSTALL_PROBE_PATH" | awk 'NR==2 {print $2}')"
INSTALL_FREE_KB="$(df -Pk -- "$INSTALL_PROBE_PATH" | awk 'NR==2 {print $4}')"
log "检测到 ${CPU_CORES} 核 CPU、约 ${TOTAL_MEM_MB}MB 内存、安装文件系统可用约 $((INSTALL_FREE_KB / 1024))MB"
[[ "$TOTAL_MEM_MB" -ge 900 ]] || fail "总内存不足 900 MiB，当前约 ${TOTAL_MEM_MB} MiB"
[[ "$INSTALL_TOTAL_KB" -ge 20000000 ]] || log "警告：安装文件系统总容量低于推荐的 20GB"
if [[ -n "${TG2CLOUD_COMPACT_NGINX:-}" ]]; then
  [[ ! -e "$INSTALL_DIR" ]] || fail "小盘余量仅适用于未创建目录的首次安装"
  compact_disk_checkpoint
else
  [[ "$INSTALL_FREE_KB" -ge 8000000 ]] || fail "安装文件系统可用空间不足 8GB，无法安全安装"
fi

export DEBIAN_FRONTEND=noninteractive
log "安装基础软件"
apt-get -o DPkg::Lock::Timeout=120 update -y
apt-get -o DPkg::Lock::Timeout=120 install -y --no-install-recommends \
  ca-certificates curl gnupg tar gzip openssh-client iproute2 python3

configure_docker_repository() {
  install -m 0755 -d /etc/apt/keyrings
  curl -fsSL "https://download.docker.com/linux/${ID}/gpg" \
    -o /etc/apt/keyrings/docker.asc
  chmod a+r /etc/apt/keyrings/docker.asc
  printf '%s\n' \
    "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/${ID} ${VERSION_CODENAME} stable" \
    > /etc/apt/sources.list.d/docker.list
  apt-get update -y
}

if ! command -v docker >/dev/null 2>&1; then
  log "通过 Docker 官方 APT 仓库安装 Docker"
  configure_docker_repository
  apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
fi
systemctl enable --now docker
if ! docker compose version >/dev/null 2>&1; then
  configure_docker_repository
  apt-get install -y docker-compose-plugin
fi
docker compose version >/dev/null 2>&1 || fail "Docker Compose v2 不可用"
native_check docker || fail "Docker daemon 必须与宿主原生平台一致"

for target_container in "$BOT_CONTAINER" "$OPENLIST_CONTAINER"; do
  if docker container inspect "$target_container" >/dev/null 2>&1; then
    owner="$(docker inspect --format '{{ index .Config.Labels "com.docker.compose.project.working_dir" }}' "$target_container" 2>/dev/null || true)"
    [[ "$owner" == "$INSTALL_DIR" && -f "$INSTALL_DIR/docker-compose.yml" ]] \
      || fail "目标容器名 $target_container 已被其他部署使用；不会覆盖，请检查后重新检测"
  fi
done
PORT_5244_OWNER="$(docker ps --format '{{.Names}}|{{.Ports}}' \
  | awk -F'|' '$2 ~ /:5244->/ {print $1; exit}')"
if [[ -n "$PORT_5244_OWNER" && "$PORT_5244_OWNER" != "$OPENLIST_CONTAINER" ]]; then
  fail "固定端口 5244 被容器 $PORT_5244_OWNER 占用；请自行处理后重新检测，不会自动停用或改端口"
fi
if [[ -z "$PORT_5244_OWNER" ]]; then
  if command -v ss >/dev/null 2>&1; then
    [[ -z "$(ss -H -ltn '( sport = :5244 )')" ]] \
      || fail "固定端口 5244 已被其他进程占用；请自行处理后重新检测"
  elif timeout 2 bash -c 'echo >/dev/tcp/127.0.0.1/5244' >/dev/null 2>&1; then
    fail "固定端口 5244 已被其他进程占用；请自行处理后重新检测"
  fi
fi

DOCKER_ROOT_DIR="$(docker info --format '{{.DockerRootDir}}')" \
  || fail "无法读取 Docker 数据目录"
[[ "$DOCKER_ROOT_DIR" == /* && "$DOCKER_ROOT_DIR" != *$'\n'* && "$DOCKER_ROOT_DIR" != *$'\r'* ]] \
  || fail "Docker 数据目录不是安全的绝对路径"
DOCKER_PROBE_PATH="$DOCKER_ROOT_DIR"
while [[ ! -e "$DOCKER_PROBE_PATH" ]]; do
  PARENT_PATH="$(dirname -- "$DOCKER_PROBE_PATH")"
  [[ "$PARENT_PATH" != "$DOCKER_PROBE_PATH" ]] || break
  DOCKER_PROBE_PATH="$PARENT_PATH"
done
[[ -e "$DOCKER_PROBE_PATH" ]] || DOCKER_PROBE_PATH=/
if [[ "$(stat -c %d -- "$INSTALL_PROBE_PATH")" != "$(stat -c %d -- "$DOCKER_PROBE_PATH")" ]]; then
  DOCKER_FREE_KB="$(df -Pk -- "$DOCKER_PROBE_PATH" | awk 'NR==2 {print $4}')"
  DOCKER_MIN_FREE_KB=4000000
  [[ -f "$INSTALL_DIR/docker-compose.yml" ]] && DOCKER_MIN_FREE_KB=2000000
  log "Docker 数据目录位于另一文件系统，可用约 $((DOCKER_FREE_KB / 1024))MB"
  [[ "$DOCKER_FREE_KB" -ge "$DOCKER_MIN_FREE_KB" ]] \
    || fail "Docker 数据文件系统空间不足，无法安全构建和启动容器"
fi

log "准备隔离的持久化目录"
compact_disk_checkpoint
mkdir -p \
  "$INSTALL_DIR" "$INSTALL_DIR/data" "$INSTALL_DIR/downloads" \
  "$INSTALL_DIR/logs" "$INSTALL_DIR/config/rclone" "$INSTALL_DIR/openlist/data"
install -d -m 700 "$BACKUP_DIR"
[[ -f "$INSTALL_DIR/openlist/data/data.db" ]] || OPENLIST_WAS_NEW=true

RELEASE_STAGE="$(mktemp -d /opt/tg2cloud-openlist-release-XXXXXXXX)"
CANDIDATE_TAG="tg2cloud-openlist-candidate:$(date +%s)-$$"
log "在隔离目录预检新程序和配置"
cp -a "$SOURCE_DIR/." "$RELEASE_STAGE/"
install -m 600 "$CONFIG_FILE" "$RELEASE_STAGE/.env"
sed -i 's/\r$//' "$RELEASE_STAGE/.env"
(cd "$RELEASE_STAGE" && docker compose config --quiet)
compact_disk_checkpoint
native_check prepare "$RELEASE_STAGE/docker-compose.yml" --service "$OPENLIST_SERVICE"
compact_disk_checkpoint
docker build --platform "$NATIVE_PLATFORM" --tag "$CANDIDATE_TAG" "$RELEASE_STAGE"
compact_disk_checkpoint
native_check image "$CANDIDATE_TAG"
docker run --rm --read-only --tmpfs /tmp --entrypoint python \
  --env-file "$RELEASE_STAGE/.env" "$CANDIDATE_TAG" \
  -m app.deployment_check --validate-only
(cd "$RELEASE_STAGE" && docker compose pull "$OPENLIST_SERVICE")
compact_disk_checkpoint

if [[ -f "$INSTALL_DIR/docker-compose.yml" ]]; then
  BACKUP="$(mktemp "$BACKUP_DIR/config-XXXXXXXX.tar.gz")"
  log "备份现有程序配置"
  tar -czf "$BACKUP" -C "$INSTALL_DIR" \
    --exclude='./data' --exclude='./downloads' --exclude='./logs' \
    --exclude='./config' --exclude='./openlist' . \
    || fail "配置备份失败，尚未替换程序文件"
  tar -tzf "$BACKUP" >/dev/null || fail "配置备份无法读取，停止升级"
  OLD_BOT_IMAGE_ID="$(docker inspect --format '{{.Image}}' "$BOT_CONTAINER" 2>/dev/null || true)"
  OLD_BOT_IMAGE_TAG="$(docker inspect --format '{{.Config.Image}}' "$BOT_CONTAINER" 2>/dev/null || true)"
  OLD_OPENLIST_IMAGE_ID="$(docker inspect --format '{{.Image}}' "$OPENLIST_CONTAINER" 2>/dev/null || true)"
  OLD_OPENLIST_IMAGE_TAG="$(docker inspect --format '{{.Config.Image}}' "$OPENLIST_CONTAINER" 2>/dev/null || true)"
  [[ "$OLD_BOT_IMAGE_TAG" != "<no value>" ]] || OLD_BOT_IMAGE_TAG=""
  [[ "$OLD_OPENLIST_IMAGE_TAG" != "<no value>" ]] || OLD_OPENLIST_IMAGE_TAG=""
  if [[ -n "$OLD_BOT_IMAGE_ID" ]]; then
    ROLLBACK_ARMED=true
    docker stop --time 30 "$BOT_CONTAINER" >/dev/null
  fi
  DATABASE_NAME="$(python3 -I -S -B "$RELEASE_STAGE/app/tg2cloud/persistence/paths.py" "$INSTALL_DIR/data")"
  if [[ -f "$INSTALL_DIR/data/$DATABASE_NAME" ]]; then
    DATABASE_BACKUP_CANDIDATE="$(mktemp "$BACKUP_DIR/database-XXXXXXXX.db")"
    DB_TEMP_NAME=".upgrade-backup-$$.db"
    docker run --rm --read-only --tmpfs /tmp --user 10001:10001 \
      --volume "$INSTALL_DIR/data:/data" --entrypoint python "$CANDIDATE_TAG" \
      -m app.backup_database "/data/$DATABASE_NAME" "/data/$DB_TEMP_NAME"
    install -m 600 "$INSTALL_DIR/data/$DB_TEMP_NAME" "$DATABASE_BACKUP_CANDIDATE"
    validate_database_backup "$DATABASE_BACKUP_CANDIDATE"
    DATABASE_BACKUP="$DATABASE_BACKUP_CANDIDATE"
    rm -f -- "$INSTALL_DIR/data/$DB_TEMP_NAME"
  fi
  if [[ -f "$INSTALL_DIR/openlist/data/data.db" ]]; then
    if [[ -n "$OLD_OPENLIST_IMAGE_ID" ]]; then
      log "短暂停止 OpenList，创建一致的状态备份"
      docker stop --time 30 "$OPENLIST_CONTAINER" >/dev/null
    fi
    OPENLIST_BACKUP="$(mktemp "$BACKUP_DIR/openlist-state-XXXXXXXX.tar.gz")"
    tar -czf "$OPENLIST_BACKUP" -C "$INSTALL_DIR" \
      --exclude='openlist/data/temp' --exclude='openlist/data/log' openlist/data \
      || fail "OpenList 状态备份失败，停止升级"
    tar -tzf "$OPENLIST_BACKUP" >/dev/null || fail "OpenList 状态备份无法读取"
    if [[ -n "$OLD_OPENLIST_IMAGE_ID" ]]; then
      docker start "$OPENLIST_CONTAINER" >/dev/null
    fi
  fi
  ROLLBACK_ARMED=true
fi

log "提交已预检的程序和配置"
remove_program_files
cp -a "$RELEASE_STAGE/." "$INSTALL_DIR/"
chmod 700 "$INSTALL_DIR" "$INSTALL_DIR/data" "$INSTALL_DIR/downloads" \
  "$INSTALL_DIR/logs" "$INSTALL_DIR/config" "$INSTALL_DIR/openlist" \
  "$INSTALL_DIR/openlist/data" "$BACKUP_DIR"
chown -R 10001:10001 "$INSTALL_DIR/data" "$INSTALL_DIR/downloads" \
  "$INSTALL_DIR/logs" "$INSTALL_DIR/config"
chown -R 1001:1001 "$INSTALL_DIR/openlist/data"
chmod 600 "$INSTALL_DIR/.env"
chmod +x "$INSTALL_DIR/remote_install.sh" "$INSTALL_DIR/manage.sh" \
  "$INSTALL_DIR/openlist_admin.sh" "$INSTALL_DIR/preserve_webdav_config.sh"

cd "$INSTALL_DIR"
docker compose config --quiet
printf 'TG2CLOUD_STAGE=GATEWAY\n'
log "启动仅监听 VPS 回环地址的 OpenList"
docker compose up -d "$OPENLIST_SERVICE"
if ! wait_openlist_http; then
  docker compose logs --tail=120 "$OPENLIST_SERVICE" \
    | sed -E \
        -e 's/(([Pp]assword|passwd|密码)[[:space:]]*[:=：][[:space:]]*).*/\1[REDACTED]/' \
        -e 's/(OPENLIST_ADMIN_PASSWORD=)[^[:space:]]+/\1[REDACTED]/g' \
    || true
  fail "OpenList 没有在 VPS 本机 127.0.0.1:5244 正常响应"
fi

printf 'TG2CLOUD_STAGE=BOT\n'
log "构建并启动 TG2Cloud Bot"
compact_disk_checkpoint
BUILDX_BUILDER=default docker compose build "$BOT_SERVICE"
compact_disk_checkpoint
bash "$INSTALL_DIR/manage.sh" validate
BOT_STARTED=true
docker compose up -d --no-deps "$BOT_SERVICE"
printf 'TG2CLOUD_STAGE=HEALTH\n'
compact_disk_checkpoint
if ! wait_container_healthy; then
  docker compose ps || true
  docker compose logs --tail=120 "$BOT_SERVICE" || true
  fail "Bot 未通过基础健康检查；OpenList 基础服务不会因此被误报为 WebDAV 已配置"
fi
bash "$INSTALL_DIR/manage.sh" ready
native_check container "$BOT_CONTAINER"
native_check container "$OPENLIST_CONTAINER"

ROLLBACK_ARMED=false
# shellcheck disable=SC1091
source "$INSTALL_DIR/backup_retention.sh"
if BACKUP_INVENTORY="$(tg2cloud_backup_inventory "$BACKUP_DIR")"; then
  BACKUP_COUNT="$(awk -F= '$1=="TOTAL_COUNT" {print $2}' <<< "$BACKUP_INVENTORY")"
  BACKUP_BYTES="$(awk -F= '$1=="TOTAL_BYTES" {print $2}' <<< "$BACKUP_INVENTORY")"
  log "当前保留 ${BACKUP_COUNT:-0} 份程序／数据库／配置备份，占用约 $(( ${BACKUP_BYTES:-0} / 1024 / 1024 ))MB"
fi
log "OpenList 与 Bot 基础部署完成；WebDAV 最终验收需在用户完成存储配置后单独执行"
docker compose ps
printf 'TG2CLOUD_INSTALL_DIR=%s\n' "$INSTALL_DIR"
printf 'TG2CLOUD_BOT_HEALTH=healthy\n'
if [[ "$OPENLIST_WAS_NEW" == true ]]; then
  printf 'TG2CLOUD_OPENLIST_INITIALIZED=NEW\n'
else
  printf 'TG2CLOUD_OPENLIST_INITIALIZED=EXISTING\n'
fi
printf 'TG2CLOUD_OPENLIST_MANAGEMENT=127.0.0.1:5244\n'
printf 'TG2CLOUD_DESTINATION=PENDING_USER_CONFIGURATION\n'
printf 'TG2CLOUD_RESULT=SUCCESS\n'
