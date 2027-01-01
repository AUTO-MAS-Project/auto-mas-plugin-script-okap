import asyncio
from datetime import datetime
from unittest.mock import AsyncMock

import pytest
from app.models.task import TaskItem, TaskScriptItem, TaskUserItem
from auto_mas_core.host.utils import UTC4
from pydantic import ValidationError

from auto_mas_okap_adapter import expander as workers
from auto_mas_okap_adapter.config import OkApConfig, OkApUserConfig
from auto_mas_okap_adapter.runtime import DailyResult, OkApInstallation


async def make_worker(
    tmp_path, monkeypatch, *, hard_limit=7, after_only=False, quota_skip=False
):
    install = OkApInstallation(tmp_path / "native")
    install.work_dir.mkdir(parents=True)
    install.python.parent.mkdir()
    install.python.touch()
    (install.work_dir / "main.py").touch()
    monkeypatch.setattr(OkApInstallation, "ensure_idle", AsyncMock())
    monkeypatch.setattr(workers, "snapshot", lambda _: None)
    stats = AsyncMock()
    summary = AsyncMock()
    monkeypatch.setattr(workers.Notify, "push_statistics_report", stats)
    monkeypatch.setattr(workers.Notify, "push_proxy_result", summary)
    native = AsyncMock(return_value=DailyResult("完成", ()))
    monkeypatch.setattr(OkApInstallation, "run_daily", native)
    before = tmp_path / "before.cmd"
    before.touch()
    after = tmp_path / "after.cmd"
    after.touch()
    account = OkApUserConfig.build(
        info={"usage_day": datetime.now(UTC4).date(), "usage_count": 1}
        if quota_skip
        else {},
        hooks={"before": None if after_only else before, "after": after},
    )
    await account.activate()
    config = OkApConfig.build(
        info={"root_path": install.root},
        run={
            "hard_timeout_minutes": hard_limit,
            "timeout_minutes": 11,
            "retries": 2,
            "daily_limit": int(quota_skip),
        },
    )
    await config.activate()
    task = TaskItem()
    await task.activate()
    sid = task.scripts.add(TaskScriptItem, payload={"info": {"name": "ok-ap"}})
    await task.scripts.commit()
    script = task.scripts[sid]
    uid = script.users.add(TaskUserItem, payload={"info": {"user_id": "default"}})
    await script.users.commit()
    expander = workers.OkApExpander(script, config)
    expander.history = AsyncMock()
    worker = expander.build_worker(script.users[uid], account)
    return expander, worker, account, native, stats, summary


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["prepare", "before", "native"])
async def test_opt_in_hard_timeout_covers_active_wait_and_finalizes_once(
    tmp_path, monkeypatch, phase
):
    expander, worker, account, native, stats, summary = await make_worker(
        tmp_path, monkeypatch
    )
    entered = []
    timer = asyncio.timeout

    def scaled_timeout(seconds):
        return timer(0.02 if seconds == 420 else seconds)

    monkeypatch.setattr(workers.asyncio, "timeout", scaled_timeout)

    async def blocked():
        try:
            await asyncio.Event().wait()
        finally:
            entered.append("active-cancelled")

    async def prepare(_install):
        if phase == "prepare":
            await blocked()

    async def hook(path, _label):
        entered.append(path.name)
        if path.name == "before.cmd" and phase == "before":
            await blocked()
        if path.name == "after.cmd":
            # Finalization is deliberately outside the total active deadline.
            await asyncio.sleep(0.04)
            entered.append("after-finished")
        return True

    async def run_native(*args):
        entered.append("native")
        if phase == "native":
            await blocked()
        return DailyResult("完成", ())

    monkeypatch.setattr(OkApInstallation, "ensure_idle", prepare)
    monkeypatch.setattr(workers, "execute_script_task", hook)
    native.side_effect = run_native
    await asyncio.wait_for(worker.run(), 2)
    await expander.finish()

    assert worker.user_info.status == "异常"
    assert "7 分钟" in worker.user_info.info.result
    assert worker.result is None
    assert "active-cancelled" in entered
    assert entered.count("after-finished") == int(phase != "prepare")
    assert native.await_count == int(phase == "native")
    assert account.info.usage_count == int(phase == "native")
    record = expander.history.save_user_history.await_args.args[0][0]
    assert record.status == "error" and "7 分钟" in record.message
    expander.history.save_user_history.assert_awaited_once()
    stats.assert_awaited_once()
    summary.assert_awaited_once()


@pytest.mark.asyncio
async def test_inner_timeout_not_mislabeled_as_hard_deadline(tmp_path, monkeypatch):
    _, worker, _, _, _, _ = await make_worker(tmp_path, monkeypatch)
    monkeypatch.setattr(
        OkApInstallation, "ensure_idle", AsyncMock(side_effect=TimeoutError("inner"))
    )
    with pytest.raises(TimeoutError, match="inner"):
        await worker.main_logic()


