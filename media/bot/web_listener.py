"""Web-driven personal Telegram authorization for the independent Media Bot."""

from __future__ import annotations

import asyncio
import json
import os
import stat
import tempfile
import time
from contextlib import ExitStack
from pathlib import Path

from telethon.errors import SessionPasswordNeededError

from tg2cloud.listening import account


def request_path(settings) -> Path:
    return settings.data_dir.parent / "listener-login.json"


def read_request(path: Path) -> dict:
    try:
        info = path.stat()
        if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077:
            return {"state": "invalid"}
        value = json.loads(path.read_text(encoding="utf8"))
        return value if isinstance(value, dict) else {"state": "invalid"}
    except (OSError, ValueError, TypeError):
        return {"state": "idle"}


def write_request(path: Path, value: dict) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf8", dir=path.parent, prefix=".listener-", delete=False
    ) as target:
        target.write(json.dumps(value, ensure_ascii=True, separators=(",", ":")))
        target.write("\n")
        target.flush()
        os.fchmod(target.fileno(), 0o600)
        name = target.name
    os.replace(name, path)


async def wait_value(path: Path, key: str) -> str:
    for _ in range(600):
        value = read_request(path)
        if value.get("state") == "cancelled":
            raise RuntimeError("网页已取消监听账号授权")
        answer = str(value.get(key, "")).strip()
        if answer:
            value.pop(key, None)
            value["state"] = "verifying"
            value["updated"] = int(time.time())
            write_request(path, value)
            return answer
        await asyncio.sleep(1)
    raise RuntimeError("网页授权等待超时，请重新开始")


async def login(settings, db, path: Path, request: dict) -> None:
    phone = str(request.get("phone", "")).strip()
    if not phone:
        raise ValueError("网页没有提供手机号")
    account.write_state(db, enabled=False, status="网页授权进行中")
    with ExitStack() as stack:
        for attempt in range(15):
            try:
                session = stack.enter_context(account.session_lock(settings))
                break
            except BlockingIOError:
                if attempt == 14:
                    raise ValueError("监听 Session 正在使用，请稍后重新授权") from None
                await asyncio.sleep(1)
        previous = account.state(db).get("account")
        target = session.with_suffix(".session")
        reauth = previous is not None and target.is_file()
        login_path = session
        if reauth:
            private = stack.enter_context(tempfile.TemporaryDirectory(dir=session.parent))
            login_path = Path(private) / "personal"
        personal = account.client(settings, login_path)
        try:
            await personal.connect()
            if await personal.is_user_authorized():
                me = await personal.get_me()
            else:
                await personal.send_code_request(phone)
                value = read_request(path) | {"state": "code_required", "updated": int(time.time())}
                value.pop("code", None)
                write_request(path, value)
                code = await wait_value(path, "code")
                try:
                    await personal.sign_in(phone=phone, code=code)
                except SessionPasswordNeededError:
                    value = read_request(path) | {"state": "password_required", "updated": int(time.time())}
                    value.pop("password", None)
                    write_request(path, value)
                    await personal.sign_in(password=await wait_value(path, "password"))
                me = await personal.get_me()
            if not me or getattr(me, "bot", None) is not False:
                raise ValueError("必须使用个人 Telegram 账号，不能使用 Bot")
            if previous is not None and previous != me.id:
                raise ValueError("监听账号身份已变化，保留原来源和任务")
            await personal.disconnect()
            personal = None
            if reauth:
                account.replace_session(login_path.with_suffix(".session"), target)
            account.write_state(db, account=me.id, enabled=False, status="已登录，监听停用")
            write_request(path, {"state": "success", "account": me.id, "updated": int(time.time())})
        finally:
            if personal is not None:
                await personal.disconnect()


async def listener_login_loop(bot) -> None:
    path = request_path(bot.settings)
    while not bot._stop.is_set():
        value = read_request(path)
        if value.get("state") == "requested":
            value["state"] = "running"
            value["updated"] = int(time.time())
            write_request(path, value)
            try:
                await login(bot.settings, bot.db, path, value)
            except Exception as exc:  # noqa: BLE001 - private boundary hides auth details
                write_request(path, {"state": "failed", "message": str(exc)[:160], "updated": int(time.time())})
                account.write_state(bot.db, enabled=False, status="网页授权失败")
        await asyncio.sleep(2)
