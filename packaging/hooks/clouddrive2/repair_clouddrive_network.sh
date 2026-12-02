#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

INSTALL_DIR="${INSTALL_DIR:-/opt/tg2cloud-clouddrive2}"
BACKUP_DIR="/opt/tg2cloud-clouddrive2-backups"
BOT_SERVICE="tg2cloud-clouddrive2-bot"
BOT_CONTAINER="tg2cloud-clouddrive2-bot"
CD2_MANAGED_CONTAINER="tg2cloud-clouddrive2"
DOCKER_NETWORK="tg2cloud-clouddrive2-net"
MODE="${1:-full}"
REPAIR_TEMP_ENV=""
ENV_STAGE=""
LAST_PROBE_FAILURE=""
RESOLVED_CD2_IP=""

cleanup_temp_env() {
  [[ -z "${REPAIR_TEMP_ENV:-}" ]] || rm -f -- "$REPAIR_TEMP_ENV"
  [[ -z "${ENV_STAGE:-}" ]] || rm -f -- "$ENV_STAGE"
}
trap cleanup_temp_env EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

log() {
  printf '[TG2Cloud-REPAIR] %s\n' "$*"
}

fail() {
  trap - ERR
  printf '[TG2Cloud-REPAIR][ERROR] %s\n' "$*" >&2
  printf 'TG2CLOUD_REPAIR=FAILED\n' >&2
  exit 1
}

read_env_value_fallback() {
  local file="$1" primary="$2" legacy="$3" value=""
  value="$(awk -F= -v k="$primary" '$1==k {sub(/^[^=]*=/,""); print; exit}' "$file")"
  if [[ -z "$value" && -n "$legacy" ]]; then
    value="$(awk -F= -v k="$legacy" '$1==k {sub(/^[^=]*=/,""); print; exit}' "$file")"
  fi
  printf '%s' "$value"
}

