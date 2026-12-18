"""Scope native backups to ok-ap's two config trees. Never load values to preview."""

import stat
from pathlib import Path

from auto_mas_core import Config, ConfigRestorePool, RestoreContext
from auto_mas_core.host.utils_common_config import archive

from .runtime import INSTALLATION_LOCK, OkApInstallation

_CONFIG_DIRS = ("configs", "user_data/configs")
_HIDDEN = "原生配置内容已隐藏。恢复时使用备份中的文件内容。"


def _unlinked(path: Path) -> Path:
    """Only use ordinary paths beneath an already anchored root, including on Windows."""
    if path.resolve() != path or path.is_symlink() or path.is_junction():
        raise ValueError("ok-ap 配置或备份目录不支持链接")
    return path


def _walk(root: Path) -> dict[str, Path]:
    """Do not follow reparse points or silently omit inaccessible config files."""

    def scan(directory: Path):
        for path in directory.iterdir():
            meta = path.lstat()
            if stat.S_ISLNK(meta.st_mode) or (
                getattr(meta, "st_file_attributes", 0)
                & stat.FILE_ATTRIBUTE_REPARSE_POINT
            ):
                raise ValueError("ok-ap 配置或备份目录不支持链接")
            if stat.S_ISDIR(meta.st_mode):
                yield from scan(path)
            elif stat.S_ISREG(meta.st_mode):
                yield path
            else:
                raise ValueError("ok-ap 配置或备份包含非普通文件")

    _unlinked(root)
    if not root.exists():
        return {}
    if not root.is_dir():
        raise ValueError("ok-ap 配置或备份路径不是目录")
    return {p.relative_to(root).as_posix(): p for p in scan(root)}


def _files(root: Path) -> dict[str, Path]:
    files = {}
    for directory in _CONFIG_DIRS:
        source = root / directory
        files.update(
            {f"{directory}/{name}": path for name, path in _walk(source).items()}
        )
    return files


def _work_dir(install: OkApInstallation) -> Path:
    # The selected install directory may itself be an alias. Anchor to the selected
    # installation, but do not follow a redirected data/apps/ok-ap/working subtree.
    return _unlinked(
        install.root.resolve() / install.work_dir.relative_to(install.root)
    )


def _store(work_dir: Path) -> Path:
    return _unlinked(
        Path(Config.data_path).resolve()
        / "OkApBackups"
        / archive.config_root_key(work_dir)
    )


def _backup(store: Path, ts: str) -> Path:
    # Accept only actual timestamp directories known to the SDK; never join a
    # user-supplied name to the filesystem when it is not a listed snapshot.
    if ts not in archive.list_times(store):
        raise ValueError("找不到 ok-ap 配置备份")
    backup = archive.get_backup_dir(store, ts)
    if backup is None:
        raise ValueError("找不到 ok-ap 配置备份")
    return _unlinked(backup)


def _managed_backup_files(backup: Path) -> dict[str, Path]:
    return {
        name: path
        for name, path in _walk(backup).items()
        if any(name.startswith(f"{directory}/") for directory in _CONFIG_DIRS)
    }


def _installation(ctx: RestoreContext) -> OkApInstallation | None:
    path = ctx.script_config.Info.RootPath
    return OkApInstallation(path) if path is not None else None


def snapshot(install: OkApInstallation, *, force: bool = False) -> Path | None:
    work_dir = _work_dir(install)
    files = _files(work_dir)
    if not files:
        return None
    store = _store(work_dir)
    # The SDK may compare or rotate previous generations. Inspect their file
    # metadata first; no previous native config values are exposed to the UI.
    for ts in archive.list_times(store):
        _walk(_backup(store, ts))
    return archive.archive_files(files, store, force=force)


async def _root(ctx: RestoreContext) -> Path | None:
    install = _installation(ctx)
    return _store(_work_dir(install)) if install is not None else None


async def _list(ctx: RestoreContext) -> list[str]:
    root = await _root(ctx)
    return (
        [_backup(root, ts).name for ts in archive.list_times(root)]
        if root is not None
        else []
    )


async def _snapshot(ctx: RestoreContext) -> dict:
    install = _installation(ctx)
    if install is None:
        return {"created": False, "time": ""}
    async with INSTALLATION_LOCK:
        await install.ensure_idle()
        created = snapshot(install)
        times = await _list(ctx)
        return {"created": created is not None, "time": times[0] if times else ""}


async def _archived_files(ctx: RestoreContext, ts: str) -> dict[str, Path]:
    root = await _root(ctx)
    if root is None:
        raise ValueError("请先配置 ok-ap 安装目录")
    return _managed_backup_files(_backup(root, ts))


async def _preview(ctx: RestoreContext, ts: str) -> dict:
    files = await _archived_files(ctx, ts)
    return {
        "files": [
            {"path": key, "size": p.stat().st_size} for key, p in sorted(files.items())
        ]
    }


async def _read_file(ctx: RestoreContext, ts: str, name: str) -> dict:
    # Lookup using the enumerated key, not a filesystem path supplied by the caller.
    # In particular no call to read_text/read_bytes happens for a masked preview.
    files = await _archived_files(ctx, ts)
    if name not in files:
        raise ValueError("找不到 ok-ap 配置备份中的文件")
    return {"path": name, "size": files[name].stat().st_size, "content": _HIDDEN}


async def _restore(ctx: RestoreContext, ts: str) -> None:
    install = _installation(ctx)
    if install is None:
        raise ValueError("请先配置 ok-ap 安装目录")
    async with INSTALLATION_LOCK:
        work_dir = _work_dir(install)
        backup = _backup(_store(work_dir), ts)
        keys = _managed_backup_files(backup)
        if not keys:
            raise ValueError("ok-ap 配置备份中没有可恢复的文件")
        install.validate()
        await install.ensure_idle()
        snapshot(install, force=True)
        archive.restore_files(
            backup, work_dir, keys, dir_map={"user_data": work_dir / "user_data"}
        )


RESTORE_POOL = ConfigRestorePool(
    key="native",
    kind="script",
    editor_scope="script",
    backup_root=_root,
    list_backups=_list,
    preview=_preview,
    snapshot=_snapshot,
    read_file=_read_file,
    restore=_restore,
)
