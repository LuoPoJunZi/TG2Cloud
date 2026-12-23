#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

SOURCE_DIR="${1:-}"
CONFIG_FILE="${2:-}"
INSTALL_DIR="${INSTALL_DIR:-/opt/tg2cloud-clouddrive2}"
BACKUP_DIR="/opt/tg2cloud-clouddrive2-backups"
BOT_SERVICE="tg2cloud-clouddrive2-bot"
BOT_CONTAINER="tg2cloud-clouddrive2-bot"
BACKUP=""
DATABASE_BACKUP=""
DATABASE_NAME=""
DATABASE_BACKUP_CANDIDATE=""
ROLLBACK_DATABASE=""
RELEASE_STAGE=""
CANDIDATE_TAG=""
OLD_IMAGE_ID=""
OLD_IMAGE_TAG=""
DB_TEMP_NAME=""
ROLLBACK_ARMED=false
BOT_STARTED=false
COMPACT_INITIAL_FREE=""

PROGRAM_PATHS=(
  app .dockerignore backup_retention.sh Dockerfile docker-compose.yml manage.sh remote_install.sh
  preserve_runtime_config.sh repair_clouddrive_network.sh requirements.txt
)

log() {
  printf '[TG2Cloud] %s\n' "$*"
}

remove_program_files() {
  local relative
  for relative in "${PROGRAM_PATHS[@]}"; do
    rm -rf -- "${INSTALL_DIR:?}/$relative" || return 1
  done
}

validate_database_backup() {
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
    ROLLBACK_DATABASE="$(mktemp "$INSTALL_DIR/data/.rollback-XXXXXXXX.db")" || return 1
    install -m 600 "$DATABASE_BACKUP" "$ROLLBACK_DATABASE" || return 1
    validate_database_backup "$ROLLBACK_DATABASE" || return 1
    chown 10001:10001 "$ROLLBACK_DATABASE" || return 1
  fi
  if [[ -n "$OLD_IMAGE_ID" && -n "$OLD_IMAGE_TAG" ]]; then
    if [[ "$OLD_IMAGE_TAG" == *@sha256:* || "$OLD_IMAGE_TAG" == sha256:* ]]; then
      [[ "$(docker image inspect --format '{{.Id}}' "$OLD_IMAGE_TAG")" == "$OLD_IMAGE_ID" ]] || return 1
    else
      docker tag "$OLD_IMAGE_ID" "$OLD_IMAGE_TAG" || return 1
    fi
  fi
  log "新版本未通过验收，开始恢复升级前的程序、配置和数据库"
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
  docker compose up -d --no-deps --force-recreate "$BOT_SERVICE" || return 1
  local health=""
  for _ in $(seq 1 40); do
    health="$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "$BOT_CONTAINER" 2>/dev/null || true)"
    [[ "$health" == healthy ]] && return 0
    [[ "$health" != unhealthy && "$health" != exited ]] || break
    sleep 3
  done
  return 1
}

cleanup_release_stage() {
  if [[ "$ROLLBACK_DATABASE" == "$INSTALL_DIR"/data/.rollback-*.db ]]; then
    rm -f -- "$ROLLBACK_DATABASE"
  fi
  if [[ "$DATABASE_BACKUP_CANDIDATE" == "$BACKUP_DIR"/database-*.db && "$DATABASE_BACKUP_CANDIDATE" != "$DATABASE_BACKUP" ]]; then
    rm -f -- "$DATABASE_BACKUP_CANDIDATE"
  fi
  if [[ -n "$RELEASE_STAGE" && "$RELEASE_STAGE" == /opt/tg2cloud-clouddrive2-release-* && -d "$RELEASE_STAGE" ]]; then
    rm -rf -- "$RELEASE_STAGE"
  fi
  if [[ -n "$CANDIDATE_TAG" ]]; then
    docker image rm "$CANDIDATE_TAG" >/dev/null 2>&1 || true
  fi
  if [[ "$DB_TEMP_NAME" == .upgrade-backup-*.db ]]; then
    rm -f -- "$INSTALL_DIR/data/$DB_TEMP_NAME"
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
  printf '[TG2Cloud][ERROR] %s\n' "$message" >&2
  printf 'TG2CLOUD_RESULT=FAILED\n' >&2
  exit 1
}