@pytest.mark.asyncio
@pytest.mark.parametrize("hard_limit", [0, 7])
async def test_manual_cancel_and_disabled_hard_limit_keep_original_behavior(
    tmp_path, monkeypatch, hard_limit
):
    expander, worker, _, native, stats, _ = await make_worker(
        tmp_path, monkeypatch, hard_limit=hard_limit
    )
    assert expander.script_config.run.hard_timeout_minutes == hard_limit
    entered = asyncio.Event()
    hooks = AsyncMock(return_value=True)

    async def wait_native(*args):
        entered.set()
        await asyncio.Event().wait()

    native.side_effect = wait_native
    monkeypatch.setattr(workers, "execute_script_task", hooks)
    running = asyncio.create_task(worker.run())
    await asyncio.wait_for(entered.wait(), 1)
    running.cancel()
    with pytest.raises(asyncio.CancelledError):
        await running
    assert hooks.await_count == 1
    expander.history.save_user_history.assert_awaited_once()
    assert (
        expander.history.save_user_history.await_args.args[0][0].status == "cancelled"
    )
    stats.assert_not_awaited()


@pytest.mark.asyncio
async def test_attempt_budget_keeps_original_label_and_post_hook(tmp_path, monkeypatch):
    expander, worker, _, native, stats, summary = await make_worker(
        tmp_path, monkeypatch
    )
    timer = asyncio.timeout

    def scaled_timeout(seconds):
        return timer(0.02 if seconds == 660 else seconds)

    monkeypatch.setattr(workers.asyncio, "timeout", scaled_timeout)
    hooks = AsyncMock(return_value=True)
    monkeypatch.setattr(workers, "execute_script_task", hooks)

    async def wait_native(*args):
        await asyncio.Event().wait()

    native.side_effect = wait_native
    await asyncio.wait_for(worker.run(), 2)
    await expander.finish()
    assert worker.user_info.status == "异常"
    assert "11 分钟运行时限" in worker.user_info.info.result
    assert "总时限" not in worker.user_info.info.result
    assert native.await_count == 1
    assert hooks.await_count == 2
    expander.history.save_user_history.assert_awaited_once()
    stats.assert_awaited_once()
    summary.assert_awaited_once()


@pytest.mark.asyncio
async def test_default_hard_limit_is_disabled_and_editable():
    config = OkApConfig.build()
    await config.activate()
    assert config.run.hard_timeout_minutes == 0
    hints = config.model_dump(context={"audience": "api"})["ui"]["hints"]["run"]
    field = next(item for item in hints if item["field"] == "hard_timeout_minutes")
    assert field["editable"]
    assert field["min"] == 0 and field["max"] == 9999
    assert (
        OkApConfig.Run.model_validate(
            {"hard_timeout_minutes": 9999}
        ).hard_timeout_minutes
        == 9999
    )
    assert (
        OkApConfig.Run.model_validate(
            {"hard_timeout_minutes": 120}
        ).hard_timeout_minutes
        == 120
    )
    with pytest.raises(ValidationError):
        OkApConfig.Run.model_validate({"hard_timeout_minutes": 10000})
    with pytest.raises(ValidationError):
        OkApConfig.Run.model_validate({"timeout_minutes": 1441})


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["success", "hard_timeout", "quota_skip"])
async def test_after_only_hook_runs_once_for_entered_account(
    tmp_path, monkeypatch, outcome
):
    expander, worker, account, native, _, _ = await make_worker(
        tmp_path, monkeypatch, after_only=True, quota_skip=outcome == "quota_skip"
    )
    assert account.hooks.before is None
    timeline = []

    async def after(path, _label):
        timeline.append(path.name)
        # Even when the active deadline expires, continue the configured hook.
        await asyncio.sleep(0.04)
        timeline.append("after-finished")
        return True

    monkeypatch.setattr(workers, "execute_script_task", after)
    if outcome == "hard_timeout":
        original_timeout = asyncio.timeout
        deadline = None

        def observe_timeout(seconds):
            nonlocal deadline
            current = original_timeout(seconds)
            if seconds == 420:
                deadline = current
            return current

        async def blocked(*args):
            assert deadline is not None
            deadline.reschedule(asyncio.get_running_loop().time() + 0.02)
            await asyncio.Event().wait()

        monkeypatch.setattr(workers.asyncio, "timeout", observe_timeout)
        native.side_effect = blocked
    await asyncio.wait_for(worker.run(), 2)
    expected = {"success": "完成", "hard_timeout": "异常", "quota_skip": "跳过"}
    assert worker.user_info.status == expected[outcome]
    assert timeline == (
        [] if outcome == "quota_skip" else ["after.cmd", "after-finished"]
    )
    assert native.await_count == int(outcome != "quota_skip")
    expander.history.save_user_history.assert_awaited_once()
