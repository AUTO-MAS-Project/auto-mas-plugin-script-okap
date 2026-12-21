"""Scope native backups to ok-ap's two config trees. Never load values to preview."""

import stat
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

from auto_mas_core import Config, ConfigRestorePool, RestoreContext
from auto_mas_core.host.utils_common_config import archive

from .runtime import INSTALLATION_LOCK, OkApInstallation

_CONFIG_DIRS = ("configs", "user_data/configs")
# archive_files stores files only. Record empty leaves outside the native payload;
# a separate sentinel makes even the pre-restore state with neither tree recoverable.
_EMPTY = "_okap_empty_dirs/"
_ABSENT = "_okap_no_config_dirs"
_HIDDEN = "原生配置内容已隐藏。恢复时使用备份中的文件内容。"


def _unlinked(path: Path) -> Path:
    """Only use ordinary paths beneath an already anchored root, including on Windows."""
    if path.resolve() != path or path.is_symlink() or path.is_junction():
        raise ValueError("ok-ap 配置或备份目录不支持链接")
    return path


def _walk(root: Path, *, empty: list[Path] | None = None) -> dict[str, Path]:
    """Do not follow reparse points or silently omit inaccessible config files."""

    def scan(directory: Path):
        has_entries = False
        for path in directory.iterdir():
            has_entries = True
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
        if not has_entries and empty is not None:
            empty.append(directory)

    _unlinked(root)
    if not root.exists():
        return {}
    if not root.is_dir():
        raise ValueError("ok-ap 配置或备份路径不是目录")
    return {p.relative_to(root).as_posix(): p for p in scan(root)}


def _files(root: Path) -> dict[str, Path | bytes]:
    files: dict[str, Path | bytes] = {}
    empty: list[Path] = []
    for directory in _CONFIG_DIRS:
        source = root / directory
        for name, path in _walk(source, empty=empty).items():
            files[f"{directory}/{name}"] = path
    for leaf in empty:
        files[_EMPTY + leaf.relative_to(root).as_posix()] = b""
    return files or {_ABSENT: b""}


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
    path = ctx.script_config.info.root_path
    return OkApInstallation(path) if path is not None else None


def snapshot(install: OkApInstallation, *, force: bool = False) -> Path | None:
    work_dir = _work_dir(install)
    if not work_dir.is_dir():
        if force:
            raise ValueError("找不到 ok-ap 工作目录，已取消恢复")
        return None
    files = _files(work_dir)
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


def _restore_plan(backup: Path) -> dict[str, tuple[list[str], list[str]]]:
    entries = _walk(backup)
    plan = {}
    markers = {
        key.removeprefix(_EMPTY): path
        for key, path in entries.items()
        if key.startswith(_EMPTY)
    }
    for tree in _CONFIG_DIRS:
        keys = [key for key in entries if key.startswith(tree + "/")]
        leaves = [key for key in markers if key == tree or key.startswith(tree + "/")]
        plan[tree] = keys, leaves
    if _ABSENT in entries:
        # A snapshot of two absent trees cannot also contain payload.
        if (
            entries.keys() - {_ABSENT} - archive.META_FILE_NAMES
            or entries[_ABSENT].stat().st_size
        ):
            raise ValueError("ok-ap 配置备份的空快照标记不一致")
    elif not any(keys or leaves for keys, leaves in plan.values()):
        raise ValueError("ok-ap 配置备份中没有可恢复的配置")
    if any(path.stat().st_size for path in markers.values()) or len(markers) != sum(
        len(leaves) for _, leaves in plan.values()
    ):
        raise ValueError("ok-ap 配置备份的空目录标记不一致")
    return plan


@contextmanager
def _new_parent(parent: Path):
    """Undo only an empty parent this restore created (never a shared user_data)."""
    parent.mkdir()
    try:
        yield
    except BaseException:
        if parent.exists() and not any(parent.iterdir()):
            parent.rmdir()
        raise


def _restore_trees(
    backup: Path, work_dir: Path, plan: dict[str, tuple[list[str], list[str]]]
) -> None:
    dir_map = {"user_data": work_dir / "user_data"}
    # Remain inside the host's public transaction even after restore_files()
    # returns: a failure on the second tree must also undo the first.
    with (
        archive.restore_file_transaction() as transaction,
        TemporaryDirectory() as scratch,
    ):
        for tree, (keys, leaves) in plan.items():
            target = work_dir / tree
            if (keys or leaves) and not target.parent.exists():
                transaction.enter_context(_new_parent(target.parent))
            if keys:
                archive.restore_files(backup, work_dir, keys, dir_map=dir_map)
            elif target.exists() or leaves:
                # The SDK requires at least one file to enlist a target. Swap in
                # a fresh placeholder tree, then remove only our own empty file.
                key = f"{tree}/.okap-restore-placeholder"
                placeholder = Path(scratch) / key
                placeholder.parent.mkdir(parents=True)
                placeholder.touch()
                archive.restore_files(Path(scratch), work_dir, [key], dir_map=dir_map)
                (work_dir / key).unlink()
                if not leaves:
                    target.rmdir()
            for name in leaves:
                (work_dir / name).mkdir(parents=True, exist_ok=True)


async def _restore(ctx: RestoreContext, ts: str) -> None:
    install = _installation(ctx)
    if install is None:
        raise ValueError("请先配置 ok-ap 安装目录")
    async with INSTALLATION_LOCK:
        work_dir = _work_dir(install)
        backup = _backup(_store(work_dir), ts)
        plan = _restore_plan(backup)
        install.validate()
        await install.ensure_idle()
        snapshot(install, force=True)
        _restore_trees(backup, work_dir, plan)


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