trap 'fail "安装在第 ${LINENO} 行失败。请保留完整日志。"' ERR
trap 'fail "安装被中断。请保留完整日志。"' INT TERM HUP
trap cleanup_release_stage EXIT

[[ "$(id -u)" -eq 0 ]] || fail "remote_install.sh 必须以 root 或 sudo 运行"
[[ -d "$SOURCE_DIR" ]] || fail "找不到部署源目录：$SOURCE_DIR"
[[ -f "$CONFIG_FILE" ]] || fail "找不到配置文件：$CONFIG_FILE"
[[ "$INSTALL_DIR" =~ ^/opt/[A-Za-z0-9._-]+(/[A-Za-z0-9._-]+)*$ ]] \
  || fail "安装目录必须是 /opt/ 下的安全绝对路径"
[[ "/$INSTALL_DIR/" != *"/../"* && "/$INSTALL_DIR/" != *"/./"* ]] \
  || fail "安装目录不能包含 . 或 .. 路径段"
[[ "$(realpath -m -- "$INSTALL_DIR")" == "$INSTALL_DIR" ]] \
  || fail "安装目录不能经过符号链接"
[[ "$INSTALL_DIR" != /opt/tg115 ]] \
  || fail "检测到旧 TG115 安装目录 /opt/tg115；TG2Cloud 不会静默覆盖，请先按迁移文档处理"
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
[[ -f "$SOURCE_DIR/preserve_runtime_config.sh" ]] \
  || fail "部署包缺少现有配置保护脚本"
# shellcheck source=packaging/hooks/clouddrive2/preserve_runtime_config.sh
# shellcheck disable=SC1090
source "$SOURCE_DIR/preserve_runtime_config.sh"
[[ "$SOURCE_DIR/" != "$INSTALL_DIR/"* && "$INSTALL_DIR/" != "$SOURCE_DIR/"* ]] \
  || fail "部署源目录和安装目录不能重叠"
[[ "$CONFIG_FILE" != "$INSTALL_DIR/"* ]] || fail "请将输入配置放在安装目录之外"
export INSTALL_DIR

[[ ! -e /opt/tg115 ]] || log "检测到旧目录 /opt/tg115；保留不动，新安装继续"
if command -v docker >/dev/null 2>&1; then
  for legacy_container in tg115-bot tg115-clouddrive2; do
    if docker container inspect "$legacy_container" >/dev/null 2>&1; then
      log "检测到旧容器 $legacy_container；保留不动，不参与新部署"
    fi
  done
  if docker network inspect tg115 >/dev/null 2>&1; then
    log "检测到旧 TG115 Network tg115；新部署不会使用或修改它"
  fi
fi

if [[ -d "$INSTALL_DIR" && ! -f "$INSTALL_DIR/docker-compose.yml" ]] \
  && [[ -n "$(find "$INSTALL_DIR" -mindepth 1 -maxdepth 1 -print -quit)" ]]; then
  fail "目标安装目录已有非 TG2Cloud 文件：$INSTALL_DIR；不会覆盖，请检查后重新检测"
fi
if [[ -f "$INSTALL_DIR/docker-compose.yml" ]]; then
  if ! grep -Fq "container_name: $BOT_CONTAINER" "$INSTALL_DIR/docker-compose.yml" \
    || ! grep -Fq 'container_name: tg2cloud-clouddrive2' "$INSTALL_DIR/docker-compose.yml"; then
    fail "目标安装目录不是可识别的 TG2Cloud CloudDrive2 部署；不会覆盖，请检查后重新检测"
  fi
