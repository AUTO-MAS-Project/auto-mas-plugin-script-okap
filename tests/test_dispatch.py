"""Exercise host dispatch rather than calling the plugin's L4 worker in isolation."""

from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from app.models.task import TaskItem, TaskScriptItem, TaskUserItem
from auto_mas_core.utils import ProcessResult

from auto_mas_okap_adapter import PLUGIN, runtime
from auto_mas_okap_adapter import expander as workers
from auto_mas_okap_adapter.config import OkApConfig


@pytest.mark.asyncio
async def test_host_dispatch_passes_device_and_records_native_failure(
    tmp_path, monkeypatch
):
    # The project's real entry points accept device= even when game binding is absent.
    # The native executables here are empty markers; the runner is replaced before dispatch.
    install = runtime.OkApInstallation(tmp_path / "native")
    install.work_dir.mkdir(parents=True)
    install.python.parent.mkdir()
    install.python.touch()
    (install.work_dir / "main.py").touch()
    stopped = AsyncMock(return_value=True)
    run = AsyncMock(return_value=ProcessResult("", "", 5))
    notify = AsyncMock()
    monkeypatch.setattr(runtime.process, "is_process_stopped", stopped)
    monkeypatch.setattr(runtime.ProcessRunner, "run_process", run)
    monkeypatch.setattr(workers.Notify, "push_proxy_result", notify)
    # The CI fixture substitutes a fake Windows CLI on all test platforms.
    monkeypatch.setattr(workers, "IS_WINDOWS", True)

    task = TaskItem()
    await task.activate()
    sid = task.scripts.add(TaskScriptItem, payload={"info": {"script_id": "okap"}})
    await task.scripts.commit()
    script = task.scripts[sid]
    uid = script.users.add(TaskUserItem, payload={"info": {"user_id": "default"}})
    await script.users.commit()
    config = OkApConfig.build(info={"root_path": install.root})
    await config.activate()
    assert config.info.root_path == install.root
    expander = PLUGIN.decl.expander_class(script, config, device=None)
    expander.history = AsyncMock()

    # This invokes the exact UserExpander.dispatch_users -> build_worker(..., device=...) call.
    await expander.run()

    assert expander.error is None
    run.assert_awaited_once()
    assert run.await_args.args == (
        install.python,
        "-s",
        "main.py",
        "--headless",
        "--task",
        "DailyTask",
    )
    assert run.await_args.kwargs["kill_tree_on_cancel"] is True
    assert stopped.await_count > 0
    assert all(call.kwargs["all_sessions"] for call in stopped.await_args_list)
    assert script.users[uid].status == "异常"
    record = expander.history.save_user_history.await_args.args[0][0]
    assert record.status == "error"
    assert "退出码 5" in record.message
    notify.assert_awaited_once()


def test_rejects_report_directory_redirected_outside_the_native_workspace(tmp_path):
    install = runtime.OkApInstallation(tmp_path / "native")
    reports = install.work_dir / "user_data" / "reports"
    reports.parent.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    try:
        reports.symlink_to(outside, target_is_directory=True)
    except OSError as exc:
        if getattr(exc, "winerror", None) != 1314:
            pytest.skip(f"directory symlinks are not available on this platform: {exc}")
        # Windows without developer mode still supports directory junctions.
        import _winapi

        _winapi.CreateJunction(str(outside), str(reports))
    # No external file has to exist (and none may be opened) to reject this location.
    summary = "2026-12-07 03:02:27,769 INFO TaskExecutor DailyTask:日常执行情况汇总已创建（未打开）: "
    with pytest.raises(RuntimeError, match="汇总路径无效"):
        install._read_summary(
            summary + str(Path("user_data/reports/test.txt")), started=0
        )
