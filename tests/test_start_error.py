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


DISCONNECTED_START_ERROR = (
    "2026-12-31 19:23:37,052 INFO MainThread start_controller:start_device: "
    "{'device': 'windows', 'connected': False, 'full_path': ''}\n"
    "2026-12-31 19:23:37,053 ERROR MainThread ok:start error "
    "Traceback (most recent call last):\n"
    "RuntimeError: Start task failed: 一键日常\n"
)
WINDOW_HINT = "请先在同一桌面正常启动游戏"


@pytest.mark.asyncio
@pytest.mark.parametrize("admin", [False, True])
async def test_zero_exit_native_start_error_has_accurate_hint(
    installation, monkeypatch, admin
):
    probe = Mock(return_value=admin)
    monkeypatch.setattr(runtime, "is_admin", probe)
    runner = AsyncMock(return_value=ProcessResult(DISCONNECTED_START_ERROR, "", 0))
    monkeypatch.setattr(runtime.ProcessRunner, "run_process", runner)

    with pytest.raises(RuntimeError) as error:
        await installation.run_daily(2)

    message = str(error.value)
    assert "未能启动日常任务" in message
    assert "原生日志" in message
    assert WINDOW_HINT in message
    assert "确认可被 ok-ap 识别" in message
    assert (HINT in message) is not admin
    assert "由 ok-ap 启动游戏时需要管理员权限" not in message
    if not admin:
        assert "若游戏尚未启动" in message
    probe.assert_called_once()
    runner.assert_awaited_once()


@pytest.mark.asyncio
async def test_zero_exit_unrelated_missing_summary_is_not_startup_error(
    installation, monkeypatch
):
    probe = Mock(return_value=False)
    monkeypatch.setattr(runtime, "is_admin", probe)
    monkeypatch.setattr(
        runtime.ProcessRunner,
        "run_process",
        AsyncMock(return_value=ProcessResult("unrelated native output", "", 0)),
    )

    with pytest.raises(RuntimeError) as error:
        await installation.run_daily(2)
    assert "生成汇总文件" in str(error.value)
    assert HINT not in str(error.value)
    assert WINDOW_HINT not in str(error.value)
    probe.assert_not_called()


@pytest.mark.asyncio
async def test_zero_exit_valid_summary_still_wins_over_start_error_marker(
    installation, monkeypatch
):
    probe = Mock(return_value=False)
    monkeypatch.setattr(runtime, "is_admin", probe)

    async def run_cli(*args, **options):
        report = installation.work_dir / "user_data" / "reports" / "daily.txt"
        report.parent.mkdir(parents=True)
        report.write_text(
            "日常执行情况汇总\n===\n执行状态: 完成\n\n成功任务:\n  示例任务\n",
            encoding="utf-8",
        )
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S,000")
        output = (
            DISCONNECTED_START_ERROR
            + f"{now} INFO TaskExecutor DailyTask:日常执行情况汇总已创建（未打开）: "
            + f"{report.relative_to(installation.work_dir)}\n"
        )
        return ProcessResult(output, "", 0)

    monkeypatch.setattr(runtime.ProcessRunner, "run_process", run_cli)
    result = await installation.run_daily(2)
    assert result.state == "完成"
    assert result.nodes[0].text == "示例任务"
    probe.assert_not_called()


@pytest.mark.asyncio
async def test_zero_exit_native_start_error_reaches_account_history(
    installation, monkeypatch
):
    monkeypatch.setattr(runtime, "is_admin", Mock(return_value=True))
    monkeypatch.setattr(
        runtime.ProcessRunner,
        "run_process",
        AsyncMock(return_value=ProcessResult(DISCONNECTED_START_ERROR, "", 0)),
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
    assert WINDOW_HINT in script.users[uid].info.result
    assert WINDOW_HINT in script.log
    logged = expander.history.save_user_history.await_args.args[0][0]
    assert logged.status == "error"
    assert WINDOW_HINT in logged.message and WINDOW_HINT in logged.logs
    assert HINT not in logged.message