fi
sed -i 's/\r$//' "$CONFIG_FILE"
if [[ -f "$INSTALL_DIR/docker-compose.yml" ]]; then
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
  ca-certificates curl gnupg tar gzip fuse3 kmod openssh-client iproute2 python3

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
  apt-get install -y \
    docker-ce docker-ce-cli containerd.io docker-buildx-plugin \
    docker-compose-plugin
fi
systemctl enable --now docker

if ! docker compose version >/dev/null 2>&1; then
  log "Docker Compose 插件不存在，尝试从 Docker 官方 APT 仓库安装"
  configure_docker_repository
  apt-get install -y docker-compose-plugin
fi
docker compose version >/dev/null 2>&1 || fail "Docker Compose v2 不可用"
native_check docker || fail "Docker daemon 必须与宿主原生平台一致"

for target_container in "$BOT_CONTAINER" tg2cloud-clouddrive2; do
  if docker container inspect "$target_container" >/dev/null 2>&1; then
    owner="$(docker inspect --format '{{ index .Config.Labels "com.docker.compose.project.working_dir" }}' "$target_container" 2>/dev/null || true)"
    [[ "$owner" == "$INSTALL_DIR" && -f "$INSTALL_DIR/docker-compose.yml" ]] \
      || fail "目标容器名 $target_container 已被其他部署使用；不会覆盖，请检查后重新检测"
  fi
done

PORT_19798_OWNER="$(docker ps --format '{{.Names}}|{{.Ports}}' \
  | awk -F'|' '$2 ~ /:19798->/ {print $1; exit}')"
if [[ "$PORT_19798_OWNER" == tg115-clouddrive2 ]]; then
  fail "旧 TG115 容器正在占用固定端口 19798；请自行处理占用后重新检测，不会自动停用或改端口"
fi
if [[ -n "$PORT_19798_OWNER" && "$PORT_19798_OWNER" != tg2cloud-clouddrive2 ]]; then
  if ! docker inspect --format '{{.Config.Image}}' "$PORT_19798_OWNER" 2>/dev/null \
    | grep -Eiq '(^|/)clouddrive2([:@]|$)'; then
    fail "固定端口 19798 被容器 $PORT_19798_OWNER 占用；请自行处理后重新检测"
  fi
fi
if [[ -z "$PORT_19798_OWNER" ]]; then
  if command -v ss >/dev/null 2>&1; then
    [[ -z "$(ss -H -ltn '( sport = :19798 )')" ]] \
      || fail "固定端口 19798 已被其他进程占用；请自行处理后重新检测"
  elif timeout 2 bash -c 'echo >/dev/tcp/127.0.0.1/19798' >/dev/null 2>&1; then
    fail "固定端口 19798 已被其他进程占用；请自行处理后重新检测"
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
INSTALL_FREE_KB="$(df -Pk -- "$INSTALL_PROBE_PATH" | awk 'NR==2 {print $4}')"
if [[ -z "$COMPACT_INITIAL_FREE" ]]; then
  [[ "$INSTALL_FREE_KB" -ge 8000000 ]] \
    || fail "安装 Docker 后安装文件系统可用空间不足 8GB，停止部署"
fi
if [[ "$(stat -c %d -- "$INSTALL_PROBE_PATH")" != "$(stat -c %d -- "$DOCKER_PROBE_PATH")" ]]; then
  DOCKER_FREE_KB="$(df -Pk -- "$DOCKER_PROBE_PATH" | awk 'NR==2 {print $4}')"
  DOCKER_MIN_FREE_KB=4000000
  [[ -f "$INSTALL_DIR/docker-compose.yml" ]] && DOCKER_MIN_FREE_KB=2000000
  log "Docker 数据目录位于另一文件系统，可用约 $((DOCKER_FREE_KB / 1024))MB"
  [[ "$DOCKER_FREE_KB" -ge "$DOCKER_MIN_FREE_KB" ]] \
    || fail "Docker 数据文件系统空间不足，无法安全构建和启动容器"
fi

