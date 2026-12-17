"""Small shared recovery policies; no remote mutations or backend assumptions."""

from __future__ import annotations

from tg2cloud.domain.models import STAGING_PATTERN, StagingScan

__all__ = ["STAGING_PATTERN", "DownloadStalledError", "RemoteReviewRequired", "SourceTemporaryError", "StagingReview", "StagingScan", "failure_kind", "needs_review", "redact_text", "safe_failure"]

import re
from typing import ClassVar
from urllib.parse import quote


class RemoteReviewRequired(RuntimeError):
    """The recorded object must be kept until the owner chooses a recovery action."""


class StagingReview(RemoteReviewRequired):
    MESSAGES: ClassVar[dict[str, str]] = {
        "staging": "REMOTE_REVIEW: 写入后临时文件大小复验未通过，尚未改名，请核对远端暂存",
        "final": "REMOTE_REVIEW: 改名后正式文件大小复验未通过，请核对目标目录",
        "stall": "REMOTE_REVIEW: 流式下载无进度中断，远端暂存待核对",
        "interrupted": "REMOTE_REVIEW: 流式传输中断，远端暂存待核对",
    }

    def __init__(self, stage: str):
        super().__init__(self.MESSAGES[stage])


class DownloadStalledError(TimeoutError):
    """Only raised after the idle source operation has actually terminated."""

    def __init__(self):
        super().__init__("Telegram 下载长时间无数据进度；本次尝试已安全回收，按现有次数限制重试")

class SourceTemporaryError(ConnectionError):
    """A fixed, safe source error that retains the existing bounded retries."""
    MESSAGES: ClassVar[dict[str, str]] = {
        "server": "Telegram 服务端暂时异常；已保留任务信息供有限重试",
        "network": "Telegram 连接失败或请求超时；已保留任务信息供有限重试",
    }

    def __init__(self, kind: str):
        if kind not in self.MESSAGES:
            raise ValueError("未知临时来源错误类别")
        self.kind = kind
        super().__init__(self.MESSAGES[kind])


def failure_kind(error: BaseException | str) -> str:
    if isinstance(error, SourceTemporaryError):
        return error.kind
    text = str(error)
    if isinstance(error, RemoteReviewRequired) or text.startswith(("REMOTE_REVIEW:", "MOVE_UNCERTAIN:")):
        return "remote_conflict"
    # Explicit response codes outrank incidental numbers in paths or tracebacks.
    response = re.search(
        r"\b(?:http(?:/\d+(?:\.\d+)?)?(?:\s+status)?|status)(?:\s+code)?"
        r"(?:\s*[:=]\s*|\s+)(401|403|409|412|429|5\d\d)(?![\w./-])",
        text, re.IGNORECASE,
    )
    if response:
        return {"401": "authentication", "403": "permission", "429": "rate_limited",
                "409": "remote_conflict", "412": "remote_conflict"}.get(response[1], "server")
    for pattern, kind in (
        (r"(?<![.\-:/\w#])401(?![\-/\w]|(?:\s*(?:秒|分钟|小时|字节|MB|GB|[!=<>])))|unauthorized", "authentication"),
        (r"(?<![.\-:/\w#])403(?![\-/\w]|(?:\s*(?:秒|分钟|小时|字节|MB|GB|[!=<>])))|forbidden", "permission"),
        (r"(?<![.\-:/\w#])429(?![\-/\w]|(?:\s*(?:秒|分钟|小时|字节|MB|GB|[!=<>])))|too many requests", "rate_limited"),
        (r"(?<![.\-:/\w#])5\d\d(?![\-/\w]|(?:\s*(?:秒|分钟|小时|字节|MB|GB|[!=<>])))", "server"),
        (r"(?<![.\-:/\w#])(?:409|412)(?![\-/\w]|(?:\s*(?:秒|分钟|小时|字节|MB|GB|[!=<>])))|immutable|already exists", "remote_conflict"),
    ):
        if re.search(pattern, text, re.IGNORECASE):
            return kind
    if isinstance(error, FileNotFoundError):
        return "local_missing"
    return "network"

FAILURE_MESSAGES = {
    "authentication": "WebDAV 认证失败（401）；请核对凭据后手动重试",
    "permission": "WebDAV 权限不足（403）；请核对目录和用户权限",
    "rate_limited": "WebDAV 请求受限（429）；暂停自动重试，等待服务端解除限流",
    "server": "存储服务暂时异常（5xx）；已保留任务信息",
    "remote_conflict": "远端文件不完整或结果不确定；保留远端和本地文件，请核对后选择换名重传",
    "local_missing": "本地文件不可访问；请检查磁盘和挂载状态",
    "network": "传输连接或验证失败；已保留任务信息供重试",
}

