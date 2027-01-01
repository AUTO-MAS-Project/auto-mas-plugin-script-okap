import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Literal
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from app.config import ConfigCollection, UiVisibility, config_manager
from app.core import Config
from app.core.game_manager import _GameManager
from app.models.config.game import GameEntry
from app.models.task import TaskItem, TaskScriptItem, TaskUserItem
from app.plugin.base.game import GameControl
from app.task.game import acquire_configured_device
from auto_mas_core.utils import ProcessResult
from pydantic import Field

from auto_mas_okap_adapter import PLUGIN, pc_game, runtime
from auto_mas_okap_adapter import expander as workers
from auto_mas_okap_adapter.config import OkApConfig, OkApUserConfig, PcGameBinding


class _PcGame(GameEntry):
    class Info(GameEntry.Info):
        type: Literal["client"] = "client"
        path: Path | None = None

    info: Info = Field(default_factory=Info)


class _PcControl(GameControl):
    async def refresh(self):
        if not self.config.devices:
            from app.models.config.game import GameDeviceEntry

            self.config.devices.add(GameDeviceEntry)
            await self.config.devices.commit()

    async def open(self, device_uid, *, ticket):
        self.check_subscription(device_uid, ticket)
        self.calls.append(("open", self.config.info.path))

    async def close(self, device_uid, *, ticket):
        raise AssertionError("unexpected game close")

    show = hide = minimize = maximize = close


@pytest.mark.asyncio
async def test_default_stays_native_and_accounts_hide_game():
    config = OkApConfig.build()
    await config.activate()
    assert config.run.manage_pc_game is False
    assert config._ui_visibility("game", "game_id") == UiVisibility.HIDE
    user = OkApUserConfig.build()
    await user.activate()
    assert user._ui_visibility("game", "game_id") == UiVisibility.HIDE
    await config.update(OkApConfig.model_validate({"run": {"manage_pc_game": True}}))
    assert config._ui_visibility("game", "game_id") == UiVisibility.SHOW
    assert user._ui_visibility("game", "game_id") == UiVisibility.HIDE
    assert isinstance(config.game, PcGameBinding)


@pytest.mark.asyncio
async def test_scoped_target_validation(tmp_path, monkeypatch):
    target = tmp_path / "AzurPromilia.exe"
    target.touch()
    other = tmp_path / "other" / "AzurPromiliaJP.exe"
    game = _PcGame.build(payload={"info": {"path": target}})
    await game.activate()
    assert pc_game.supports_pc_game(game)
    unrelated = _PcGame.build(payload={"info": {"path": tmp_path / "other.exe"}})
    await unrelated.activate()
    assert not pc_game.supports_pc_game(unrelated)
    from auto_mas_core.host.config import RefField

    ref = next(
        item
        for item in PcGameBinding.model_fields["game_id"].metadata
        if isinstance(item, RefField)
    )
    assert ref.accepts(game) and not ref.accepts(unrelated)
    device = SimpleNamespace(control=SimpleNamespace(config=game))
    assert pc_game.selected_pc_game(device) == target
    with pytest.raises(ValueError, match="PC"):
        pc_game.selected_pc_game(None)
    monkeypatch.setattr(
        pc_game,
        "iter_scoped_process_info",
        lambda attrs, **kw: [
            (SimpleNamespace(pid=123), {"name": other.name, "exe": str(other)})
        ],
    )
    with pytest.raises(RuntimeError, match="客户端"):
        pc_game._selected_pids(target)
    monkeypatch.setattr(
        pc_game,
        "iter_scoped_process_info",
        lambda attrs, **kw: [
            (SimpleNamespace(pid=123), {"name": target.name, "exe": str(target)})
        ],
    )
    assert pc_game._selected_pids(target) == {123}


