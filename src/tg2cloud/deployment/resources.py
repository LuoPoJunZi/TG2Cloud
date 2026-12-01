"""VPS resource probes, storage recommendations and capacity safeguards."""

from __future__ import annotations

import math
import re
import shlex
import shutil
import subprocess  # nosec B404
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath

from tg2cloud.deployment import architecture

GIB = 1024**3
MINIMUM_MEMORY_MIB = 900
MINIMUM_BUDGET_GIB = 2
COMPACT_RESERVE_GIB = 3
COMPACT_HEADROOM_GIB = 3
PROBE_BEGIN = "TG2CLOUD_VPS_PROBE_BEGIN"
PROBE_END = "TG2CLOUD_VPS_PROBE_END"
# Legacy TG115 compatibility for output from an older remote probe.
LEGACY_PROBE_BEGIN = "TG115_VPS_PROBE_BEGIN"
LEGACY_PROBE_END = "TG115_VPS_PROBE_END"
SAFE_INSTALL_DIR = re.compile(r"/opt/[A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+)*")
SUPPORTED_ARCHITECTURES = set(architecture.ALIASES)


@dataclass(frozen=True)
class VpsResources:
    architecture: str
    cpu_cores: int
    memory_total_bytes: int
    memory_available_bytes: int
    swap_total_bytes: int
    filesystem_type: str
    storage_total_bytes: int
    storage_available_bytes: int
    inodes_total: int
    inodes_available: int
    install_present: bool
    install_used_bytes: int
    downloads_used_bytes: int
    backups_used_bytes: int
    docker_same_filesystem: bool
    docker_root_detected: bool
    docker_storage_total_bytes: int
    docker_storage_available_bytes: int
    docker_inodes_total: int
    docker_inodes_available: int
    fuse_available: bool


@dataclass(frozen=True)
class StoragePlan:
    key: str
    label: str
    budget_gb: int
    reserve_gb: int
    safe: bool
    required_available_gb: float
    reason: str


@dataclass(frozen=True)
class StorageAdvice:
    performance_profile: str
    preferred_key: str | None
    balanced: StoragePlan
    stream_first: StoragePlan

    @property
    def preferred(self) -> StoragePlan | None:
        if self.preferred_key == self.balanced.key:
            return self.balanced
        if self.preferred_key == self.stream_first.key:
            return self.stream_first
        return None


@dataclass(frozen=True)
class StorageAssessment:
    safe: bool
    required_available_gb: float
    reason: str


def validate_install_dir(install_dir: str) -> str:
    value = install_dir.strip()
    if not SAFE_INSTALL_DIR.fullmatch(value):
        raise ValueError("安装目录只能是 /opt/ 下不含空格的安全路径")
    if any(part in {".", ".."} for part in value.split("/")):
        raise ValueError("安装目录不能包含 . 或 ..")
    return value