update_env_keys() {
  ENV_STAGE="$(mktemp "$INSTALL_DIR/.env-repair-XXXXXXXX")" || return 1
  sed 's/\r$//' "$INSTALL_DIR/.env" > "$ENV_STAGE" || return 1
  local key value
  while (( $# )); do
    key="$1"; value="$2"; shift 2
    if grep -q "^$key=" "$ENV_STAGE"; then
      sed -i "s|^$key=.*$|$key=$value|" "$ENV_STAGE" || return 1
    else
      if [[ -s "$ENV_STAGE" && "$(tail -c 1 "$ENV_STAGE" | wc -l)" -eq 0 ]]; then
        printf '\n' >> "$ENV_STAGE" || return 1
      fi
      printf '%s=%s\n' "$key" "$value" >> "$ENV_STAGE" || return 1
    fi
  done
  mv -f -- "$ENV_STAGE" "$INSTALL_DIR/.env" || return 1
  ENV_STAGE=""
}

recover_webdav_credentials() {
  local backup username_b64 password_b64 username password status
  REPAIR_TEMP_ENV="$(mktemp /tmp/tg2cloud-webdav-credentials.XXXXXX)"
  while IFS= read -r backup; do
    [[ -n "$backup" ]] || continue
    if ! tar -xOf "$backup" ./.env > "$REPAIR_TEMP_ENV" 2>/dev/null; then
      continue
    fi
    sed -i 's/\r$//' "$REPAIR_TEMP_ENV"
    username_b64="$(read_env_value_fallback "$REPAIR_TEMP_ENV" WEBDAV_USERNAME_B64 CD2_WEBDAV_USERNAME_B64)"
    password_b64="$(read_env_value_fallback "$REPAIR_TEMP_ENV" WEBDAV_PASSWORD_B64 CD2_WEBDAV_PASSWORD_B64)"
    [[ -n "$username_b64" && -n "$password_b64" ]] || continue
    username="$(printf '%s' "$username_b64" | base64 -d 2>/dev/null)" \
      || continue
    password="$(printf '%s' "$password_b64" | base64 -d 2>/dev/null)" \
      || continue
    status="$(
      curl -sS --connect-timeout 5 --max-time 10 \
        -u "$username:$password" \
        -X PROPFIND -H 'Depth: 0' \
        -o /dev/null -w '%{http_code}' \
        http://127.0.0.1:19798/dav/ 2>/dev/null || true
    )"
    if [[ "$status" == "200" || "$status" == "207" ]]; then
      update_env_keys WEBDAV_USERNAME_B64 "$username_b64" CD2_WEBDAV_USERNAME_B64 "$username_b64" \
        WEBDAV_PASSWORD_B64 "$password_b64" CD2_WEBDAV_PASSWORD_B64 "$password_b64" || return 1
      rm -f -- "$REPAIR_TEMP_ENV"
      REPAIR_TEMP_ENV=""
      return 0
    fi
  done < <(
    find "$BACKUP_DIR" -maxdepth 1 -type f -name 'config-*.tar.gz' \
      -printf '%T@ %p\n' 2>/dev/null \
      | sort -nr | cut -d' ' -f2-
  )
  rm -f -- "$REPAIR_TEMP_ENV"
  REPAIR_TEMP_ENV=""
  return 1
}

sanitize_docker_error() {
  local raw="${1:-}"
  if [[ -z "$raw" ]]; then
    printf '%s' "（无额外输出）"
    return 0
  fi
  printf '%s' "$raw" \
    | tr '\r' ' ' \
    | sed -E \
      -e 's#([a-zA-Z][a-zA-Z0-9+.-]*://)[^/@[:space:]]+:[^/@[:space:]]+@#\1***:***@#g' \
      -e 's/((password|passwd|token|secret|authorization|auth|cookie)[[:space:]]*[:=][[:space:]]*)[^[:space:];,]+/\1[REDACTED]/Ig' \
    | tr '\n' ' ' \
    | sed -E 's/[[:space:]]+/ /g; s/^[[:space:]]+//; s/[[:space:]]+$//' \
    | cut -c1-400
}

probe_loopback_19798() {
  curl -fsS --max-time 5 http://127.0.0.1:19798/ >/dev/null 2>&1
}

resolve_bot_ip() {
  local target_host="$1"
  docker exec -e TG2CLOUD_CD2_ENDPOINT="$target_host" \
    "$BOT_CONTAINER" python -c \
    'import os,socket; print(socket.gethostbyname(os.environ["TG2CLOUD_CD2_ENDPOINT"]))' \
    2>/dev/null
}

probe_bot_endpoint() {
  local target_host="$1"
  docker exec -e TG2CLOUD_CD2_ENDPOINT="$target_host" \
    "$BOT_CONTAINER" python -c \
    'import os,socket; h=os.environ["TG2CLOUD_CD2_ENDPOINT"]; socket.getaddrinfo(h,19798); s=socket.create_connection((h,19798),5); s.close()' \
    >/dev/null 2>&1
}

container_has_target_alias() {
  local container_name="$1"
  local aliases_csv="$2"
  local alias
  local -a aliases=()
  if [[ "$container_name" == "$CD2_MANAGED_CONTAINER" ]]; then
    return 0
  fi
  IFS=',' read -r -a aliases <<< "$aliases_csv"
  for alias in "${aliases[@]}"; do
    if [[ "$alias" == "$CD2_MANAGED_CONTAINER" ]]; then
      return 0
    fi
  done
  return 1
}

verify_cd2_network_health() {
  local target_host="$1"
  local expected_ip="${2:-}"
  local attempts="${TG2CLOUD_PROBE_ATTEMPTS:-45}"
  local interval="${TG2CLOUD_PROBE_INTERVAL:-2}"
  local attempt resolved_ip=""
  LAST_PROBE_FAILURE=""
  RESOLVED_CD2_IP=""
  for (( attempt = 1; attempt <= attempts; attempt++ )); do
    if ! probe_loopback_19798; then
      LAST_PROBE_FAILURE="宿主机回环 127.0.0.1:19798 不可达"
    elif ! resolved_ip="$(resolve_bot_ip "$target_host")" || [[ -z "$resolved_ip" ]]; then
      LAST_PROBE_FAILURE="Bot 容器内无法通过 Docker DNS 解析 $target_host"
    elif [[ -n "$expected_ip" && "$resolved_ip" != "$expected_ip" ]]; then
      LAST_PROBE_FAILURE="Bot 解析 $target_host 得到 $resolved_ip，与容器当前端点 $expected_ip 不一致"
    elif ! probe_bot_endpoint "$target_host"; then
      LAST_PROBE_FAILURE="Bot 容器无法连通 $target_host ($resolved_ip):19798"
    else
      RESOLVED_CD2_IP="$resolved_ip"
      LAST_PROBE_FAILURE=""
      return 0
    fi
    if (( attempt < attempts )) && [[ "$interval" != "0" ]]; then
      sleep "$interval"
    fi
  done
  return 1
}

trap 'fail "修复在第 ${LINENO} 行失败。请保留完整日志。"' ERR

[[ "$(id -u)" -eq 0 ]] || fail "修复脚本必须以 root 或 sudo 运行"
[[ "$INSTALL_DIR" =~ ^/opt/[A-Za-z0-9._-]+(/[A-Za-z0-9._-]+)*$ ]] \
  || fail "安装目录必须是 /opt/ 下的安全绝对路径"
[[ "/$INSTALL_DIR/" != *"/../"* && "/$INSTALL_DIR/" != *"/./"* ]] \
  || fail "安装目录不能包含 . 或 .. 路径段"
[[ "$INSTALL_DIR" != /opt/tg115 ]] \
  || fail "检测到旧 TG115 安装目录 /opt/tg115；TG2Cloud 不会迁移、覆盖或修复该部署"
[[ -f "$INSTALL_DIR/docker-compose.yml" ]] || fail "找不到现有 TG2Cloud 部署"
[[ -f "$INSTALL_DIR/.env" ]] || fail "找不到现有 TG2Cloud 配置"
command -v docker >/dev/null 2>&1 || fail "Docker 不可用"

[[ ! -e /opt/tg115 ]] || log "检测到旧目录 /opt/tg115；保留不动"
for legacy_container in tg115-bot tg115-clouddrive2; do
  if docker container inspect "$legacy_container" >/dev/null 2>&1; then
    log "检测到旧容器 $legacy_container；保留不动，不参与修复"
  fi
done
if docker network inspect tg115 >/dev/null 2>&1; then
  log "检测到旧 TG115 Network tg115；本次修复不会使用或修改它"
fi
if [[ "$(docker inspect --format '{{.State.Running}}' tg115-clouddrive2 2>/dev/null || true)" == true \
  && "$(docker inspect --format '{{.HostConfig.NetworkMode}}' tg115-clouddrive2 2>/dev/null || true)" == host ]]; then
  if command -v ss >/dev/null 2>&1; then
    [[ -z "$(ss -H -ltn '( sport = :19798 )')" ]] \
      || fail "旧 TG115 正在占用固定端口 19798；请自行处理后重新检测，不会自动停用"
  elif timeout 2 bash -c 'echo >/dev/tcp/127.0.0.1/19798' >/dev/null 2>&1; then
    fail "旧 TG115 正在占用固定端口 19798；请自行处理后重新检测，不会自动停用"
  fi
fi

cd "$INSTALL_DIR"
docker compose config --quiet

DEPLOY_CLOUDDRIVE2="$(awk -F= '$1=="DEPLOY_CLOUDDRIVE2" {print $2; exit}' .env)"
DEPLOY_CLOUDDRIVE2="${DEPLOY_CLOUDDRIVE2%$'\r'}"

docker network inspect "$DOCKER_NETWORK" >/dev/null 2>&1 \
  || docker network create "$DOCKER_NETWORK" >/dev/null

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
CD2_CONTAINER="${CD2_MATCHES[0]:-}"
PORT_19798_CONTAINER="$(
  docker ps --format '{{.Names}}|{{.Ports}}' \
    | awk -F'|' '$2 ~ /:19798->/ {print $1; exit}'
)"
if [[ "$PORT_19798_CONTAINER" == tg115-clouddrive2 ]]; then
  fail "旧 TG115 容器正在占用固定端口 19798；请自行处理后重新检测，不会自动停用或改端口"
