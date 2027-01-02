import asyncio
from datetime import date, datetime
from unittest.mock import AsyncMock

import pytest
from app.models.task import TaskItem, TaskScriptItem, TaskUserItem
from auto_mas_core import config_manager
from auto_mas_core.host.utils import UTC4

from auto_mas_okap_adapter import expander as workers
from auto_mas_okap_adapter.config import OkApConfig, OkApUserConfig
from auto_mas_okap_adapter.runtime import DailyResult, OkApInstallation


@pytest.mark.asyncio
async def test_account_lifetime_and_notes_hints():
    user = OkApUserConfig.build()
    await user.activate()
    assert user.info.remained_day == -1
    user.info.remained_day = 3
    user.info.notes = "fixture"
    await user.commit()
    api = user.model_dump(mode="json", context={"audience": "api"})
    hints = {item["field"]: item for item in api["ui"]["hints"]["info"]}
    assert hints["remained_day"]["editable"]
    assert hints["notes"]["editable"]
    assert {"text": "剩余天数：3天", "color": "orange"} in api["info"]["tags"]
    assert {"text": "备注：fixture", "color": "pink"} in api["info"]["tags"]
    for days, color in (
        (-1, "gold"),
        (0, "red"),
        (7, "yellow"),
        (30, "blue"),
        (31, "green"),
    ):
        user.info.remained_day = days
        user.info.notes = "  " + "a" * 20
        await user.commit()
        tags = user.model_dump(mode="json", context={"audience": "api"})["info"]["tags"]
        label = "剩余天数：无期限" if days < 0 else f"剩余天数：{days}天"
        assert {"text": label, "color": color} in tags
        assert {"text": "备注：  " + "a" * 18 + "...", "color": "pink"} in tags


@pytest.mark.asyncio
async def test_success_days_real_dispatch_and_reloaded_configuration(
    tmp_path, monkeypatch
):
    install = OkApInstallation(tmp_path / "native")
    install.work_dir.mkdir(parents=True)
    (install.work_dir / "main.py").touch()
    install.python.parent.mkdir()
    install.python.touch()
    monkeypatch.setattr(OkApInstallation, "ensure_idle", AsyncMock())
    monkeypatch.setattr(workers, "snapshot", lambda _: None)
    monkeypatch.setattr(workers, "IS_WINDOWS", True)
    monkeypatch.setattr(workers.Notify, "push_statistics_report", AsyncMock())
    monkeypatch.setattr(workers.Notify, "push_proxy_result", AsyncMock())
    now = datetime(2026, 12, 29, 12, tzinfo=UTC4)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz)

    monkeypatch.setattr(workers, "datetime", Clock)
    native = AsyncMock()
    monkeypatch.setattr(OkApInstallation, "run_daily", native)
    after = tmp_path / "after.cmd"
    after.touch()
    hooks = AsyncMock(return_value=True)
    monkeypatch.setattr(workers, "execute_script_task", hooks)
    path = tmp_path / "script.yaml"
    config = OkApConfig.build(
        file=path, info={"root_path": install.root}, run={"hard_timeout_minutes": 7}
    )
    await config.activate()
    account_id = config.users.add(
        OkApUserConfig,
        payload={
            "info": {"remained_day": 2, "notes": "fixture"},
            "hooks": {"after": after},
        },
    )
    other_id = config.users.add(OkApUserConfig)
    await config.users.commit()
    await config_manager.flush()

    async def dispatch(state):
        task = TaskItem()
        await task.activate()
        sid = task.scripts.add(TaskScriptItem, payload={"info": {"name": "ok-ap"}})
        await task.scripts.commit()
        script = task.scripts[sid]
        uid = script.users.add(
            TaskUserItem,
            payload={"info": {"name": "fixture", "user_id": str(account_id)}},
        )
        await script.users.commit()
        native.return_value = DailyResult(state, ())
        expander = workers.OkApExpander(script, config)
        expander.history = AsyncMock()
        await expander.run()
        return script.users[uid].status

    # Real host dispatch times out in the native phase, not in a fixture setup.
    original_timeout = asyncio.timeout
    deadline = None

    def observe_timeout(seconds):
        nonlocal deadline
        result = original_timeout(seconds)
        if seconds == 420:
            deadline = result
        return result

    async def timed_out_native(*args):
        assert deadline is not None
        deadline.reschedule(asyncio.get_running_loop().time() + 0.02)
        await asyncio.Event().wait()

    with monkeypatch.context() as patch:
        patch.setattr(workers.asyncio, "timeout", observe_timeout)
        native.side_effect = timed_out_native
        assert await dispatch("完成") == "异常"
        native.side_effect = None
    await config_manager.flush()
    config_manager.unregister_root(config)
    config = OkApConfig.build(file=path)
    await config.activate()
    assert config.users[account_id].info.remained_day == 2
    assert config.users[account_id].info.success_day is None
    assert config.users[account_id].info.usage_count == 1

    assert await dispatch("部分失败") == "异常"
    assert config.users[account_id].info.remained_day == 2
    native.side_effect = asyncio.CancelledError
    with pytest.raises(asyncio.CancelledError):
        await dispatch("完成")
    native.side_effect = None
    assert config.users[account_id].info.remained_day == 2
    assert config.users[account_id].info.success_day is None
    assert await dispatch("完成") == "完成"
    assert config.users[account_id].info.remained_day == 1
    assert await dispatch("完成") == "完成"
    assert config.users[account_id].info.remained_day == 1
    await config_manager.flush()
    config_manager.unregister_root(config)
    config = OkApConfig.build(file=path)
    await config.activate()
    assert config.users[account_id].info.remained_day == 1
    assert config.users[account_id].info.success_day == date(2026, 12, 29)
    assert config.users[account_id].info.notes == "fixture"
    now = datetime(2026, 12, 30, 12, tzinfo=UTC4)
    assert await dispatch("完成") == "完成"
    assert config.users[account_id].info.remained_day == 0
    calls = native.await_count
    hook_calls = hooks.await_count
    assert await dispatch("完成") == "跳过"
    assert native.await_count == calls
    assert hooks.await_count == hook_calls
    assert config.users[other_id].info.remained_day == -1
    assert config.users[other_id].info.success_day is None
    await config_manager.flush()
    config_manager.unregister_root(config)


@pytest.mark.asyncio
async def test_today_run_tag_follows_utc4_day_without_changing_history(monkeypatch):
    from auto_mas_okap_adapter import config as settings

    now = datetime(2027, 1, 1, 23, 59, tzinfo=UTC4)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz)

    monkeypatch.setattr(settings, "datetime", Clock, raising=False)
    user = OkApUserConfig.build()
    await user.activate()

    def tags():
        return user.model_dump(mode="json", context={"audience": "api"})["info"]["tags"]

    assert tags()[0] == {"text": "日常：未运行", "color": "orange"}
    user.info.usage_day = now.date()
    user.info.usage_count = 2
    user.info.proxy_status = "01-01 已运行 2 次"
    user.info.last_result = "上次运行失败"
    await user.commit()
    assert tags()[0] == {"text": "日常：已运行2次", "color": "blue"}
    assert len(tags()) == 3
    before = user.model_dump(mode="json", context={"audience": "persist"})
    now = datetime(2027, 1, 2, 0, 0, tzinfo=UTC4)
    assert tags()[0] == {"text": "日常：未运行", "color": "orange"}
    assert user.model_dump(mode="json", context={"audience": "persist"}) == before
    user.info.usage_day = now.date()
    user.info.usage_count = 0
    await user.commit()
    assert tags()[0] == {"text": "日常：未运行", "color": "orange"}
