"""Resolve the packaged CLI and read the result announced by the current run."""

import asyncio
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path

from auto_mas_core.host.utils import is_admin, process
from auto_mas_core.log_flow import Node
from auto_mas_core.utils import ProcessRunner, sanitize_log_message

_SUMMARY_LINE = re.compile(
    r"^\d{4}-\d{2}-\d{2} \S+ INFO \S+ DailyTask:"
    r"日常执行情况汇总已创建(?:并打开|（未打开）): ([^\r\n]+)\r?$",
    re.MULTILINE,
)
# The additional stopped states and section labels are from ok-ap v0.11.7
# i18n_src/daily.json. Earlier reports still use the Chinese labels.
_STATUS_LINE = re.compile(
    r"执行状态:\s*(完成|部分失败|异常结束|未开始|已中止|Stopped|中止|중단됨)"
)
_STOPPED_STATES = {"已中止", "Stopped", "中止", "중단됨"}
_START_ERROR = re.compile(
    r"^\d{4}-\d{2}-\d{2} \S+ ERROR \S+ ok:start error\b", re.MULTILINE
)
INSTALLATION_LOCK = asyncio.Lock()
_SECTIONS = {
    "成功任务:": "success",
    "失败任务:": "failed",
    "跳过任务:": "skipped",
    "已中止任务:": "warning",
    "已中止任務:": "warning",
    "Stopped tasks:": "warning",
    "中止したタスク:": "warning",
    "중단된 작업:": "warning",
    "未处理任务:": "info",
    "未處理任務:": "info",
    "Unprocessed tasks:": "info",
    "未処理のタスク:": "info",
    "미처리 작업:": "info",
}
# The SDK exposes warning/info, but no stopped/unprocessed display statuses.
_NODE_TYPES = {"warning": "一键日常 · 已中止", "info": "一键日常 · 未处理"}


def _startup_failure_hint(message: str) -> str:
    if not is_admin():
        message += (
            "；当前托管进程未以管理员权限运行，若游戏尚未启动，"
            "ok-ap 无法自行启动 PC 游戏"
        )
    return (
        message + "；请先在同一桌面正常启动游戏，确认可被 ok-ap 识别后再运行专项"
        "。如需自动启动，请先确认原生 ok-ap 已识别正确的游戏路径"
    )


@dataclass(frozen=True)
class DailyResult:
    state: str
    nodes: tuple[Node, ...]


@dataclass(frozen=True)
class OkApInstallation:
    root: Path

    @property
    def app_dir(self) -> Path:
        return self.root / "data" / "apps" / "ok-ap"

    @property
    def python(self) -> Path:
        return self.app_dir / "python" / "python.exe"

    @property
    def work_dir(self) -> Path:
        return self.app_dir / "working"

    def validate(self) -> None:
        if not self.python.is_file() or not (self.work_dir / "main.py").is_file():
            raise ValueError(
                "未找到 ok-ap 自带的 Python 和 CLI，请先在原启动器中安装或更新 ok-ap"
            )

    async def ensure_idle(self) -> None:
        for program in (
            self.root / "ok-ap.exe",
            self.python,
            self.python.with_name("pythonw.exe"),
        ):
            if program.is_file() and not await process.is_process_stopped(
                program, all_sessions=True
            ):
                raise ValueError("无法确认 ok-ap 已退出，请关闭已打开的 ok-ap 再试")

    async def run_daily(self, timeout_minutes: int) -> DailyResult:
        async with INSTALLATION_LOCK:
            self.validate()
            await self.ensure_idle()

            # The bundled interpreter must load its own dependencies, even in MAS dev shells.
            env = {
                key: value
                for key, value in os.environ.items()
                if key.upper() not in {"PYTHONHOME", "PYTHONPATH"}
            }
            env["PYTHONIOENCODING"] = "utf-8"
            # OpenVINO uses CI mode to skip its telemetry sender, which can block
            # the unattended CLI's exit after ok-ap has already written the report.
            env["CI"] = "true"
            started = time.time_ns()
            try:
                result = await ProcessRunner.run_process(
                    self.python,
                    "-s",
                    "main.py",
                    "--headless",
                    "--task",
                    "DailyTask",
                    cwd=self.work_dir,
                    env=env,
                    timeout=timeout_minutes * 60,
                    if_merge_std=True,
                    kill_tree_on_cancel=True,
                )
            except TimeoutError as exc:
                raise RuntimeError(
                    f"ok-ap 超过 {timeout_minutes} 分钟运行时限"
                ) from exc

            if result.returncode != 0:
                message = f"ok-ap CLI 退出码 {result.returncode}，请查看原生日志"
                if _START_ERROR.search(result.stdout):
                    message = _startup_failure_hint(message)
                raise RuntimeError(message)
            return await asyncio.to_thread(self._read_summary, result.stdout, started)

    def _read_summary(self, output: str, started: int) -> DailyResult:
        paths = _SUMMARY_LINE.findall(output)
        if len(paths) != 1:
            if _START_ERROR.search(output):
                raise RuntimeError(
                    _startup_failure_hint("ok-ap 未能启动日常任务，请查看原生日志")
                )
            raise RuntimeError(
                "无法确认本次 ok-ap 日常汇总，请在 ok-ap 的日常任务中启用「生成汇总文件」并查看原生日志"
            )

        report = (self.work_dir / paths[0]).resolve()
        report_dir = (self.work_dir / "user_data" / "reports").resolve()
        if (
            not report_dir.is_relative_to(self.work_dir.resolve())
            or not report.is_relative_to(report_dir)
            or report.suffix.lower() != ".txt"
        ):
            raise RuntimeError("ok-ap 返回的日常汇总路径无效")
        if report.stat().st_mtime_ns < started:
            raise RuntimeError("ok-ap 返回了本次任务启动前的日常汇总")

        with report.open(encoding="utf-8-sig") as stream:
            stream.readline(4096)  # Report title
            stream.readline(4096)  # Separator
            status = _STATUS_LINE.fullmatch(stream.readline(4096).strip())
            if status is None:
                raise RuntimeError("无法识别 ok-ap 原生汇总中的执行状态")
            sections = iter(stream.read(64 * 1024).splitlines())
            nodes = []
            for line in sections:
                if (outcome := _SECTIONS.get(line)) is None:
                    continue
                tasks = next(sections, "").strip()
                if not tasks or tasks == "无":
                    continue
                for name in tasks.split(", "):
                    nodes.append(
                        Node(
                            sequence=len(nodes) + 1,
                            source="file",
                            status=outcome,
                            node_type=_NODE_TYPES.get(outcome, "一键日常"),
                            text=sanitize_log_message(name)[:256],
                        )
                    )
            state = "已中止" if status[1] in _STOPPED_STATES else status[1]
            return DailyResult(state, tuple(nodes))