fi
if [[ -z "$CD2_CONTAINER" && -n "$PORT_19798_CONTAINER" ]]; then
  fail "容器 $PORT_19798_CONTAINER 占用 19798 端口，但无法确认它是 CloudDrive2；拒绝自动修改"
fi
if [[ -z "$CD2_CONTAINER" ]]; then
  [[ "${DEPLOY_CLOUDDRIVE2:-true}" == "true" ]] \
    || fail "当前配置没有启用由 VPS 管理 CloudDrive2，且没有发现现有容器"
  log "没有发现正在运行的 CloudDrive2，按当前 Compose 配置启动"
  modprobe fuse 2>/dev/null || true
  [[ -c /dev/fuse ]] || fail "VPS 没有提供 /dev/fuse"
  docker compose pull clouddrive2
  docker compose up -d clouddrive2
  CD2_CONTAINER="$CD2_MANAGED_CONTAINER"
fi

docker inspect "$CD2_CONTAINER" >/dev/null 2>&1 \
  || fail "无法检查 CloudDrive2 容器：$CD2_CONTAINER"
[[ "$(docker inspect --format '{{.State.Running}}' "$CD2_CONTAINER")" == "true" ]] \
  || fail "CloudDrive2 容器没有运行：$CD2_CONTAINER"