def build_probe_command(install_dir: str, backup_dir: str) -> str:
    """Build a fixed read-only probe command for validated product paths."""
    install_dir = validate_install_dir(install_dir)
    backup_dir = validate_install_dir(backup_dir)
    script = r'''
set -uo pipefail
export LC_ALL=C
install_dir="$1"
backup_dir="$2"

nearest_existing() {
  local candidate="$1" parent
  while [[ ! -e "$candidate" ]]; do
    parent="$(dirname -- "$candidate")"
    [[ "$parent" != "$candidate" ]] || break
    candidate="$parent"
  done
  [[ -e "$candidate" ]] || candidate=/
  printf '%s\n' "$candidate"
}

directory_kib() {
  local value=""
  if [[ -d "$1" ]]; then
    value="$({ timeout 5s du -skx --exclude="$install_dir/clouddrive/mounts" -- "$1" 2>/dev/null || true; } | awk 'NR == 1 {print $1}')"
    [[ "$value" =~ ^[0-9]+$ ]] || value="0"
  fi
  printf '%s\n' "${value:-0}"
}

probe_path="$(nearest_existing "$install_dir")"
docker_root=/var/lib/docker
docker_root_detected=0
if command -v docker >/dev/null 2>&1; then
  detected_root="$(timeout 5s docker info --format '{{.DockerRootDir}}' 2>/dev/null || true)"
  if [[ "$detected_root" == /* && "$detected_root" != *$'\n'* && "$detected_root" != *$'\r'* ]]; then
    docker_root="$detected_root"
    docker_root_detected=1
  fi
fi
docker_path="$(nearest_existing "$docker_root")"
cpu_cores="$(getconf _NPROCESSORS_ONLN 2>/dev/null || nproc 2>/dev/null || printf '1')"
memory_total_kib="$(awk '/^MemTotal:/ {print $2; exit}' /proc/meminfo)"
memory_available_kib="$(awk '/^MemAvailable:/ {print $2; exit}' /proc/meminfo)"
if [[ -z "$memory_available_kib" ]]; then
  memory_available_kib="$(awk '/^MemFree:/ {print $2; exit}' /proc/meminfo)"
fi
swap_total_kib="$(awk '/^SwapTotal:/ {print $2; exit}' /proc/meminfo)"
read -r storage_total_bytes storage_available_bytes < <(
  df -PB1 -- "$probe_path" | awk 'NR == 2 {print $2, $4}'
)
read -r inodes_total inodes_available < <(
  df -Pi -- "$probe_path" | awk 'NR == 2 {print $2, $4}'
)
read -r docker_storage_total_bytes docker_storage_available_bytes < <(
  df -PB1 -- "$docker_path" | awk 'NR == 2 {print $2, $4}'
)
read -r docker_inodes_total docker_inodes_available < <(
  df -Pi -- "$docker_path" | awk 'NR == 2 {print $2, $4}'
)
filesystem_type="$(stat -f -c %T -- "$probe_path")"
install_device="$(stat -c %d -- "$probe_path")"
docker_device="$(stat -c %d -- "$docker_path")"
docker_same_filesystem=0
[[ "$install_device" == "$docker_device" ]] && docker_same_filesystem=1
install_present=0
[[ -d "$install_dir" ]] && install_present=1
fuse_available=0
[[ -c /dev/fuse ]] && fuse_available=1

printf '%s\n' 'TG2CLOUD_VPS_PROBE_BEGIN'
printf 'PROBE_VERSION=2\n'
printf 'ARCHITECTURE=%s\n' "$(uname -m)"
printf 'CPU_CORES=%s\n' "$cpu_cores"
printf 'MEMORY_TOTAL_KIB=%s\n' "$memory_total_kib"
printf 'MEMORY_AVAILABLE_KIB=%s\n' "$memory_available_kib"
printf 'SWAP_TOTAL_KIB=%s\n' "${swap_total_kib:-0}"
printf 'FILESYSTEM_TYPE=%s\n' "$filesystem_type"
printf 'STORAGE_TOTAL_BYTES=%s\n' "$storage_total_bytes"
printf 'STORAGE_AVAILABLE_BYTES=%s\n' "$storage_available_bytes"
printf 'INODES_TOTAL=%s\n' "$inodes_total"
printf 'INODES_AVAILABLE=%s\n' "$inodes_available"
printf 'INSTALL_PRESENT=%s\n' "$install_present"
printf 'INSTALL_USED_KIB=%s\n' "$(directory_kib "$install_dir")"
printf 'DOWNLOADS_USED_KIB=%s\n' "$(directory_kib "$install_dir/downloads")"
printf 'BACKUPS_USED_KIB=%s\n' "$(directory_kib "$backup_dir")"
printf 'DOCKER_SAME_FILESYSTEM=%s\n' "$docker_same_filesystem"
printf 'DOCKER_ROOT_DETECTED=%s\n' "$docker_root_detected"
printf 'DOCKER_STORAGE_TOTAL_BYTES=%s\n' "$docker_storage_total_bytes"
printf 'DOCKER_STORAGE_AVAILABLE_BYTES=%s\n' "$docker_storage_available_bytes"
printf 'DOCKER_INODES_TOTAL=%s\n' "$docker_inodes_total"
printf 'DOCKER_INODES_AVAILABLE=%s\n' "$docker_inodes_available"
printf 'FUSE_AVAILABLE=%s\n' "$fuse_available"
printf '%s\n' 'TG2CLOUD_VPS_PROBE_END'
'''.strip()
    return (
        f"bash -lc {shlex.quote(script)} -- "
        f"{shlex.quote(install_dir)} {shlex.quote(backup_dir)}"
    )


