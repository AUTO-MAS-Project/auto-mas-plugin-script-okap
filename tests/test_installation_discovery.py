import sys
from importlib import import_module
from pathlib import Path

import pytest
from app.config.core.manager import ConfigManager
from app.core.background_tasks import BackgroundTaskRegistry
from auto_mas_core import PluginError

from auto_mas_okap_adapter import discovery
from auto_mas_okap_adapter.config import OkApConfig


def _installation(path: Path, launcher: str = "ok-ap.exe"):
    work = path / "data" / "apps" / "ok-ap" / "working"
    work.mkdir(parents=True)
    (work / "main.py").touch()
    python = work.parent / "python"
    python.mkdir()
    (python / "python.exe").touch()
    (python / "pythonw.exe").touch()
    (path / launcher).touch()
    return path.resolve()


def test_registered_and_shortcut_installations_deduplicate(tmp_path):
    first = _installation(tmp_path / "first")
    second = _installation(tmp_path / "second", "ok-ap.cmd")
    broken = tmp_path / "broken"
    broken.mkdir()
    (broken / "ok-ap.exe").touch()
    unrelated = tmp_path / "other" / "pythonw.exe"
    unrelated.parent.mkdir()
    unrelated.touch()
    assert discovery.collect_installations(
        [f'"{first}"', str(broken), "relative/ok-ap"],
        [
            str(first / "ok-ap.exe"),
            str(first / "data/apps/ok-ap/python/pythonw.exe"),
            str(second / "ok-ap.cmd"),
            str(broken / "ok-ap.exe"),
            str(unrelated),
        ],
    ) == (first, second)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows shortcut contract")
def test_actual_shortcut_reads_only_exact_names(tmp_path):
    import pythoncom
    import win32com.client

    first = _installation(tmp_path / "first")
    second = _installation(tmp_path / "second")
    registered = tmp_path / "registered"
    registered.mkdir()
    pythoncom.CoInitialize()
    try:
        shell = win32com.client.Dispatch("WScript.Shell")
        try:
            for name, target in (
                ("ok-ap.lnk", first / "data/apps/ok-ap/python/pythonw.exe"),
                ("ok-ap Launcher.lnk", first / "ok-ap.exe"),
                ("unrelated.lnk", second / "ok-ap.exe"),
            ):
                link = shell.CreateShortcut(str(registered / name))
                link.TargetPath = str(target)
                link.Save()
                del link
            targets = discovery._shortcut_targets_in(shell, [registered])
        finally:
            del shell
    finally:
        pythoncom.CoUninitialize()
    assert discovery.collect_installations([], targets) == (first,)


@pytest.mark.asyncio
async def test_discovery_trigger_uses_public_host_path_and_persists(
    tmp_path, monkeypatch
):
    root = _installation(tmp_path / "ok-ap")
    monkeypatch.setattr(
        import_module("auto_mas_okap_adapter.discovery"),
        "discover_installations",
        lambda: (root,),
    )
    script = OkApConfig.build()
    await script.activate()
    hints = {f["field"]: f for f in script.ui.hints["info"]}
    assert hints["root_path"]["path_kind"] == "folder"
    assert hints["root_path"]["action_ref"] == "info.find_installation"
    background = BackgroundTaskRegistry()
    manager = ConfigManager()
    manager.initialize_triggers(background, max_running=1)
    try:
        uid = manager.submit_trigger(
            script, group="info", field="find_installation", value=True
        )
        assert await background.get_group("config-triggers").drain(10)
        assert background.public_result(uid).state == "succeeded"
        assert script.info.root_path == root
        assert script.model_dump(mode="json", context={"audience": "persist"})["info"][
            "root_path"
        ] == str(root)
    finally:
        await manager.shutdown_triggers()


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["none", "many", "many_empty", "existing"])
async def test_discovery_never_replaces_existing_or_chooses_ambiguous(
    tmp_path, monkeypatch, case
):
    a = _installation(tmp_path / "a")
    b = _installation(tmp_path / "b")
    old = _installation(tmp_path / "manual")
    candidates = {"none": (), "many": (a, b), "many_empty": (a, b), "existing": (a,)}[
        case
    ]
    monkeypatch.setattr(
        import_module("auto_mas_okap_adapter.discovery"),
        "discover_installations",
        lambda: candidates,
    )
    old_path = None if case == "many_empty" else old
    script = OkApConfig.build(info={"root_path": old_path})
    await script.activate()
    with pytest.raises(PluginError, match="手动选择"):
        await script._find_installation()
    assert script.info.root_path == old_path
    assert script.model_dump(mode="json", context={"audience": "persist"})["info"][
        "root_path"
    ] == (str(old_path) if old_path else None)


@pytest.mark.asyncio
async def test_discovery_same_path_is_noop_and_manual_picker_remains(
    tmp_path, monkeypatch
):
    root = _installation(tmp_path / "ok-ap")
    manual = _installation(tmp_path / "portable")
    monkeypatch.setattr(
        import_module("auto_mas_okap_adapter.discovery"),
        "discover_installations",
        lambda: (root,),
    )
    script = OkApConfig.build(info={"root_path": root})
    await script.activate()
    await script._find_installation()
    assert script.info.root_path == root
    script.info.root_path = manual
    await script.commit()
    assert script.info.root_path == manual