log "准备持久化目录"
compact_disk_checkpoint
mkdir -p \
  "$INSTALL_DIR" \
  "$INSTALL_DIR/data" \
  "$INSTALL_DIR/downloads" \
  "$INSTALL_DIR/logs" \
  "$INSTALL_DIR/config/rclone" \
  "$INSTALL_DIR/clouddrive/config" \
  "$INSTALL_DIR/clouddrive/mounts"
install -d -m 700 "$BACKUP_DIR"

RELEASE_STAGE="$(mktemp -d /opt/tg2cloud-clouddrive2-release-XXXXXXXX)"
CANDIDATE_TAG="tg2cloud-clouddrive2-candidate:$(date +%s)-$$"
log "在隔离目录预检新程序和配置"
cp -a "$SOURCE_DIR/." "$RELEASE_STAGE/"
# Run the target release's renderer even when upgrading through an older CLI.
python3 -I -B - "$RELEASE_STAGE" "$INSTALL_DIR" <<'PY'
import sys
from pathlib import Path

stage, root = map(Path, sys.argv[1:])
sys.path.insert(0, str(stage / "app"))
from tg2cloud.deployment.payload import check_monitor_paths, monitor_compose

check_monitor_paths(root)
compose = stage / "docker-compose.yml"
compose.write_text(monitor_compose(compose.read_text(encoding="utf-8")), encoding="utf-8", newline="\n")
PY
install -m 600 "$CONFIG_FILE" "$RELEASE_STAGE/.env"
# Accept configuration produced by older Windows deployers as well.
sed -i 's/\r$//' "$RELEASE_STAGE/.env"
(cd "$RELEASE_STAGE" && docker compose config --quiet)
compact_disk_checkpoint
native_check prepare "$RELEASE_STAGE/docker-compose.yml" --service clouddrive2
compact_disk_checkpoint
docker build --platform "$NATIVE_PLATFORM" --tag "$CANDIDATE_TAG" "$RELEASE_STAGE"
compact_disk_checkpoint
native_check image "$CANDIDATE_TAG"
docker run --rm --read-only --tmpfs /tmp --entrypoint python \
  --env-file "$RELEASE_STAGE/.env" "$CANDIDATE_TAG" \
  -m app.deployment_check --validate-only

if [[ -f "$INSTALL_DIR/docker-compose.yml" ]]; then
  BACKUP="$(mktemp "$BACKUP_DIR/config-XXXXXXXX.tar.gz")"
  log "备份现有程序配置到 $BACKUP"
  tar -czf "$BACKUP" -C "$INSTALL_DIR" \
    --exclude='./data' \
    --exclude='./downloads' \
    --exclude='./logs' \
    --exclude='./clouddrive' \
    . || fail "配置备份失败，尚未替换程序文件；请先检查磁盘和权限"
  tar -tzf "$BACKUP" >/dev/null || fail "配置备份无法读取，停止升级"
  OLD_IMAGE_ID="$(docker inspect --format '{{.Image}}' "$BOT_CONTAINER" 2>/dev/null || true)"
  if [[ -n "$OLD_IMAGE_ID" ]]; then
    OLD_IMAGE_TAG="$(docker inspect --format '{{.Config.Image}}' "$BOT_CONTAINER" 2>/dev/null || true)"
    [[ "$OLD_IMAGE_TAG" != "<no value>" ]] || OLD_IMAGE_TAG=""
    ROLLBACK_ARMED=true
    docker stop --time 30 "$BOT_CONTAINER" >/dev/null
  fi
  DATABASE_NAME="$(python3 -I -S -B "$RELEASE_STAGE/app/tg2cloud/persistence/paths.py" "$INSTALL_DIR/data")"
  if [[ -f "$INSTALL_DIR/data/$DATABASE_NAME" ]]; then
    DATABASE_BACKUP_CANDIDATE="$(mktemp "$BACKUP_DIR/database-XXXXXXXX.db")"
    rm -f -- "$DATABASE_BACKUP_CANDIDATE"
    DB_TEMP_NAME=".upgrade-backup-$$.db"
    log "创建并校验升级前数据库一致性快照"
    docker run --rm --read-only --tmpfs /tmp --user 10001:10001 \
      --volume "$INSTALL_DIR/data:/data" --entrypoint python "$CANDIDATE_TAG" \
      -m app.backup_database "/data/$DATABASE_NAME" "/data/$DB_TEMP_NAME"
    install -m 600 "$INSTALL_DIR/data/$DB_TEMP_NAME" "$DATABASE_BACKUP_CANDIDATE"
    validate_database_backup "$DATABASE_BACKUP_CANDIDATE"
    DATABASE_BACKUP="$DATABASE_BACKUP_CANDIDATE"
    rm -f -- "$INSTALL_DIR/data/$DB_TEMP_NAME"
  fi
  ROLLBACK_ARMED=true
