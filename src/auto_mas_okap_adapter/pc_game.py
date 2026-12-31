"""Optional MAS-managed PC startup; native ok-ap still owns the daily task."""

import asyncio
from pathlib import Path
from time import monotonic

from auto_mas_core import DeviceHandle, GameEntry
from auto_mas_core.host.utils_common_game_window import find_window
from auto_mas_core.host.utils_common_process_operations import iter_scoped_process_info

_PC_EXES = {"azurpromilia.exe", "azurpromiliajp.exe"}
_WINDOW_CLASS = "UnityWndClass"
_WINDOW_TIMEOUT = 60  # Native ok-ap v0.9.3 startup timeout.


def supports_pc_game(entry: GameEntry) -> bool:
    path = getattr(entry.info, "path", None)
    return (
        entry.info.type == "client"
        and path is not None
        and Path(path).name.casefold() in _PC_EXES
    )


def selected_pc_game(device: DeviceHandle | None) -> Path:
    if device is None or not supports_pc_game(device.control.config):
        raise ValueError("请选择蓝色星原 PC 游戏及客户端设备")
    path = Path(device.control.config.info.path)
    if not path.is_file():
        raise ValueError("所选蓝色星原 PC 游戏可执行文件不存在")
    return path


def _selected_pids(path: Path) -> set[int]:
    pids = set()
    # ok-ap 3.0.14 selects by either supported executable name, not by MAS's
    # selected path. Refuse competing instances rather than bind a wrong game.
    for proc, info in iter_scoped_process_info(
        ["name", "exe"], current_session_only=True
    ):
        if (info["name"] or "").casefold() not in _PC_EXES:
            continue
        exe = info["exe"]
        if exe is None or Path(exe).resolve() != path.resolve():
            raise RuntimeError("当前桌面存在其他蓝色星原客户端，请退出后重试")
        pids.add(proc.pid)
    if len(pids) > 1:
        raise RuntimeError("存在多个蓝色星原客户端，无法确认 ok-ap 将连接所选游戏")
    return pids


def _window_ready(path: Path) -> bool:
    pids = _selected_pids(path)
    if not pids:
        return False
    hwnd = find_window(path.name, _WINDOW_CLASS, pids=pids, exe_path=path)
    if hwnd is None:
        return False
    # A 0x0 window can be visible while Unity initializes. Native ok-script
    # ignores windows under 10px in either direction and may launch another
    # saved client if called too early.
    import win32gui

    left, top, right, bottom = win32gui.GetClientRect(hwnd)
    return right - left > 10 and bottom - top > 10


async def ensure_pc_game(device: DeviceHandle, path: Path) -> None:
    await asyncio.to_thread(_selected_pids, path)
    # The registered game adapter owns arguments, launcher, working directory,
    # the exact process path and the subscription. Never launch by basename.
    await device.open()
    deadline = monotonic() + _WINDOW_TIMEOUT
    while not await asyncio.to_thread(_window_ready, path):
        if monotonic() >= deadline:
            raise RuntimeError("已请求 MAS 启动游戏，但所选蓝色星原窗口未就绪")
        await asyncio.sleep(0.5)