_SAFE_MESSAGES = frozenset((
    *StagingReview.MESSAGES.values(),
    *FAILURE_MESSAGES.values(),
    *SourceTemporaryError.MESSAGES.values(),
    "REMOTE_REVIEW: " + FAILURE_MESSAGES["remote_conflict"],
    "REMOTE_REVIEW: 远端文件归属待核对；保留本地与远端文件",
    str(DownloadStalledError()),
    "本地文件不可访问；请检查磁盘",
    "未记录具体错误",
    "重启后无法清理不完整文件",
    "下载重试次数已经用完",
    "流式传输重试次数已经用完；使用 /retry 可重新开始",
    "上传重试次数已经用完；本地完整文件已保留",
    "任务接收后 WebDAV 基础目录变化；保留文件并停止自动恢复，请核对配置",
    "远端正式文件和 VPS 本地副本都无法确认，已停止自动操作",
    "远端正式文件不存在，保留本地副本并重新上传",
    "数据库记录的本地完整文件不存在",
    "远端已接收，但 VPS 本地文件暂时无法清理",
    "来源消息或附件暂不可读；可能已删除或不再包含附件，请核对原消息",
    "个人监听账号授权失效；请在 tg2cloud 的监听管理中重新登录",
    "来源用户名、聊天 ID 或邀请链接无效或已失效；请核对后重新填写",
    "Telegram 拒绝读取此附件；请核对来源权限，本程序不会绕过服务端拒绝",
    "监听账号尚未加入来源，或没有读取权限；请先在该个人账号中加入并核对权限",
    "连接 Telegram 失败或超时；请检查 VPS 网络后重试，来源尚未添加",
    "无法解析来源；请填写当前个人账号已加入的 @用户名、聊天 ID 或有效链接",
    "来源核验未完成；请检查监听账号与来源后重试，未显示内部错误或凭据",
    "来源不是已加入且可访问的频道或群组",
    "无法确认账号仍在来源中；停止接收",
    "账号已退出或不能读取此来源",
    "无法确认来源成员权限",
    "监听账号未连接或任务归属不匹配",
    "监听授权已停用或读取身份变化，请重新授权后手动重试",
    "来源身份不一致",
    "监听连接已变化；请重新核验附件",
    "监听来源不可访问，请检查来源或账号状态",
    "来源附件已变化；停止原任务，避免下载错误文件",
    "未核验的监听附件不能下载",
    "监听连接已变化；停止下载，不切换读取身份",
    "任务已取消；停止监听下载",
    "监听连接已变化；忽略旧请求错误，请重新核验任务",
    "监听任务无法取得匹配的管理员读取身份",
    "未登录；请先在 Linux 终端授权",
    "授权失效或个人账号不匹配",
    "来源保存根目录已变化；来源已暂停，请核对并恢复原 Bot 保存配置",
    "来源已登记并暂停；目录创建未完成，请检查网关连接、权限和保存目录后重试",
    "尚未加入该来源；请先在个人 Telegram 中申请加入",
))
_SAFE_PATTERNS = (
    re.compile(r"Telegram 限流，需等待至少 \d+ 秒；已记录账号冷却"),
    re.compile(r"Telegram 限流，请等待 \d+ 秒后重试；账号冷却期间不会接收新任务"),
    re.compile(r"本地文件大小错误：\d+ != \d+(?:；且无法清理本地文件)?"),
)


def _atomic_safe_failure(error: BaseException | str) -> str:
    if isinstance(error, StagingReview) and str(error) in StagingReview.MESSAGES.values():
        return str(error)
    if isinstance(error, DownloadStalledError):
        return str(error)
    if isinstance(error, SourceTemporaryError):
        return SourceTemporaryError.MESSAGES[error.kind]
    if isinstance(error, str):
        if error in _SAFE_MESSAGES or any(pattern.fullmatch(error) for pattern in _SAFE_PATTERNS):
            return error
        if error.startswith("远端已接收，但 VPS 本地文件暂时无法清理："):
            return "远端已接收，但 VPS 本地文件暂时无法清理"
        size_cleanup = re.fullmatch(r"(本地文件大小错误：\d+ != \d+)；且无法清理：[\s\S]+", error)
        if size_cleanup:
            return f"{size_cleanup[1]}；且无法清理本地文件"
    kind = failure_kind(error)
    prefix = "REMOTE_REVIEW: " if kind == "remote_conflict" else ""
    return prefix + FAILURE_MESSAGES[kind]


def safe_failure(error: BaseException | str) -> str:
    """Never persist/forward external stderr, URLs, tokens or passwords."""
    if isinstance(error, str):
        if error.startswith("下载重试次数已经用完；"):
            return "下载重试次数已经用完；" + _atomic_safe_failure(error.removeprefix("下载重试次数已经用完；"))
        if error.startswith("流式传输重试次数已经用完；") and error.endswith("；使用 /retry 可重新开始"):
            inner = error.removeprefix("流式传输重试次数已经用完；").removesuffix("；使用 /retry 可重新开始")
            return f"流式传输重试次数已经用完；{_atomic_safe_failure(inner)}；使用 /retry 可重新开始"
        if error.startswith("检查已接收的远端文件失败："):
            return "检查已接收的远端文件失败：" + _atomic_safe_failure(error.removeprefix("检查已接收的远端文件失败："))
    return _atomic_safe_failure(error)

def needs_review(task: dict) -> bool:
    return bool(task.get("staging_review")) or task.get("failure_kind") == "remote_conflict" or str(task.get("error") or "").startswith(
        ("REMOTE_REVIEW:", "MOVE_UNCERTAIN:")
    )

def redact_text(text: str, settings) -> str:
    # Mask labelled values before exact replacement can obscure the label itself.
    text = re.sub(r"https?://[^\s\"'<>]+", "[URL]", text)
    text = re.sub(
        r"(?i)(authorization\s*[:=]\s*(?:(?:basic|bearer|digest|token)\s+)?)[^\s,;\r\n]+",
        r"\1[REDACTED]",
        text,
    )
    text = re.sub(
        r"(?i)((?:set-)?cookie\s*[:=]\s*)[^\r\n]+",
        r"\1[REDACTED]",
        text,
    )
    text = re.sub(r"(?i)(token|password)([=:]\s*)[^\s,;]+",
                  r"\1\2[REDACTED]", text)
    for key in ("bot_token", "api_hash", "cd2_password"):
        value = getattr(settings, key, "")
        if isinstance(value, str) and value:
            for variant in (value, quote(value, safe="")):
                text = text.replace(variant, "[REDACTED]")
    return text