log "保留现有 CloudDrive2 容器和登录数据：$CD2_CONTAINER"
CD2_NETWORK_MODE="$(
  docker inspect --format '{{.HostConfig.NetworkMode}}' "$CD2_CONTAINER"
)"
CD2_ENDPOINT_HOST="$CD2_MANAGED_CONTAINER"
if [[ "$CD2_NETWORK_MODE" == "host" || "$CD2_NETWORK_MODE" == container:* ]]; then
  log "CloudDrive2 使用 $CD2_NETWORK_MODE 网络；Bot 自动使用相同网络命名空间"
  COMPOSE_TMP="$INSTALL_DIR/.docker-compose.yml.tg2cloud-repair"
  awk -v network_mode="$CD2_NETWORK_MODE" '
    /^  tg2cloud-clouddrive2-bot:/ { in_bot=1; print; next }
    in_bot && /^networks:/ { in_bot=0 }
    in_bot && /^    (extra_hosts|networks):[[:space:]]*$/ {
      skip_list=1
      next
    }
    skip_list && /^      - / { next }
    skip_list { skip_list=0 }
    in_bot && /^    network_mode:/ { next }
    in_bot && /^    container_name:[[:space:]]*tg2cloud-clouddrive2-bot[[:space:]]*$/ {
      print
      print "    network_mode: " network_mode
      next
    }
    { print }
  ' "$INSTALL_DIR/docker-compose.yml" > "$COMPOSE_TMP"
  install -m 600 "$COMPOSE_TMP" "$INSTALL_DIR/docker-compose.yml"
  rm -f -- "$COMPOSE_TMP"

  CD2_HOST_URL_B64="$(
    printf '%s' 'http://127.0.0.1:19798/dav' | base64 | tr -d '\n'
  )"
  update_env_keys WEBDAV_URL_B64 "$CD2_HOST_URL_B64" CD2_WEBDAV_URL_B64 "$CD2_HOST_URL_B64"
  docker compose config --quiet
  docker compose up -d --force-recreate "$BOT_SERVICE"
  CD2_ENDPOINT_HOST="127.0.0.1"
  log "等待 CloudDrive2 管理端口和 Bot 本地回环连通"
  if ! verify_cd2_network_health "$CD2_ENDPOINT_HOST" ""; then
    docker ps -a --filter "name=$CD2_CONTAINER" || true
    fail "Bot 仍无法通过 $CD2_ENDPOINT_HOST:19798 访问 CloudDrive2（${LAST_PROBE_FAILURE:-探测失败}）"
  fi
