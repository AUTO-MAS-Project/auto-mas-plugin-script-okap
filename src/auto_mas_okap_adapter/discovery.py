"""Find existing official ok-ap installations from Windows registration only."""

from __future__ import annotations

import os
import sys
from collections.abc import Iterable
from pathlib import Path

from .runtime import OkApInstallation

_UNINSTALL_KEY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\ok-ap"
_SHORTCUT_NAMES = ("ok-ap.lnk", "ok-ap Launcher.lnk")
_PYTHON_TARGETS = ("python.exe", "pythonw.exe")


def _local_path(value: str) -> Path | None:
    path = Path(value.strip().strip('"'))
    if not path.is_absolute() or path.drive.startswith("\\\\"):
        return None
    return path


def _registered_roots() -> list[str]:
    """PyAppify's installer writes a single named uninstall key."""

    import winreg

    roots = []
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for view in (winreg.KEY_WOW64_32KEY, winreg.KEY_WOW64_64KEY):
            try:
                with winreg.OpenKey(
                    hive, _UNINSTALL_KEY, 0, winreg.KEY_READ | view
                ) as key:
                    location, kind = winreg.QueryValueEx(key, "InstallLocation")
            except OSError:
                continue
            if isinstance(location, str):
                if kind == winreg.REG_EXPAND_SZ:
                    location = os.path.expandvars(location)
                roots.append(location)
    return roots


def _shortcut_targets_in(shell, directories: Iterable[Path]) -> list[str]:
    """Read known shortcut targets, never their arguments or execute them."""

    from pywintypes import com_error

    targets = []
    for directory in directories:
        for name in _SHORTCUT_NAMES:
            shortcut = directory / name
            try:
                if shortcut.is_file():
                    targets.append(str(shell.CreateShortcut(str(shortcut)).TargetPath))
            except (OSError, com_error):
                # A stale or unreadable shortcut is not an installation.
                continue
    return targets


def _shortcut_targets() -> list[str]:
    import pythoncom
    import win32com.client
    from pywintypes import com_error

    pythoncom.CoInitialize()
    try:
        shell = win32com.client.Dispatch("WScript.Shell")
        try:
            directories = []
            for name in ("Desktop", "AllUsersDesktop", "Programs", "AllUsersPrograms"):
                try:
                    folder = _local_path(str(shell.SpecialFolders(name)))
                except com_error:
                    continue
                if folder is not None:
                    directories.append(folder)
                    if name.endswith("Programs"):
                        directories.append(folder / "ok-ap")
            return _shortcut_targets_in(shell, directories)
        finally:
            del shell
    finally:
        pythoncom.CoUninitialize()


def _root_from_target(value: str) -> Path | None:
    target = _local_path(value)
    if target is None:
        return None
    if target.name.lower() in ("ok-ap.exe", "ok-ap.cmd"):
        return target.parent if target.is_file() else None
    if target.name.lower() in _PYTHON_TARGETS and (
        tuple(part.lower() for part in target.parts[-5:-1])
        == ("data", "apps", "ok-ap", "python")
    ):
        return target.parents[4] if target.is_file() else None
    return None


def collect_installations(
    registered: Iterable[str], shortcut_targets: Iterable[str]
) -> tuple[Path, ...]:
    """Accept only the native layout the adapter is already able to run."""

    candidates = [_local_path(value) for value in registered]
    for value in shortcut_targets:
        try:
            candidates.append(_root_from_target(value))
        except OSError:
            continue
    found: dict[str, Path] = {}
    for candidate in candidates:
        if candidate is None:
            continue
        try:
            root = candidate.resolve(strict=True)
            if not any((root / name).is_file() for name in ("ok-ap.exe", "ok-ap.cmd")):
                continue
            OkApInstallation(root).validate()
        except (OSError, ValueError):
            continue
        found.setdefault(os.path.normcase(str(root)), root)
    return tuple(found.values())


def discover_installations() -> tuple[Path, ...]:
    if sys.platform != "win32":
        return ()
    return collect_installations(_registered_roots(), _shortcut_targets())