fi

log "提交已预检的程序和配置"
remove_program_files
cp -a "$RELEASE_STAGE/." "$INSTALL_DIR/"
chmod 700 \
  "$INSTALL_DIR" \
  "$INSTALL_DIR/data" \
  "$INSTALL_DIR/downloads" \
  "$INSTALL_DIR/logs" \
  "$INSTALL_DIR/config" \
  "$INSTALL_DIR/clouddrive" \
  "$INSTALL_DIR/clouddrive/config" \
  "$BACKUP_DIR"
if ! mountpoint -q "$INSTALL_DIR/clouddrive/mounts" 2>/dev/null; then
  chmod 700 "$INSTALL_DIR/clouddrive/mounts"
fi
chown -R 10001:10001 \
  "$INSTALL_DIR/data" \
  "$INSTALL_DIR/downloads" \
  "$INSTALL_DIR/logs" \
  "$INSTALL_DIR/config"
chmod +x \
  "$INSTALL_DIR/remote_install.sh" \
  "$INSTALL_DIR/manage.sh" \
  "$INSTALL_DIR/repair_clouddrive_network.sh"

cd "$INSTALL_DIR"
docker compose config --quiet

DEPLOY_CLOUDDRIVE2="$(awk -F= '$1=="DEPLOY_CLOUDDRIVE2" {print $2; exit}' .env)"
[[ -z "$DEPLOY_CLOUDDRIVE2" || "$DEPLOY_CLOUDDRIVE2" == true || "$DEPLOY_CLOUDDRIVE2" == false ]] \
  || fail "DEPLOY_CLOUDDRIVE2 必须为 true 或 false"
if [[ "${DEPLOY_CLOUDDRIVE2:-true}" == "true" ]]; then
  modprobe fuse 2>/dev/null || true
  [[ -c /dev/fuse ]] || fail "VPS 没有提供 /dev/fuse；请让服务商开启 FUSE 后重试"
  mapfile -t CD2_MATCHES < <(
    docker ps --format '{{.Names}}|{{.Image}}|{{.Ports}}' \
      | awk -F'|' -v bot_container="$BOT_CONTAINER" '
          (tolower($1) ~ /clouddrive2/ && tolower($1) !~ /^tg115-/) ||
          tolower($2) ~ /(^|\/)clouddrive2([:@]|$)/ ||
          tolower($2) ~ /cloudnas\/clouddrive2([:@]|$)/ {
            if (tolower($1) ~ /^tg115-/ || tolower($1) == tolower(bot_container)) next
            print $1
          }
        '
  )
  [[ "${#CD2_MATCHES[@]}" -le 1 ]] \
    || fail "发现多个正在运行的 CloudDrive2 容器，请只保留目标容器后重试"
  EXISTING_CD2="${CD2_MATCHES[0]:-}"
  PORT_19798_CONTAINER="$(
    docker ps --format '{{.Names}}|{{.Ports}}' \
      | awk -F'|' '$2 ~ /:19798->/ {print $1; exit}'
  )"
  if [[ -z "$EXISTING_CD2" && -n "$PORT_19798_CONTAINER" ]]; then
    fail "容器 $PORT_19798_CONTAINER 占用 19798 端口，但无法确认它是 CloudDrive2；拒绝自动修改"
  fi
  if [[ -n "$EXISTING_CD2" ]]; then
    log "发现现有 CloudDrive2 容器 $EXISTING_CD2；保留登录和挂载数据"
  else
    printf 'TG2CLOUD_STAGE=GATEWAY\n'
    log "拉取并启动 CloudDrive2"
    docker compose pull clouddrive2
    compact_disk_checkpoint
    docker compose up -d clouddrive2
  fi