def _parse_non_negative(name: str, values: dict[str, str]) -> int:
    raw = values[name]
    if not re.fullmatch(r"[0-9]+", raw):
        raise ValueError(f"VPS 资源探测字段 {name} 不是非负整数")
    return int(raw)


def parse_probe_output(output: str) -> VpsResources:
    if PROBE_BEGIN in output and PROBE_END in output:
        begin, end = PROBE_BEGIN, PROBE_END
    elif LEGACY_PROBE_BEGIN in output and LEGACY_PROBE_END in output:
        begin, end = LEGACY_PROBE_BEGIN, LEGACY_PROBE_END
    else:
        raise ValueError("VPS 资源探测结果缺少完整边界")
    block = output.rsplit(begin, 1)[1].split(end, 1)[0]
    values: dict[str, str] = {}
    for raw_line in block.splitlines():
        line = raw_line.strip().strip("\r")
        if not line or "=" not in line:
            continue
        key, value = line.split("=", 1)
        if key in values:
            raise ValueError(f"VPS 资源探测字段重复：{key}")
        values[key] = value.strip()
    required = {
        "PROBE_VERSION",
        "ARCHITECTURE",
        "CPU_CORES",
        "MEMORY_TOTAL_KIB",
        "MEMORY_AVAILABLE_KIB",
        "SWAP_TOTAL_KIB",
        "FILESYSTEM_TYPE",
        "STORAGE_TOTAL_BYTES",
        "STORAGE_AVAILABLE_BYTES",
        "INODES_TOTAL",
        "INODES_AVAILABLE",
        "INSTALL_PRESENT",
        "INSTALL_USED_KIB",
        "DOWNLOADS_USED_KIB",
        "BACKUPS_USED_KIB",
        "DOCKER_SAME_FILESYSTEM",
        "DOCKER_ROOT_DETECTED",
        "DOCKER_STORAGE_TOTAL_BYTES",
        "DOCKER_STORAGE_AVAILABLE_BYTES",
        "DOCKER_INODES_TOTAL",
        "DOCKER_INODES_AVAILABLE",
        "FUSE_AVAILABLE",
    }
    missing = required - values.keys()
    if missing:
        raise ValueError("VPS 资源探测缺少字段：" + ", ".join(sorted(missing)))
    if values["PROBE_VERSION"] != "2":
        raise ValueError("VPS 资源探测版本不兼容")
    architecture = values["ARCHITECTURE"]
    filesystem_type = values["FILESYSTEM_TYPE"]
    if not re.fullmatch(r"[A-Za-z0-9._+-]+", architecture):
        raise ValueError("VPS CPU 架构字段格式异常")
    if not re.fullmatch(r"[A-Za-z0-9._+/-]+", filesystem_type):
        raise ValueError("VPS 文件系统类型字段格式异常")
    numbers = {name: _parse_non_negative(name, values) for name in required if name not in {
        "PROBE_VERSION", "ARCHITECTURE", "FILESYSTEM_TYPE"
    }}
    cpu_cores = numbers["CPU_CORES"]
    memory_total = numbers["MEMORY_TOTAL_KIB"] * 1024
    memory_available = numbers["MEMORY_AVAILABLE_KIB"] * 1024
    storage_total = numbers["STORAGE_TOTAL_BYTES"]
    storage_available = numbers["STORAGE_AVAILABLE_BYTES"]
    docker_storage_total = numbers["DOCKER_STORAGE_TOTAL_BYTES"]
    docker_storage_available = numbers["DOCKER_STORAGE_AVAILABLE_BYTES"]
    if not 1 <= cpu_cores <= 4096:
        raise ValueError("VPS CPU 核心数超出合理范围")
    if memory_total <= 0 or memory_available > memory_total:
        raise ValueError("VPS 内存探测结果不合理")
    if storage_total <= 0 or storage_available > storage_total:
        raise ValueError("VPS 存储探测结果不合理")
    if docker_storage_total <= 0 or docker_storage_available > docker_storage_total:
        raise ValueError("VPS Docker 存储探测结果不合理")
    for flag in (
        "INSTALL_PRESENT",
        "DOCKER_SAME_FILESYSTEM",
        "DOCKER_ROOT_DETECTED",
        "FUSE_AVAILABLE",
    ):
        if numbers[flag] not in {0, 1}:
            raise ValueError(f"VPS 资源探测标志 {flag} 格式异常")
    return VpsResources(
        architecture=architecture,
        cpu_cores=cpu_cores,
        memory_total_bytes=memory_total,
        memory_available_bytes=memory_available,
        swap_total_bytes=numbers["SWAP_TOTAL_KIB"] * 1024,
        filesystem_type=filesystem_type,
        storage_total_bytes=storage_total,
        storage_available_bytes=storage_available,
        inodes_total=numbers["INODES_TOTAL"],
        inodes_available=numbers["INODES_AVAILABLE"],
        install_present=bool(numbers["INSTALL_PRESENT"]),
        install_used_bytes=numbers["INSTALL_USED_KIB"] * 1024,
        downloads_used_bytes=numbers["DOWNLOADS_USED_KIB"] * 1024,
        backups_used_bytes=numbers["BACKUPS_USED_KIB"] * 1024,
        docker_same_filesystem=bool(numbers["DOCKER_SAME_FILESYSTEM"]),
        docker_root_detected=bool(numbers["DOCKER_ROOT_DETECTED"]),
        docker_storage_total_bytes=docker_storage_total,
        docker_storage_available_bytes=docker_storage_available,
        docker_inodes_total=numbers["DOCKER_INODES_TOTAL"],
        docker_inodes_available=numbers["DOCKER_INODES_AVAILABLE"],
        fuse_available=bool(numbers["FUSE_AVAILABLE"]),
    )