async def make_dispatch(tmp_path, monkeypatch):
    install = runtime.OkApInstallation(tmp_path / "native")
    install.work_dir.mkdir(parents=True)
    install.python.parent.mkdir()
    install.python.touch()
    (install.work_dir / "main.py").touch()
    monkeypatch.setattr(
        runtime.process, "is_process_stopped", AsyncMock(return_value=True)
    )
    monkeypatch.setattr(workers.Notify, "push_proxy_result", AsyncMock())
    monkeypatch.setattr(workers, "IS_WINDOWS", True)
    task = TaskItem()
    await task.activate()
    sid = task.scripts.add(TaskScriptItem, payload={"info": {"script_id": "okap"}})
    await task.scripts.commit()
    script = task.scripts[sid]
    uid = script.users.add(TaskUserItem, payload={"info": {"user_id": "default"}})
    await script.users.commit()
    return install, task, script, uid


@pytest.mark.asyncio
async def test_real_host_lease_open_before_native_batch_and_release(
    tmp_path, monkeypatch
):
    install, task, script, uid = await make_dispatch(tmp_path, monkeypatch)
    target = tmp_path / "AzurPromilia.exe"
    target.touch()
    games = ConfigCollection.build(_PcGame)
    await games.activate()
    game_id = games.add(_PcGame, payload={"info": {"path": target}})
    await games.commit()
    game = games[game_id]
    control = _GameManager.create_control(config=game, control_class=_PcControl)
    await control.refresh()
    device_uid = next(iter(game.devices.keys()))
    monkeypatch.setitem(config_manager._collections, "games", games)
    monkeypatch.setattr(Config, "GameConfig", games)
    manager = _GameManager()
    monkeypatch.setattr("app.core.GameManager", manager)
    config = OkApConfig.build(
        payload={
            "info": {"root_path": install.root},
            "run": {"manage_pc_game": True},
            "game": {"game_id": str(game_id), "device_id": str(device_uid)},
        }
    )
    await config.activate()
    assert config._ui_visibility("game", "game_id") == UiVisibility.SHOW
    ticket, device = await acquire_configured_device(
        config, subscriber_id=uuid4(), usage="test"
    )
    assert device is not None and ticket is not None
    assert control.device_usage(device_uid) == "test"
    calls = []
    control.calls = calls

    async def native(*args, **kwargs):
        calls.append(("native", args))
        return ProcessResult("", "", 5)

    monkeypatch.setattr(pc_game, "_selected_pids", lambda path: set())
    monkeypatch.setattr(pc_game, "_window_ready", lambda path: True)
    monkeypatch.setattr(runtime.ProcessRunner, "run_process", native)
    close = AsyncMock()
    monkeypatch.setattr(control, "close", close)
    try:
        expander = PLUGIN.decl.expander_class(script, config, device=device)
        expander.history = AsyncMock()
        await expander.run()
        assert [c[0] for c in calls] == ["open", "native"]
        assert calls[0][1] == target
        assert calls[1][1][0] == install.python
        assert script.users[uid].status == "异常"
        assert control.device_usage(device_uid) == "test"
        close.assert_not_awaited()
    finally:
        await manager.unsubscribe(ticket)
    assert control.device_usage(device_uid) is None
    close.assert_not_awaited()


@pytest.mark.asyncio
async def test_managed_missing_binding_does_not_run_native(tmp_path, monkeypatch):
    install, task, script, uid = await make_dispatch(tmp_path, monkeypatch)
    native = AsyncMock()
    monkeypatch.setattr(runtime.ProcessRunner, "run_process", native)
    config = OkApConfig.build(
        payload={"info": {"root_path": install.root}, "run": {"manage_pc_game": True}}
    )
    await config.activate()
    expander = PLUGIN.decl.expander_class(script, config, device=None)
    expander.history = AsyncMock()
    await expander.run()
    native.assert_not_awaited()
    assert script.users[uid].status == "异常"
    assert "请选择蓝色星原 PC 游戏及客户端设备" in script.users[uid].info.result


@pytest.mark.asyncio
async def test_competing_client_refused_before_open(tmp_path, monkeypatch):
    target = tmp_path / "AzurPromilia.exe"
    target.touch()
    game = SimpleNamespace(control=SimpleNamespace(config=None), open=AsyncMock())

    def refused(path):
        raise RuntimeError("存在其他客户端")

    monkeypatch.setattr(pc_game, "_selected_pids", refused)
    with pytest.raises(RuntimeError, match="客户端"):
        await pc_game.ensure_pc_game(game, target)
    game.open.assert_not_awaited()


