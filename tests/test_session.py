import sys
from importlib import import_module

import pytest
from auto_mas_core import UiVisibility, UserConfigMode
from auto_mas_core.adapters.script import ExecutionSessionCheckContext
from auto_mas_core.execution_session import ExecutionSessionSpec

from auto_mas_okap_adapter.config import OkApConfig, OkApUserConfig


@pytest.mark.asyncio
async def test_execution_session_capability(tmp_path, monkeypatch):
    # Discovery may reload the package; exercise the currently loaded declaration.
    plugin = import_module("auto_mas_okap_adapter.plugin")
    monkeypatch.setattr(sys, "platform", "win32")
    config = plugin.OkApConfig.build(info={"root_path": tmp_path})

    def context(ref):
        return ExecutionSessionCheckContext(ExecutionSessionSpec.resolve(ref))

    async def reason(ref, cfg=config):
        return await plugin.OkApAdapterPlugin.decl.execution_session_reason(
            cfg, context(ref)
        )

    monkeypatch.setattr(plugin, "is_admin", lambda: False)
    assert await reason("main") is None
    assert await reason("child_session") == "unsupported_config"
    monkeypatch.setattr(plugin, "is_admin", lambda: True)
    assert await reason("child_session") is None
    assert (
        await reason("child_session", plugin.OkApConfig.build()) == "unsupported_config"
    )
    assert await reason("local_user:different") == "unsupported_config"
    monkeypatch.setattr(sys, "platform", "linux")
    assert await reason("child_session") == "unsupported_config"


@pytest.mark.asyncio
async def test_game_targets_are_not_offered_for_native_accounts():
    for cfg in (OkApConfig.build(), OkApUserConfig.build()):
        await cfg.activate()
        assert cfg.game.game_id == "-"
        assert any(
            getattr(tag, "visibility", None) == UiVisibility.HIDE
            for tag in type(cfg).model_fields["game"].metadata
        )
    assert (
        OkApUserConfig.build(info={"mode": "脚本"}).info.mode == UserConfigMode.SCRIPT
    )