def _performance_profile(resources: VpsResources) -> str:
    memory_gb = resources.memory_total_bytes / GIB
    if resources.cpu_cores >= 4 and memory_gb >= 7.5:
        return "批量"
    if resources.cpu_cores >= 2 and memory_gb >= 3.5:
        return "标准"
    return "保守"


def _installation_headroom_gb(
    resources: VpsResources, managed_storage: bool
) -> int:
    if resources.install_present:
        return 3
    return 6 if managed_storage else 3


def _docker_headroom_gb(
    resources: VpsResources, managed_storage: bool
) -> int:
    if resources.install_present:
        return 3 if managed_storage else 2
    return 6 if managed_storage else 4


def _resource_blocker(
    resources: VpsResources,
    *,
    managed_storage: bool,
    requires_fuse: bool,
    minimum_memory_mb: int,
) -> str | None:
    if resources.architecture not in SUPPORTED_ARCHITECTURES:
        return f"当前 CPU 架构暂不支持：{resources.architecture}"
    if resources.memory_total_bytes < minimum_memory_mb * 1024**2:
        return f"VPS 总内存不足 {minimum_memory_mb} MiB，未达到安装门槛"
    if requires_fuse and not resources.fuse_available:
        return "VPS 未提供 /dev/fuse，无法运行受管 CloudDrive2"
    if resources.inodes_total and resources.inodes_available < max(
        1000, math.ceil(resources.inodes_total * 0.01)
    ):
        return "目标文件系统可用 inode 低于安全线"
    if not resources.docker_same_filesystem:
        docker_required_gb = _docker_headroom_gb(resources, managed_storage)
        docker_available_gb = resources.docker_storage_available_bytes / GIB
        if docker_available_gb + 1e-9 < docker_required_gb:
            return (
                f"Docker 数据文件系统至少需要 {docker_required_gb}GB 可用空间，"
                f"当前只有 {docker_available_gb:.1f}GB"
            )
        if (
            resources.docker_inodes_total
            and resources.docker_inodes_available
            < max(1000, math.ceil(resources.docker_inodes_total * 0.01))
        ):
            return "Docker 数据文件系统可用 inode 低于安全线"
    return None