else
  docker compose up -d "$BOT_SERVICE"

  CD2_CONTAINER_ID="$(docker inspect --format '{{.Id}}' "$CD2_CONTAINER" 2>/dev/null || true)"
  CD2_ALL_NETWORKS="$(
    # shellcheck disable=SC2016
    docker inspect --format '{{range $k,$v := .NetworkSettings.Networks}}{{$k}} {{end}}' \
      "$CD2_CONTAINER" 2>/dev/null || true
  )"
  CD2_ALL_NETWORKS_LABEL="${CD2_ALL_NETWORKS% }"
  CD2_NET_LIST=()
  read -r -a CD2_NET_LIST <<< "$CD2_ALL_NETWORKS"
  CD2_OTHER_NETWORKS="$(
    for net in "${CD2_NET_LIST[@]}"; do
      [[ "$net" == "$DOCKER_NETWORK" ]] || printf '%s ' "$net"
    done
  )"
  CD2_OTHER_NETWORKS="${CD2_OTHER_NETWORKS% }"
  CD2_TARGET_NET_INFO="$(
    # shellcheck disable=SC2016
    docker inspect \
      --format '{{with index .NetworkSettings.Networks "'"$DOCKER_NETWORK"'"}}{{.EndpointID}}|{{.IPAddress}}|{{range $i, $a := .Aliases}}{{if $i}},{{end}}{{$a}}{{end}}{{end}}' \
      "$CD2_CONTAINER" 2>/dev/null
  )" || fail "无法检查 CloudDrive2 的目标网络端点；已保留原连接"
  NET_CONTAINERS_INFO="$(
    # shellcheck disable=SC2016
    docker network inspect \
      --format '{{range $cid, $ep := .Containers}}{{$cid}}|{{$ep.EndpointID}}|{{$ep.Name}}|{{$ep.IPv4Address}}{{"\n"}}{{end}}' \
      "$DOCKER_NETWORK" 2>/dev/null
  )" || fail "无法检查目标网络成员；已保留原连接"

  CONFLICT_HOLDER="$(
    awk -F'|' -v self_id="$CD2_CONTAINER_ID" -v target="$CD2_MANAGED_CONTAINER" '
      NF >= 3 && $3 == target && $1 != self_id { print $1; exit }
    ' <<< "$NET_CONTAINERS_INFO"
  )"
  if [[ -n "$CONFLICT_HOLDER" ]]; then
    fail "目标网络 $DOCKER_NETWORK 中已有其他容器 ($CONFLICT_HOLDER) 占用 $CD2_MANAGED_CONTAINER；保留现有网络（${CD2_ALL_NETWORKS_LABEL:-无}），拒绝断开或修改"
  fi

  if [[ -n "$CD2_TARGET_NET_INFO" ]]; then
    IFS='|' read -r CD2_ENDPOINT_ID CD2_ENDPOINT_IP CD2_ENDPOINT_ALIASES <<< "$CD2_TARGET_NET_INFO"
    if [[ -z "$CD2_CONTAINER_ID" || -z "$CD2_ENDPOINT_ID" || -z "$CD2_ENDPOINT_IP" ]]; then
      fail "无法核对容器 $CD2_CONTAINER 在 $DOCKER_NETWORK 中的身份或端点归属；保留原连接及现有网络（${CD2_ALL_NETWORKS_LABEL:-无}）"
    fi
    if [[ -n "${NET_CONTAINERS_INFO//[[:space:]]/}" ]]; then
      NET_ENDPOINT_ID="$(
        awk -F'|' -v self_id="$CD2_CONTAINER_ID" '
          NF >= 2 && $1 == self_id { print $2; exit }
        ' <<< "$NET_CONTAINERS_INFO"
      )"
      if [[ -z "$NET_ENDPOINT_ID" || "$NET_ENDPOINT_ID" != "$CD2_ENDPOINT_ID" ]]; then
        fail "容器 $CD2_CONTAINER 的网络端点与 $DOCKER_NETWORK 归属记录不一致（container=${CD2_ENDPOINT_ID}, network=${NET_ENDPOINT_ID:-missing}）；保留原端点及现有网络（${CD2_ALL_NETWORKS_LABEL:-无}）"
      fi
    fi

    log "检测到 $CD2_CONTAINER 已在 $DOCKER_NETWORK，正在核验原连接"
    if ! verify_cd2_network_health "$CD2_ENDPOINT_HOST" "$CD2_ENDPOINT_IP"; then
      docker ps -a --filter "name=$CD2_CONTAINER" || true
      docker network inspect "$DOCKER_NETWORK" || true
      alias_hint=""
      if ! container_has_target_alias "$CD2_CONTAINER" "${CD2_ENDPOINT_ALIASES:-}"; then
        alias_hint="缺少 $CD2_MANAGED_CONTAINER 别名，请在维护窗口单独修复。"
      fi
      fail "已有端点探测失败（${LAST_PROBE_FAILURE:-未知原因}）；已保留 $CD2_CONTAINER 的原端点 ($CD2_ENDPOINT_IP) 及现有网络（${CD2_ALL_NETWORKS_LABEL:-无}），未执行断开。${alias_hint}"
    fi
    log "复用现有健康端点（零断连）：$CD2_CONTAINER ($CD2_ENDPOINT_IP)"
  else
    log "将现有容器 $CD2_CONTAINER 增量接入 $DOCKER_NETWORK 并配置 $CD2_MANAGED_CONTAINER 别名"
    if ! DOCKER_NET_ERR="$(
      docker network connect --alias "$CD2_MANAGED_CONTAINER" \
        "$DOCKER_NETWORK" "$CD2_CONTAINER" 2>&1
    )"; then
      fail "将 $CD2_CONTAINER 接入 $DOCKER_NETWORK 失败，已保留容器原有网络（${CD2_OTHER_NETWORKS:-none}）：$(sanitize_docker_error "$DOCKER_NET_ERR")"
    fi
    CD2_ENDPOINT_IP="$(
      docker inspect \
        --format '{{with index .NetworkSettings.Networks "'"$DOCKER_NETWORK"'"}}{{.IPAddress}}{{end}}' \
        "$CD2_CONTAINER" 2>/dev/null || true
    )"
    [[ -n "$CD2_ENDPOINT_IP" ]] \
      || fail "接入 $DOCKER_NETWORK 后无法读取 $CD2_CONTAINER 的端点 IP；原有网络（${CD2_OTHER_NETWORKS:-none}）保留不变"
    log "等待 CloudDrive2 管理端口和 Bot 内部 DNS/TCP 连通"
    if ! verify_cd2_network_health "$CD2_ENDPOINT_HOST" "$CD2_ENDPOINT_IP"; then
      docker ps -a --filter "name=$CD2_CONTAINER" || true
      docker network inspect "$DOCKER_NETWORK" || true
      fail "Bot 仍无法通过 $CD2_ENDPOINT_HOST:19798 访问 CloudDrive2（${LAST_PROBE_FAILURE:-探测失败}）"
    fi
  fi
