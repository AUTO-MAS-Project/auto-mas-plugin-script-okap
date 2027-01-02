import asyncio
from collections import Counter
from datetime import date, datetime
from pathlib import Path

from auto_mas_core import (
    AutoProxyWorker,
    DeviceHandle,
    TaskScriptItem,
    TaskUserItem,
    UserEntry,
    UserExpander,
)
from auto_mas_core.adapters.script import begin_attempt
from auto_mas_core.execution_session import is_worker
from auto_mas_core.host.core_notify_task_content import build_script_statistics_payload
from auto_mas_core.host.models_schema import HistoryWrite
from auto_mas_core.host.services import execute_script_task
from auto_mas_core.host.utils import IS_WINDOWS, UTC4
from auto_mas_core.notify import Notify, TaskResultReport
from auto_mas_core.utils import get_logger, sanitize_log_message

from .backup import snapshot
from .config import OkApConfig, OkApUserConfig
from .history import attach_replay
from .pc_game import ensure_pc_game, selected_pc_game
from .runtime import INSTALLATION_LOCK, DailyResult, OkApInstallation

logger = get_logger("ok-ap 专项")
_TIME_FORMAT = "%Y-%m-%d %H:%M:%S"
_LABELS = {
    "success": "成功",
    "failed": "失败",
    "warning": "已中止",
    "skipped": "跳过",
    "info": "未处理",
}


def _details(result: DailyResult, mode: str) -> tuple[str, ...]:
    if mode == "关闭":
        return ()
    if mode == "逐条":
        return tuple(f"{_LABELS[node.status]}：{node.text}" for node in result.nodes)
    counts = Counter((node.status, node.text) for node in result.nodes)
    return tuple(
        f"{label}：" + "、".join(names)
        for status, label in _LABELS.items()
        if (
            names := [
                f"{name} ×{n}" if n > 1 else name
                for (outcome, name), n in counts.items()
                if outcome == status
            ]
        )
    )