@pytest.mark.asyncio
async def test_open_without_ready_window_reports_error(tmp_path, monkeypatch):
    target = tmp_path / "AzurPromilia.exe"
    target.touch()
    game = SimpleNamespace(open=AsyncMock())
    monkeypatch.setattr(pc_game, "_selected_pids", lambda path: set())
    monkeypatch.setattr(pc_game, "_window_ready", lambda path: False)
    times = iter([0.0, 61.0])
    monkeypatch.setattr(pc_game, "monotonic", lambda: next(times))
    with pytest.raises(RuntimeError, match="窗口未就绪"):
        await pc_game.ensure_pc_game(game, target)
    game.open.assert_awaited_once()


@pytest.mark.asyncio
async def test_real_binding_options_offer_only_selected_game_type(
    tmp_path, monkeypatch
):
    import httpx
    from app.api import games_router
    from fastapi import FastAPI

    games = ConfigCollection.build([_PcGame, GameEntry])
    scripts = ConfigCollection.build(OkApConfig)
    monkeypatch.setitem(config_manager._collections, "games", games)
    monkeypatch.setattr(Config, "GameConfig", games)
    monkeypatch.setattr(Config, "ScriptConfig", scripts)
    await games.activate()
    target = tmp_path / "AzurPromilia.exe"
    target.touch()
    other = tmp_path / "unrelated.exe"
    other.touch()
    allowed = games.add(_PcGame, payload={"info": {"path": target}})
    games.add(_PcGame, payload={"info": {"path": other}})
    games.add(GameEntry, payload={"info": {"type": "emulator"}})
    await games.commit()
    await scripts.activate()
    sid = scripts.add(OkApConfig)
    await scripts.commit()
    script = scripts[sid]
    uid = script.users.add(OkApUserConfig)
    await script.users.commit()

    app = FastAPI()
    app.include_router(games_router)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        payload = {"scriptId": str(script.uid)}
        result = (await client.post("/api/games/binding/options", json=payload)).json()
        assert result["code"] == 200 and not result["supported"] and not result["data"]
        await script.update(
            OkApConfig.model_validate({"run": {"manage_pc_game": True}})
        )
        result = (await client.post("/api/games/binding/options", json=payload)).json()
        assert result["code"] == 200 and result["supported"]
        assert {str(item["value"]) for item in result["data"]} == {str(allowed)}
        account = (
            await client.post(
                "/api/games/binding/options", json={**payload, "userId": str(uid)}
            )
        ).json()
        assert (
            account["code"] == 200 and not account["supported"] and not account["data"]
        )


@pytest.mark.asyncio
async def test_missing_binding_preserves_daily_allowance_and_hooks(
    tmp_path, monkeypatch
):
    install, task, script, uid = await make_dispatch(tmp_path, monkeypatch)
    config = OkApConfig.build(
        info={"root_path": install.root},
        run={"manage_pc_game": True, "daily_limit": 1},
    )
    await config.activate()
    before, after = tmp_path / "before.cmd", tmp_path / "after.cmd"
    before.touch()
    after.touch()
    account = OkApUserConfig.build(hooks={"before": before, "after": after})
    await account.activate()
    hooks = AsyncMock(return_value=True)
    snapshot = Mock()
    native = AsyncMock(return_value=runtime.DailyResult("完成", ()))
    monkeypatch.setattr(workers, "execute_script_task", hooks)
    monkeypatch.setattr(workers, "snapshot", snapshot)
    monkeypatch.setattr(workers.Notify, "push_statistics_report", AsyncMock())
    monkeypatch.setattr(runtime.OkApInstallation, "run_daily", native)
    expander = PLUGIN.decl.expander_class(script, config, device=None)
    expander.history = AsyncMock()
    await expander.build_worker(script.users[uid], account).run()
    native.assert_not_awaited()
    hooks.assert_not_awaited()
    snapshot.assert_not_called()
    assert account.info.usage_count == 0
    assert expander.history.save_user_history.await_args.args[0][0].status == "error"

    # Correcting the binding the same day can still run the task.
    game_path = tmp_path / "AzurPromilia.exe"
    game_path.touch()
    game = _PcGame.build(payload={"info": {"path": game_path}})
    await game.activate()
    device = SimpleNamespace(control=SimpleNamespace(config=game))
    start = AsyncMock()
    monkeypatch.setattr(workers, "ensure_pc_game", start)
    _, task2, script2, uid2 = await make_dispatch(tmp_path / "second", monkeypatch)
    expander2 = PLUGIN.decl.expander_class(script2, config, device=device)
    expander2.history = AsyncMock()
    await expander2.build_worker(script2.users[uid2], account).run()
    start.assert_awaited_once_with(device, game_path)
    native.assert_awaited_once()
    assert hooks.await_count == 2
    snapshot.assert_called_once()
    assert account.info.usage_count == 1
    assert expander2.history.save_user_history.await_args.args[0][0].status == "success"


