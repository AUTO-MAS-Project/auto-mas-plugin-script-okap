import asyncio
from unittest.mock import AsyncMock

import pytest
from app.models.task import TaskItem, TaskScriptItem, TaskUserItem
from app.task.run_flow import observe_run

from auto_mas_okap_adapter import expander as workers
from auto_mas_okap_adapter.config import OkApConfig, OkApUserConfig
from auto_mas_okap_adapter.runtime import DailyResult, OkApInstallation


async def build(tmp_path, monkeypatch, retries):
    install = OkApInstallation(tmp_path / "ok-ap")
    install.work_dir.mkdir(parents=True)
    (install.work_dir / "main.py").touch()
    install.python.parent.mkdir()
    install.python.touch()
    monkeypatch.setattr(workers.OkApInstallation, "ensure_idle", AsyncMock())
    monkeypatch.setattr(workers, "snapshot", lambda install: None)
    monkeypatch.setattr(workers.Notify, "push_statistics_report", AsyncMock())
    config = OkApConfig.build(
        info={"root_path": install.root}, run={"retries": retries}
    )
    account = OkApUserConfig.build()
    await config.activate()
    await account.activate()
    task = TaskItem()
    await task.activate()
    sid = task.scripts.add(TaskScriptItem, payload={"info": {"name": "ok-ap"}})
    await task.scripts.commit()
    script = task.scripts[sid]
    uid = script.users.add(
        TaskUserItem, payload={"info": {"user_id": "default", "name": "synthetic"}}
    )
    await script.users.commit()
    user = script.users[uid]
    expander = workers.OkApExpander(script, config)
    expander.history = AsyncMock()
    return expander.build_worker(user, account), expander


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("retries", "states", "status", "expected"),
    [
        (2, ["\u5b8c\u6210"], "success", ["attempt1", "launch1"]),
        (
            2,
            ["\u4efb\u52a1\u5931\u8d25", "\u5b8c\u6210"],
            "success",
            ["attempt1", "launch1", "retry2", "attempt2", "launch2"],
        ),
        (
            1,
            [RuntimeError("native failure"), "\u4efb\u52a1\u5931\u8d25"],
            "error",
            ["attempt1", "launch1", "retry2", "attempt2", "launch2"],
        ),
        (0, ["\u4efb\u52a1\u5931\u8d25"], "error", ["attempt1", "launch1"]),
    ],
)
async def test_retry_events_follow_actual_attempts(
    tmp_path, monkeypatch, retries, states, status, expected
):
    worker, expander = await build(tmp_path, monkeypatch, retries)
    timeline = []
    calls = 0

    async def launch(_inst, _timeout):
        nonlocal calls
        calls += 1
        timeline.append(f"launch{calls}")
        value = states[calls - 1]
        if isinstance(value, Exception):
            raise value
        return DailyResult(value, ())

    def observer(owner, event):
        if event.stage in ("attempt", "retry"):
            assert owner is worker
            timeline.append(f"{event.stage}{event.attempt}")

    monkeypatch.setattr(OkApInstallation, "run_daily", launch)
    with observe_run(observer):
        await worker.run()
    assert calls == len(states)
    assert expander.history.save_user_history.await_count == 1
    assert expander.history.save_user_history.await_args.args[0][0].status == status
    assert timeline == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel_at", [1, 2])
async def test_cancel_does_not_create_an_extra_retry(tmp_path, monkeypatch, cancel_at):
    worker, expander = await build(tmp_path, monkeypatch, retries=2)
    reached = asyncio.Event()
    timeline = []
    calls = 0

    async def launch(_inst, _timeout):
        nonlocal calls
        calls += 1
        timeline.append(f"launch{calls}")
        if calls < cancel_at:
            return DailyResult("\u4efb\u52a1\u5931\u8d25", ())
        reached.set()
        await asyncio.Event().wait()

    def observer(owner, event):
        if event.stage in ("attempt", "retry"):
            assert owner is worker
            timeline.append(f"{event.stage}{event.attempt}")

    monkeypatch.setattr(OkApInstallation, "run_daily", launch)
    with observe_run(observer):
        task = asyncio.create_task(worker.run())
        await asyncio.wait_for(reached.wait(), timeout=5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert calls == cancel_at
    assert expander.history.save_user_history.await_count == 1
    assert (
        expander.history.save_user_history.await_args.args[0][0].status == "cancelled"
    )
    assert timeline == (
        ["attempt1", "launch1"]
        if cancel_at == 1
        else ["attempt1", "launch1", "retry2", "attempt2", "launch2"]
    )