class OkApWorker(AutoProxyWorker):
    def __init__(
        self,
        expander: "OkApExpander",
        user: TaskUserItem,
        config: OkApUserConfig | None,
        *,
        device: DeviceHandle | None = None,
    ) -> None:
        super().__init__(expander, user, config, device=device)
        self.expander = expander
        self.settings = config
        self.started_at = datetime.now().astimezone()
        self.result: DailyResult | None = None
        self.logs: list[str] = []
        self._account_hooks_started = False

    async def _log(self, message: str) -> None:
        self.logs.append(message)
        await self.script_info.append_log(message + "\n")

    async def _hook(self, path: Path | None, label: str) -> None:
        if path is not None:
            succeeded = await execute_script_task(path, label)
            await self._log(f"{label}{'完成' if succeeded else '执行失败'}")

    async def _run_attempts(
        self,
        install: OkApInstallation,
        device: DeviceHandle | None,
        game_path: Path | None,
    ) -> str:
        run = self.expander.script_config.run
        try:
            async with asyncio.timeout(run.timeout_minutes * 60):
                for attempt in range(1, run.retries + 2):
                    self.result = None
                    begin_attempt(self, attempt)
                    try:
                        if device is not None and game_path is not None:
                            await self._log("正在启动所选蓝色星原 PC 游戏")
                            await ensure_pc_game(device, game_path)
                        self.result = await install.run_daily(run.timeout_minutes)
                        reason = f"ok-ap 日常执行状态：{self.result.state}"
                    except (RuntimeError, OSError) as error:
                        reason = sanitize_log_message(str(error))
                    await self._log(f"第 {attempt} 次执行：{reason}")
                    if self.result is not None and self.result.state == "完成":
                        return reason
        except TimeoutError:
            self.result = None
            return f"ok-ap 超过 {run.timeout_minutes} 分钟运行时限"
        return reason

    async def _run_account(self, today: date) -> str | None:
        config = self.expander.script_config
        root = config.info.root_path
        if root is None:
            raise ValueError("请选择 ok-ap 安装目录（包含 data 文件夹的目录）")

        settings = self.settings
        used = (
            settings.info.usage_count
            if settings and settings.info.usage_day == today
            else 0
        )
        limit = config.run.daily_limit
        if limit and used >= limit:
            await self.expander.record_user_state(
                self.user_info, status="跳过", reason="已达每日运行上限"
            )
            return

        # Account bindings are deliberately hidden: the batch uses the
        # script-level (L2) device in the opt-in mode. A missing setting must
        # not run hooks, archive configs or consume the daily allowance.
        device = self.expander.device if config.run.manage_pc_game else None
        try:
            game_path = selected_pc_game(device) if config.run.manage_pc_game else None
        except ValueError as error:
            await self.expander.record_user_state(
                self.user_info, status="异常", reason=str(error)
            )
            return

        install = OkApInstallation(root)
        async with INSTALLATION_LOCK:
            install.validate()
            await install.ensure_idle()
            snapshot(install)

        if settings is not None:
            self._account_hooks_started = True
            await self._hook(settings.hooks.before, "账号运行前脚本")
            settings.info.usage_day = today
            settings.info.usage_count = used + 1
            settings.info.proxy_status = f"{today:%m-%d} 已运行 {used + 1} 次"
            await settings.commit()

        await self._log(
            f"启动 ok-ap 原生日常任务。日志：{install.work_dir / 'logs' / 'ok-script.log'}"
        )
        try:
            reason = await self._run_attempts(install, device, game_path)
        except ValueError as error:
            reason = str(error)
        return reason

    async def main_logic(self) -> None:
        today = datetime.now(UTC4).date()
        limit = self.expander.script_config.run.hard_timeout_minutes
        if limit:
            timeout = asyncio.timeout(limit * 60)
            try:
                async with timeout:
                    reason = await self._run_account(today)
            except TimeoutError:
                if not timeout.expired():
                    raise
                self.result = None
                reason = f"账号运行超过 {limit} 分钟总时限，已终止"
                await self._log(reason)
        else:
            reason = await self._run_account(today)

        if reason is None:
            return
        if self.settings is not None and self._account_hooks_started:
            await self._hook(self.settings.hooks.after, "账号运行后脚本")
        if (
            self.settings is not None
            and self.result is not None
            and self.result.state == "完成"
            and self.settings.info.success_day != today
        ):
            self.settings.info.success_day = today
            if self.settings.info.remained_day > 0:
                self.settings.info.remained_day -= 1
            await self.settings.commit()
        await self.expander.record_user_state(
            self.user_info,
            status="完成"
            if self.result is not None and self.result.state == "完成"
            else "异常",
            reason=reason,
        )

    async def finish(self) -> None:
        user = self.user_info
        cancelled = self.cancelled or self.task_info.info.status == "cancelled"
        status = "已取消" if cancelled else user.status
        message = "任务被用户取消" if cancelled else user.info.result
        try:
            await self._report_result(status, message)
        finally:
            # 历史记录和账号结果独立保存，跳过时保留上次实际运行的结果。
            if self.settings is not None and status != "跳过":
                self.settings.info.last_result = message
                await self.settings.commit()

    async def _report_result(self, status: str, message: str) -> None:
        user = self.user_info
        details = ()
        history_details = ()
        if self.result is not None:
            await user.publish_log_analysis(
                nodes=self.result.nodes, close_reason="complete"
            )
            detail_mode = (
                self.settings.notify.push_log_mode
                if self.settings is not None
                else "汇总"
            )
            details = _details(self.result, detail_mode)
            history_details = _details(self.result, "逐条")
        user.set_completion_details(details)
        self.expander.details[user.uid] = details
        history_status = {
            "完成": "success",
            "异常": "error",
            "跳过": "skipped",
            "已取消": "cancelled",
        }.get(status, "error")
        records = [
            HistoryWrite(
                time=self.started_at,
                username=user.name,
                script_name=self.script_info.name,
                status=history_status,
                message=message,
                logs="\n".join((*self.logs, message, *history_details)),
            )
        ]
        if (
            history_status == "error"
            and self.expander.script_config.run.failure_replay_enabled
            and not is_worker()
        ):
            await attach_replay(records[0])
        await self.expander.history.save_user_history(
            records, script=self.script_info, user=user
        )

        if self.settings is not None and status not in ("跳过", "已取消"):
            try:
                await Notify.push_statistics_report(
                    payload=build_script_statistics_payload(
                        title=f"{user.name} 的 ok-ap 自动代理统计",
                        message={
                            "user_info": user.name,
                            "start_time": self.started_at.strftime(_TIME_FORMAT),
                            "end_time": datetime.now().strftime(_TIME_FORMAT),
                            "user_result": "\n".join((message, *details)),
                        },
                        result_label="ok-ap 执行结果",
                    ),
                    user_config=self.settings,
                    task_info=self.task_info,
                )
            except Exception as error:
                logger.warning(f"ok-ap 统计通知提交失败：{error}")


class OkApExpander(UserExpander[OkApConfig]):
    def __init__(
        self,
        script: TaskScriptItem,
        config: OkApConfig,
        *,
        device: DeviceHandle | None = None,
    ) -> None:
        super().__init__(script, config, device=device)
        self.started_at = datetime.now().astimezone()
        self.details = {}

    def can_run_user(self, entry: OkApUserConfig) -> bool:
        return super().can_run_user(entry) and entry.info.remained_day != 0

    async def check(self) -> str | None:
        return None if IS_WINDOWS else "ok-ap 专项需要 Windows"

    def build_worker(
        self,
        user: TaskUserItem,
        config: UserEntry | None,
        *,
        device: DeviceHandle | None = None,
    ) -> OkApWorker:
        if config is not None and not isinstance(config, OkApUserConfig):
            raise ValueError("ok-ap 账号配置类型无效")
        return OkApWorker(self, user, config, device=device)

    async def finish(self) -> None:
        if self.cancelled or self.task_info.info.status == "cancelled":
            return
        users = [
            user
            for user in self.script_info.users.values()
            if user.status in ("完成", "异常", "跳过")
        ]
        if not users:
            return
        rows = [
            "\n".join(
                (f"{user.name}：{user.info.result}", *self.details.get(user.uid, ()))
            )
            for user in users
        ]
        try:
            await Notify.push_proxy_result(
                title=f"{self.script_info.name} 代理结果报告",
                report=TaskResultReport(
                    start_time=self.started_at.strftime(_TIME_FORMAT),
                    end_time=datetime.now().strftime(_TIME_FORMAT),
                    completed_count=sum(user.status == "完成" for user in users),
                    uncompleted_count=sum(user.status == "异常" for user in users),
                    result="\n\n".join(rows),
                ),
                task_info=self.task_info,
            )
        except Exception as error:
            logger.warning(f"ok-ap 代理结果通知提交失败：{error}")