fi

printf 'TG2CLOUD_STAGE=BOT\n'
log "构建 TG2Cloud Bot 容器"
compact_disk_checkpoint
BUILDX_BUILDER=default docker compose build "$BOT_SERVICE"
compact_disk_checkpoint
bash "$INSTALL_DIR/manage.sh" validate
BOT_STARTED=true
docker compose up -d --no-deps "$BOT_SERVICE"

printf 'TG2CLOUD_STAGE=HEALTH\n'
log "等待 Bot 基础健康检查"
BOT_HEALTH=""
for _ in $(seq 1 40); do
  BOT_HEALTH="$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "$BOT_CONTAINER" 2>/dev/null || true)"
  if [[ "$BOT_HEALTH" == "healthy" ]]; then
    break
  fi
  if [[ "$BOT_HEALTH" == "unhealthy" ]] || [[ "$BOT_HEALTH" == "exited" ]]; then
    break
  fi
  sleep 3
done

compact_disk_checkpoint
if [[ "$BOT_HEALTH" != "healthy" ]]; then
  log "Bot 当前状态：${BOT_HEALTH:-unknown}"
  docker compose ps || true
  docker compose logs --tail=120 "$BOT_SERVICE" || true
  fail "Bot 未通过基础健康检查，请根据上面的日志修正配置"
fi

if [[ "${DEPLOY_CLOUDDRIVE2:-true}" == "true" ]]; then
  log "迁移或修复 CloudDrive2 Docker 网络并执行硬性连通检查"
  export INSTALL_DIR
  bash "$INSTALL_DIR/repair_clouddrive_network.sh" --network-only
fi

log "核对运行中的环境配置、代码指纹和基础健康状态"
bash "$INSTALL_DIR/manage.sh" ready
native_check container "$BOT_CONTAINER"
if [[ "${DEPLOY_CLOUDDRIVE2:-true}" == "true" ]]; then
  native_check container "${EXISTING_CD2:-tg2cloud-clouddrive2}"
fi
ROLLBACK_ARMED=false
# shellcheck disable=SC1091
source "$INSTALL_DIR/backup_retention.sh"
if BACKUP_INVENTORY="$(tg2cloud_backup_inventory "$BACKUP_DIR")"; then
  BACKUP_COUNT="$(awk -F= '$1=="TOTAL_COUNT" {print $2}' <<< "$BACKUP_INVENTORY")"
  BACKUP_BYTES="$(awk -F= '$1=="TOTAL_BYTES" {print $2}' <<< "$BACKUP_INVENTORY")"
  log "当前保留 ${BACKUP_COUNT:-0} 份升级／配置备份，占用约 $(( ${BACKUP_BYTES:-0} / 1024 / 1024 ))MB"
  if [[ "${BACKUP_BYTES:-0}" =~ ^[0-9]+$ ]] && ((BACKUP_BYTES > 5368709120)); then
    log "警告：历史备份已超过 5GB；请先运行 manage.sh backups 核对，再按需手动 prune-backups"
  fi
else
  log "警告：无法统计历史备份；部署已经通过验收，请稍后运行 manage.sh backups 检查"
fi
log "部署完成"
docker compose ps
printf 'TG2CLOUD_INSTALL_DIR=%s\n' "$INSTALL_DIR"
printf 'TG2CLOUD_BOT_HEALTH=%s\n' "$BOT_HEALTH"
printf 'TG2CLOUD_RESULT=SUCCESS\n'
