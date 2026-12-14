"""Local staging and streaming decisions shared by both storage gateways."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, NamedTuple

from tg2cloud.domain.errors import needs_review

STREAM_WINDOW_WAIT = "流式任务等待共享上传窗口"


@dataclass(frozen=True)
class LocalUsage:
    """Active tasks reserve their full size. Failed copies use actual file sizes."""

    active_bytes: int = 0
    retained_bytes: int = 0
    retained_count: int = 0
    pending_growth: int = 0

    @property
    def used_bytes(self) -> int:
        return self.active_bytes + self.retained_bytes


class DownloadDecision(NamedTuple):
    mode: Literal["local", "stream"] | None
    reason: str


def requires_stream(task: dict, budget_bytes: int) -> bool:
    return task.get("transfer_mode") == "stream" or task["file_size"] > budget_bytes


def decide_download(
    task: dict,
    usage: LocalUsage,
    *,
    budget_bytes: int,
    current_free_bytes: int,
    minimum_free_bytes: int,
    stream_slot_available: bool,
) -> DownloadDecision:
    """Decide from one reservation snapshot without querying storage or changing state."""
    size = task["file_size"]
    free = current_free_bytes - usage.pending_growth
    if requires_stream(task, budget_bytes):
        reason = (
            "已按用户选择使用流式模式"
            if task["transfer_mode"] == "stream"
            else "单文件超过本地预算，已切换流式模式"
        )
    elif usage.used_bytes + size <= budget_bytes:
        shortfall = minimum_free_bytes + size - free
        if shortfall > 0:
            return DownloadDecision(
                None,
                f"等待真实磁盘空间（至少还需释放 {shortfall / 1024**3:.2f}GB；可用 /stream #{task['id']} 改为流式）",
            )
        return DownloadDecision("local", "")
    elif usage.retained_bytes + size > budget_bytes and not task["local_path"] and not needs_review(task):
        # Active uploads can drain. Only retained copies justify automatic fallback.
        reason = "本地预算被失败保留文件占用，已切换流式模式"
    else:
        return DownloadDecision(None, "等待本地临时空间额度")

    if free <= minimum_free_bytes:
        return DownloadDecision(None, "等待真实磁盘空间恢复后使用流式模式")
    if not stream_slot_available:
        return DownloadDecision(None, STREAM_WINDOW_WAIT)
    return DownloadDecision("stream", reason)