def _make_plan(
    *,
    key: str,
    label: str,
    raw_budget_gb: float,
    maximum_budget_gb: int,
    reserve_gb: int,
    available_gb: float,
    occupied_gb: float,
    overhead_gb: int,
) -> StoragePlan:
    occupied_ceiling = math.ceil(occupied_gb)
    budget_gb = max(occupied_ceiling, min(maximum_budget_gb, math.floor(raw_budget_gb)))
    if available_gb >= reserve_gb + overhead_gb + max(0, MINIMUM_BUDGET_GIB - occupied_gb):
        budget_gb = max(MINIMUM_BUDGET_GIB, budget_gb)
    additional_budget = max(0.0, budget_gb - occupied_gb)
    required = reserve_gb + overhead_gb + additional_budget
    safe = budget_gb >= MINIMUM_BUDGET_GIB and available_gb + 1e-9 >= required
    if safe:
        reason = "满足任务预算、磁盘保留线和安装余量"
    elif budget_gb < MINIMUM_BUDGET_GIB:
        minimum = reserve_gb + overhead_gb + max(0, MINIMUM_BUDGET_GIB - occupied_gb)
        reason = f"至少需要 {minimum:.1f} GiB 可用空间，目前还差 {max(0, minimum - available_gb):.2f} GiB"
    else:
        reason = f"至少需要 {required:.1f}GB 可用空间"
    return StoragePlan(
        key=key,
        label=label,
        budget_gb=budget_gb,
        reserve_gb=reserve_gb,
        safe=safe,
        required_available_gb=required,
        reason=reason,
    )


def recommend_storage(
    resources: VpsResources,
    *,
    managed_clouddrive: bool,
    managed_storage: bool | None = None,
    requires_fuse: bool | None = None,
    minimum_memory_mb: int = MINIMUM_MEMORY_MIB,
    compact: bool = False,
) -> StorageAdvice:
    if managed_storage is None:
        managed_storage = managed_clouddrive
    if requires_fuse is None:
        requires_fuse = managed_clouddrive
    total_gb = resources.storage_total_bytes / GIB
    available_gb = resources.storage_available_bytes / GIB
    occupied_gb = resources.downloads_used_bytes / GIB
    overhead_gb = COMPACT_HEADROOM_GIB if compact else _installation_headroom_gb(resources, managed_storage)
    reserve_gb = COMPACT_RESERVE_GIB if compact else max(8, min(20, math.ceil(total_gb * 0.20)))
    safe_pool_gb = available_gb - overhead_gb - reserve_gb
    balanced = _make_plan(
        key="balanced",
        label="均衡模式",
        raw_budget_gb=max(0.0, safe_pool_gb) * 0.60,
        maximum_budget_gb=20,
        reserve_gb=reserve_gb,
        available_gb=available_gb,
        occupied_gb=occupied_gb,
        overhead_gb=overhead_gb,
    )
    stream_first = _make_plan(
        key="stream_first",
        label="流式优先",
        raw_budget_gb=max(0.0, safe_pool_gb) * 0.50,
        maximum_budget_gb=8,
        reserve_gb=reserve_gb,
        available_gb=available_gb,
        occupied_gb=occupied_gb,
        overhead_gb=overhead_gb,
    )
    blocker = _resource_blocker(
        resources,
        managed_storage=managed_storage,
        requires_fuse=requires_fuse,
        minimum_memory_mb=minimum_memory_mb,
    )
    if blocker:
        balanced = replace(balanced, safe=False, reason=blocker)
        stream_first = replace(stream_first, safe=False, reason=blocker)
    if stream_first.safe and (
        total_gb < 50 or available_gb < 40 or balanced.budget_gb < 12
    ):
        preferred_key = stream_first.key
    elif balanced.safe:
        preferred_key = balanced.key
    elif stream_first.safe:
        preferred_key = stream_first.key
    else:
        preferred_key = None
    return StorageAdvice(
        performance_profile=_performance_profile(resources),
        preferred_key=preferred_key,
        balanced=balanced,
        stream_first=stream_first,
    )