@pytest.mark.asyncio
async def test_account_hard_timeout_during_bound_game_wait_keeps_lease(
    tmp_path, monkeypatch
):
    install, task, script, uid = await make_dispatch(tmp_path, monkeypatch)
    target = tmp_path / "AzurPromilia.exe"
    target.touch()
    games = ConfigCollection.build(_PcGame)
    await games.activate()
    game_id = games.add(_PcGame, payload={"info": {"path": target}})
    await games.commit()
    game = games[game_id]
    control = _GameManager.create_control(config=game, control_class=_PcControl)
    await control.refresh()
    device_uid = next(iter(game.devices.keys()))
    monkeypatch.setitem(config_manager._collections, "games", games)
    monkeypatch.setattr(Config, "GameConfig", games)
    manager = _GameManager()
    monkeypatch.setattr("app.core.GameManager", manager)
    config = OkApConfig.build(
        payload={
            "info": {"root_path": install.root},
            "run": {"manage_pc_game": True, "hard_timeout_minutes": 7},
            "game": {"game_id": str(game_id), "device_id": str(device_uid)},
        }
    )
    await config.activate()
    ticket, device = await acquire_configured_device(
        config, subscriber_id=uuid4(), usage="hard timeout"
    )
    assert ticket is not None and device is not None
    control.calls = []
    native = AsyncMock()
    monkeypatch.setattr(runtime.ProcessRunner, "run_process", native)
    monkeypatch.setattr(pc_game, "_selected_pids", lambda path: set())
    monkeypatch.setattr(pc_game, "_window_ready", lambda path: False)
    timer = asyncio.timeout
    deadline = None

    def observed_timeout(seconds):
        nonlocal deadline
        result = timer(seconds)
        if seconds == 420:
            deadline = result
        return result

    monkeypatch.setattr(workers.asyncio, "timeout", observed_timeout)
    original_open = control.open

    async def open_then_expire(*args, **kwargs):
        await original_open(*args, **kwargs)
        assert deadline is not None
        deadline.reschedule(asyncio.get_running_loop().time() + 0.02)

    monkeypatch.setattr(control, "open", open_then_expire)
    close = AsyncMock()
    monkeypatch.setattr(control, "close", close)
    try:
        expander = PLUGIN.decl.expander_class(script, config, device=device)
        expander.history = AsyncMock()
        await asyncio.wait_for(expander.run(), 2)
        assert script.users[uid].status == "异常"
        assert "7 分钟总时限" in script.users[uid].info.result
        assert control.calls == [("open", target)]
        native.assert_not_awaited()
        close.assert_not_awaited()
        # The outer L2 owner, not the worker, is responsible for the lease.
        assert control.device_usage(device_uid) == "hard timeout"
        expander.history.save_user_history.assert_awaited_once()
    finally:
        await manager.unsubscribe(ticket)
    assert control.device_usage(device_uid) is None
    close.assert_not_awaited()
