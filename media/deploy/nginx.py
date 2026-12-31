"""Render the Media-owned Nginx reverse proxy.

Media deliberately keeps its Go HTTP server on loopback.  This module owns only
the Media-specific Nginx service and configuration.  It never edits the shared
TG2Cloud CloudDrive2/OpenList proxy project.
"""

from __future__ import annotations

import re

IMAGE = "nginx:1.30.5-alpine"
SERVICE = "tg2cloud-media-nginx.service"
BACKEND = 17880
_DOMAIN = re.compile(
    r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+"
    r"[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?"
)


def validate(domain: str, port: int) -> tuple[str, int]:
    domain = domain.strip().lower().rstrip(".")
    if not domain or len(domain) > 253 or not _DOMAIN.fullmatch(domain):
        raise ValueError("请输入单独的 DNS 域名，不含路径或端口")
    if type(port) is not int or not 1 <= port <= 65535 or port == BACKEND:
        raise ValueError("Nginx HTTPS 端口无效或与 Media 回环端口冲突")
    return domain, port


def render(domain: str, port: int = 443) -> str:
    domain, port = validate(domain, port)
    http_redirect = ""
    if port == 443:
        http_redirect = f"""
server {{
    listen 80;
    listen [::]:80;
    server_name {domain};
    location ^~ /.well-known/acme-challenge/ {{
        root /var/lib/tg2cloud-media/acme;
        default_type text/plain;
        try_files $uri =404;
    }}
    location / {{ return 308 https://$host$request_uri; }}
}}
"""
    return f"""worker_processes auto;
pid /tmp/tg2cloud-media-nginx.pid;
error_log /dev/stderr warn;

events {{ worker_connections 1024; }}

http {{
    include /etc/nginx/mime.types;
    default_type application/octet-stream;
    access_log off;
    server_tokens off;
    client_max_body_size 16m;
    map $http_upgrade $connection_upgrade {{
        default upgrade;
        '' close;
    }}
{http_redirect}
server {{
    listen {port} ssl;
    listen [::]:{port} ssl;
    server_name {domain};
    ssl_certificate /etc/tg2cloud-media/fullchain.pem;
    ssl_certificate_key /etc/tg2cloud-media/privkey.pem;
    ssl_protocols TLSv1.2 TLSv1.3;
    ssl_session_cache shared:TG2CloudMediaTLS:10m;
    ssl_session_timeout 1d;
    ssl_session_tickets off;
    location / {{
        proxy_pass http://127.0.0.1:{BACKEND};
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto https;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection $connection_upgrade;
        proxy_connect_timeout 10s;
        proxy_send_timeout 60s;
        proxy_read_timeout 120s;
    }}
}}
}}
"""


def unit(domain: str, port: int = 443) -> str:
    validate(domain, port)
    return """[Unit]
Description=TG2Cloud Media Nginx reverse proxy
Requires=tg2cloud-media.service
After=tg2cloud-media.service network-online.target
Wants=network-online.target

[Service]
Type=simple
User=root
Group=root
UMask=0077
NoNewPrivileges=yes
PrivateTmp=yes
ProtectSystem=strict
ProtectHome=yes
ReadWritePaths=/run /var/lib/tg2cloud-media
ExecStartPre=/usr/sbin/nginx -t -c /etc/tg2cloud-media/nginx.conf
ExecStart=/usr/sbin/nginx -c /etc/tg2cloud-media/nginx.conf -g 'daemon off;'
ExecReload=/usr/sbin/nginx -t -c /etc/tg2cloud-media/nginx.conf
ExecReload=/bin/kill -HUP $MAINPID
Restart=on-failure
RestartSec=5

[Install]
WantedBy=multi-user.target
"""
