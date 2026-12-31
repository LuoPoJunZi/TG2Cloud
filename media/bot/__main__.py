import argparse
import asyncio
import json
import os
import signal
import stat
from pathlib import Path

from tg2cloud import install_network_policy
from tg2cloud.config import Settings
from tg2cloud.listening import account
from tg2cloud.persistence.paths import database_path
from tg2cloud.persistence.sqlite import TaskDB

from .bridge import Library
from .service import MediaBot


def required(name):
    value = os.getenv("TG2CLOUD_MEDIA_" + name, "").strip()
    if not value:
        raise RuntimeError("缺少 TG2CLOUD_MEDIA_" + name)
    return value


def configured(root, name):
    path = root / "bot" / "config.json"
    try:
        info = path.stat()
        if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600:
            return os.getenv("TG2CLOUD_MEDIA_" + name, "").strip()
        values = json.loads(path.read_text(encoding="utf8"))
    except (OSError, ValueError, TypeError):
        values = {}
    return str(values.get(name, values.get(name.lower(), ""))).strip() or os.getenv(
        "TG2CLOUD_MEDIA_" + name, ""
    ).strip()


def number(name, default=None):
    value = os.getenv("TG2CLOUD_MEDIA_" + name, default)
    if not value or not value.isascii() or not value.isdigit() or int(value) < 1:
        raise RuntimeError("请检查 TG2CLOUD_MEDIA_" + name)
    return int(value)


def settings():
    root = Path(required("ROOT"))
    if not root.is_absolute() or root.resolve() != root or root == root.parent:
        raise RuntimeError("Media 需要独立的绝对路径")
    home = root / "bot"
    for path in (home, home / "data", home / "downloads", home / "logs"):
        if path.is_symlink():
            raise RuntimeError("Media Bot 目录不能使用符号链接")
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
    api_id = configured(root, "API_ID")
    api_hash = configured(root, "API_HASH")
    bot_token = configured(root, "BOT_TOKEN")
    admin_id = configured(root, "ADMIN_ID")
    if not api_id or not api_hash or not bot_token or not admin_id:
        raise RuntimeError("等待网站首次设置中的 Telegram Bot 配置")
    if not api_id.isascii() or not api_id.isdigit() or int(api_id) < 1:
        raise RuntimeError("请检查 TG2CLOUD_MEDIA_API_ID")
    if not admin_id.isascii() or not admin_id.isdigit() or int(admin_id) < 1:
        raise RuntimeError("请检查 TG2CLOUD_MEDIA_ADMIN_ID")
    return Settings(
        api_id=int(api_id),
        api_hash=api_hash,
        bot_token=bot_token,
        allowed_user_id=int(admin_id),
        storage_backend="media",
        destination_label="TG2Cloud Media",
        data_dir=home / "data",
        download_dir=home / "downloads",
        log_dir=home / "logs",
        rclone_config_path=home / "data" / "unused",
        cd2_target="",
        cd2_url="",
        cd2_user="",
        cd2_password="",
        local_budget_bytes=number("BUDGET_MIB", "2048") << 20,
        min_free_disk_bytes=number("RESERVE_MIB", "3072") << 20,
        control_interval=5,
        cpu_target_low=40,
        cpu_target_high=75,
        cpu_pressure=90,
        memory_soft_min_bytes=768 << 20,
        memory_hard_min_bytes=512 << 20,
        ramp_up_step=1,
        ramp_down_factor=0.5,
        max_retries=3,
        remote_health_interval=30,
    )


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("init", "listener-login", "run"))
    action = parser.parse_args().action
    os.umask(0o077)
    install_network_policy()
    if action == "init":
        settings()
        return
    while True:
        try:
            config = settings()
        except RuntimeError:
            if action != "run":
                raise
            await asyncio.sleep(5)
            continue
        if action == "listener-login":
            db = TaskDB(database_path(config.data_dir))
            try:
                await account.login(config, db)
            finally:
                db.close()
            return
        bridge = Library(number("PORT", "17880"), required("HANDOFF_KEY"))
        if not (await bridge.probe()).accessible:
            raise RuntimeError("Media 未就绪，请检查服务、端口、收件目录和交接密钥")
        service = MediaBot(config, destination=bridge)
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            try:
                loop.add_signal_handler(sig, service._stop.set)
            except NotImplementedError:
                pass
        try:
            await service.run()
        finally:
            await service.stop()
        return


if __name__ == "__main__":
    asyncio.run(main())