def assess_storage_choice(
    resources: VpsResources,
    *,
    budget_gb: float,
    reserve_gb: float,
    managed_clouddrive: bool,
    managed_storage: bool | None = None,
    requires_fuse: bool | None = None,
    minimum_memory_mb: int = MINIMUM_MEMORY_MIB,
    compact: bool = False,
) -> StorageAssessment:
    if managed_storage is None:
        managed_storage = managed_clouddrive
    if requires_fuse is None:
        requires_fuse = managed_clouddrive
    available_gb = resources.storage_available_bytes / GIB
    occupied_gb = resources.downloads_used_bytes / GIB
    overhead_gb = COMPACT_HEADROOM_GIB if compact else _installation_headroom_gb(resources, managed_storage)
    additional_budget = max(0.0, budget_gb - occupied_gb)
    required = max(8.0, reserve_gb + overhead_gb + additional_budget)
    if compact:
        try:
            required = compact_runtime_bytes(budget_gb, reserve_gb) / GIB + overhead_gb
        except ValueError as exc:
            return StorageAssessment(False, required, str(exc))
    blocker = _resource_blocker(
        resources,
        managed_storage=managed_storage,
        requires_fuse=requires_fuse,
        minimum_memory_mb=minimum_memory_mb,
    )
    if blocker:
        return StorageAssessment(False, required, blocker)
    if (available_gb if compact else available_gb + 1e-9) < required:
        return StorageAssessment(
            False,
            required,
            f"当前配置至少需要 {required:.1f}GB 可用空间，VPS 只有 {available_gb:.1f}GB",
        )
    return StorageAssessment(True, required, "当前配置通过部署前容量校验")


def compact_overlay_paths(root: PurePosixPath, mountinfo: str) -> tuple[PurePosixPath, ...]:
    mounts = [fields for line in mountinfo.splitlines() if (fields := line.split())[4:5] == ["/"]]
    if len(mounts) != 1:
        raise ValueError("未找到唯一的 Nginx 根挂载")
    overlay = mounts[0][mounts[0].index("-") + 1:]
    if overlay[0] != "overlay":
        raise ValueError("不支持该镜像存储驱动的小盘安装")
    options = dict(option.split("=", 1) for option in overlay[-1].split(",") if "=" in option)
    upper, work = (PurePosixPath(options[name]) for name in ("upperdir", "workdir"))
    if any(not path.is_absolute() or ".." in path.parts for path in (upper, work)) or work.parent != upper.parent:
        raise ValueError("无法确认镜像层位置")
    if upper.is_relative_to(root / "overlay2") and upper.name == "diff":
        return upper, work, root / "overlay2"
    if (len(upper.parts) >= 6 and upper.name == "fs" and upper.parent.name.isdigit()
            and upper.parents[1].name == "snapshots" and upper.parents[2].name == "io.containerd.snapshotter.v1.overlayfs"):
        store = upper.parents[3]
        return upper, work, store, upper.parents[1], store / "io.containerd.content.v1.content"
    raise ValueError("无法识别镜像层位置")


