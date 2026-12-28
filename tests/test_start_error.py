from datetime import datetime
from unittest.mock import AsyncMock, Mock

import pytest
from app.models.task import TaskItem, TaskScriptItem, TaskUserItem
from auto_mas_core.utils import ProcessResult

from auto_mas_okap_adapter import PLUGIN, runtime
from auto_mas_okap_adapter.config import OkApConfig

START_ERROR = (
    "2026-12-28 03:02:27,769 ERROR MainThread ok:start error "
    "Traceback (most recent call last):\n"
    "RuntimeError: Start task failed: 一键日常\n"
)
HINT = "当前托管进程未以管理员权限运行"


@pytest.fixture
def installation(tmp_path, monkeypatch):
    install = runtime.OkApInstallation(tmp_path / "ok-ap")
    install.work_dir.mkdir(parents=True)
    (install.work_dir / "main.py").touch()
    install.python.parent.mkdir()
    install.python.touch()
    monkeypatch.setattr(
        runtime.process, "is_process_stopped", AsyncMock(return_value=True)
    )
    return install


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("output", "returncode", "admin", "hint"),
    [
        (START_ERROR, 1, False, True),
        (START_ERROR, 1, True, False),
        ("", 1, False, False),
        ("2026-12-28 03:02:27,769 ERROR MainThread DailyTask:失败", 2, False, False),
    ],
)
async def test_startup_hint_requires_native_start_error_and_actual_nonadmin(
    installation, monkeypatch, output, returncode, admin, hint
):
    probe = Mock(return_value=admin)
    monkeypatch.setattr(runtime, "is_admin", probe, raising=False)
    runner = AsyncMock(return_value=ProcessResult(output, "", returncode))
    monkeypatch.setattr(runtime.ProcessRunner, "run_process", runner)

    with pytest.raises(RuntimeError) as error:
        await installation.run_daily(2)

    message = str(error.value)
    assert f"ok-ap CLI 退出码 {returncode}" in message
    assert "原生日志" in message
    assert (HINT in message) is hint
    if hint:
        assert "若游戏尚未启动" in message
        assert "同一桌面" in message
    if not output.startswith(START_ERROR):
        probe.assert_not_called()
    runner.assert_awaited_once()
    assert runner.await_args.args == (
        installation.python,
        "-s",
        "main.py",
        "--headless",
        "--task",
        "DailyTask",
    )
    assert runner.await_args.kwargs["if_merge_std"] is True


@pytest.mark.asyncio
async def test_nonadmin_connected_game_success_is_not_rejected(
    installation, monkeypatch
):
    probe = Mock(return_value=False)
    monkeypatch.setattr(runtime, "is_admin", probe, raising=False)

    async def run_cli(*args, **options):
        report = installation.work_dir / "user_data" / "reports" / "daily.txt"
        report.parent.mkdir(parents=True)
        report.write_text(
            "日常执行情况汇总\n===\n执行状态: 完成\n\n成功任务:\n  惰性任务\n",
            encoding="utf-8",
        )
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S,000")
        return ProcessResult(
            f"{now} INFO TaskExecutor DailyTask:日常执行情况汇总已创建（未打开）: "
            f"{report.relative_to(installation.work_dir)}\n",
            "",
            0,
        )

    monkeypatch.setattr(runtime.ProcessRunner, "run_process", run_cli)
    result = await installation.run_daily(2)
    assert result.state == "完成"
    assert result.nodes[0].text == "惰性任务"
    probe.assert_not_called()


@pytest.mark.asyncio
async def test_nonadmin_start_failure_reaches_host_account_log_and_history(
    installation, monkeypatch
):
    monkeypatch.setattr(runtime, "is_admin", Mock(return_value=False), raising=False)
    monkeypatch.setattr(
        runtime.ProcessRunner,
        "run_process",
        AsyncMock(return_value=ProcessResult(START_ERROR, "", 1)),
    )
    task = TaskItem()
    await task.activate()
    sid = task.scripts.add(TaskScriptItem, payload={"info": {"script_id": "okap"}})
    await task.scripts.commit()
    script = task.scripts[sid]
    uid = script.users.add(TaskUserItem, payload={"info": {"user_id": "default"}})
    await script.users.commit()
    config = OkApConfig.build(info={"root_path": installation.root})
    await config.activate()
    expander = PLUGIN.decl.expander_class(script, config)
    expander.history = AsyncMock()
    worker = expander.build_worker(script.users[uid], None)

    await worker.run()

    assert worker.error is None
    assert script.users[uid].status == "异常"
    assert HINT in script.users[uid].info.result
    assert HINT in script.log
    logged = expander.history.save_user_history.await_args.args[0][0]
    assert logged.status == "error"
    assert HINT in logged.message
    assert HINT in logged.logs