fi

CD2_IP="$RESOLVED_CD2_IP"
log "Bot 已解析并连通 CloudDrive2：$CD2_IP:19798"

if [[ "$MODE" != "--network-only" ]]; then
  log "执行真实 WebDAV 写入、校验、改名和清理"
  if ! VERIFY_OUTPUT="$(
    docker compose exec -T "$BOT_SERVICE" python -m app.verify_destination 2>&1
  )"; then
    printf '%s\n' "$VERIFY_OUTPUT"
    if grep -Eqi '401 Unauthorized|Invalid credentials' <<< "$VERIFY_OUTPUT" \
      && recover_webdav_credentials; then
      log "已从 VPS 安全备份恢复可用 WebDAV 凭据；保留当前根目录设置"
      docker compose up -d --force-recreate "$BOT_SERVICE"
      for _ in $(seq 1 30); do
        [[ "$(
          docker inspect --format \
            '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' \
            "$BOT_CONTAINER" 2>/dev/null || true
        )" == "healthy" ]] && break
        sleep 2
      done
      docker compose exec -T "$BOT_SERVICE" python -m app.verify_destination
    else
      fail "真实 WebDAV 写入验收失败"
    fi
  else
    printf '%s\n' "$VERIFY_OUTPUT"
  fi
fi

PERSISTED_REPAIR="$INSTALL_DIR/repair_clouddrive_network.sh"
if [[ "$(readlink -f "$0")" != "$(readlink -f "$PERSISTED_REPAIR")" ]]; then
  install -m 700 "$0" "$PERSISTED_REPAIR"
  log "Persisted the current repair program to $PERSISTED_REPAIR"
fi

printf 'TG2CLOUD_REPAIR_CONTAINER=%s\n' "$CD2_CONTAINER"
printf 'TG2CLOUD_REPAIR=SUCCESS\n'