def compact_disk_free(install_dir: str, nginx_id: str) -> int:
    """Verify the actual image store of the running local proxy before using a smaller allowance."""
    unavailable = "无法确认安装目录与 Docker 镜像、构建缓存位于同一文件系统"
    if not re.fullmatch(r"[0-9a-f]{64}", nginx_id):
        raise ValueError("已有 Nginx 容器标识无效")

    executable = shutil.which("docker")
    if not executable or not Path(executable).is_absolute():
        raise ValueError(unavailable)

    def docker(*args: str) -> str:
        # Fixed local Docker commands and a validated container ID.
        result = subprocess.run(  # nosec B603
            [executable, *args], capture_output=True, text=True, timeout=10, check=True,
        )
        return result.stdout.strip()

    def device(path: Path) -> int:
        while not path.exists() and path != path.parent:
            path = path.parent
        return path.stat().st_dev

    try:
        architecture.check_environment()
        root = Path(docker("info", "--format", "{{.DockerRootDir}}"))
        if not root.is_absolute() or root == root.parent:
            raise ValueError(unavailable)
        root = root.resolve(strict=True)
        identity, pid = docker("container", "inspect", "--format", "{{.Id}} {{.State.Pid}}", nginx_id).split()
        if identity != nginx_id or not re.fullmatch(r"[1-9][0-9]*", pid):
            raise ValueError(unavailable)
        info = Path("/proc") / pid / "mountinfo"
        overlay_dirs = compact_overlay_paths(PurePosixPath(root.as_posix()), info.read_text(encoding="utf-8"))
        upper, work, *image_dirs = (Path(str(path)) for path in overlay_dirs)
        dirs = [upper, work, *image_dirs, root, root / "buildkit", Path("/opt"), Path("/usr"),
                Path("/var/cache/apt"), Path("/var/lib/apt"), Path("/var/lib/dpkg")]
        if not upper.is_dir() or not work.is_dir():
            raise ValueError(unavailable)
        target = Path(validate_install_dir(install_dir))
        install_device = device(target)
        if any(device(path) != install_device for path in dirs):
            raise ValueError(unavailable)
        return shutil.disk_usage(next(path for path in (target, *target.parents) if path.exists())).free
    except (OSError, KeyError, IndexError, UnicodeError, subprocess.SubprocessError, ValueError) as exc:
        raise ValueError(unavailable) from exc


def compact_checkpoint(install_dir: str, nginx_id: str, config_path: Path, initial: str) -> int:
    """Use the selected budget at every cold-install disk checkpoint."""
    values = {}
    for line in config_path.read_text(encoding="utf-8").splitlines():
        key, _, value = line.partition("=")
        if key in {"LOCAL_TEMP_BUDGET_GB", "MIN_FREE_DISK_GB"}:
            if key in values:
                raise ValueError("重复的任务预算或磁盘安全线")
            try:
                values[key] = float(value)
            except ValueError:
                raise ValueError("小盘安装任务预算或磁盘安全线格式无效") from None
    budget = values.get("LOCAL_TEMP_BUDGET_GB", 0)
    reserve = values.get("MIN_FREE_DISK_GB", 0)
    needed = compact_runtime_bytes(budget, reserve)
    available = compact_disk_free(install_dir, nginx_id)
    if initial:
        if not re.fullmatch(r"[0-9]{1,20}", initial) or int(initial) < needed + COMPACT_HEADROOM_GIB * GIB:
            raise ValueError("小盘首次安装容量复检基线无效")
        minimum = max(needed, int(initial) - COMPACT_HEADROOM_GIB * GIB)
    else:
        minimum = needed + COMPACT_HEADROOM_GIB * GIB
    if available < minimum:
        raise ValueError(f"小盘安装余量或任务安全线不足，需要 {minimum / GIB:.2f} GiB，可用 {available / GIB:.2f} GiB")
    return available


def compact_runtime_bytes(budget: float, reserve: float) -> int:
    if not (MINIMUM_BUDGET_GIB <= budget <= 100000 and COMPACT_RESERVE_GIB <= reserve <= 100000):
        raise ValueError("小盘安装任务预算至少 2 GiB，磁盘安全线至少 3 GiB")
    return math.ceil((budget + reserve) * GIB)


if __name__ == "__main__":
    import sys

    if len(sys.argv) != 6 or sys.argv[1] != "--compact-checkpoint":
        raise SystemExit("无效的小盘安装复检参数")
    try:
        print(compact_checkpoint(sys.argv[2], sys.argv[3], Path(sys.argv[4]), sys.argv[5]))
    except (OSError, UnicodeError, OverflowError):
        raise SystemExit("无法读取小盘安装容量") from None
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
