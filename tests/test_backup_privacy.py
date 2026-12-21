"""All tests use synthetic config in temporary directories, not a running ok-ap install."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from auto_mas_core import Config, RestoreContext
from auto_mas_core.host.utils_common_config import archive, restore

from auto_mas_okap_adapter.backup import RESTORE_POOL
from auto_mas_okap_adapter.runtime import OkApInstallation


@pytest.fixture
def pool(tmp_path, monkeypatch):
    install = OkApInstallation(tmp_path / "synthetic-install")
    native = install.work_dir / "user_data" / "configs"
    native.mkdir(parents=True)
    (native / "sample.json").write_bytes(b"synthetic-content")
    monkeypatch.setattr(Config, "data_path", tmp_path / "mas")
    monkeypatch.setattr(OkApInstallation, "ensure_idle", AsyncMock())
    monkeypatch.setattr(OkApInstallation, "validate", lambda _: None)
    config = SimpleNamespace(info=SimpleNamespace(root_path=install.root))
    return restore.build_restore_service(
        RestoreContext(Config, config, "fixture"), [RESTORE_POOL]
    ), install


@pytest.mark.asyncio
async def test_preview_only_reads_names_and_sizes(pool, monkeypatch):
    service, _ = pool
    ts = (await service.ensure("native"))["time"]

    def reject_read(*args, **kwargs):
        raise AssertionError("a masked preview opened the actual contents")

    monkeypatch.setattr(Path, "open", reject_read)
    target = "user_data/configs/sample.json"
    preview = await service.preview("native", ts)
    assert preview["files"] == [{"path": target, "size": len(b"synthetic-content")}]
    result = await service.read_backup_file("native", ts, target)
    assert result["path"] == target
    assert result["size"] == len(b"synthetic-content")
    assert "synthetic-content" not in result["content"]


@pytest.mark.asyncio
async def test_preview_rejects_unknown_snapshots_and_non_config_keys(pool):
    service, _ = pool
    ts = (await service.ensure("native"))["time"]
    for name in ("sample.json", "user_data/other.json", "missing.json"):
        with pytest.raises(ValueError):
            await service.read_backup_file("native", ts, name)
    for when in ("missing", ".", ts + "x"):
        with pytest.raises(ValueError):
            await service.preview("native", when)


@pytest.mark.asyncio
async def test_restore_refuses_linked_native_tree(pool, tmp_path):
    service, install = pool
    ts = (await service.ensure("native"))["time"]
    target = tmp_path / "unrelated"
    target.mkdir()
    sentinel = target / "sentinel"
    sentinel.write_bytes(b"unchanged")
    alias = install.work_dir / "configs"
    try:
        alias.symlink_to(target, target_is_directory=True)
    except OSError as error:
        if getattr(error, "winerror", None) != 1314:
            pytest.skip(f"directory symlinks unavailable: {error}")
        # Windows without developer mode still supports directory junctions.
        import _winapi

        _winapi.CreateJunction(str(target), str(alias))
    with pytest.raises(ValueError):
        await service.restore("native", ts)
    assert sentinel.read_bytes() == b"unchanged"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "first,added",
    [
        ("configs", "user_data/configs"),
        ("user_data/configs", "configs"),
    ],
)
async def test_restore_removes_tree_added_since_backup(pool, first, added):
    service, install = pool
    work = install.work_dir
    original = work / first
    if first == "configs":
        (work / "user_data/configs").rename(original)
    # Even a real config named like our private scratch placeholder is just data.
    marker_name = ".okap-restore-placeholder"
    (original / marker_name).write_bytes(b"belongs to the original tree")
    ts = (await service.ensure("native"))["time"]
    (original / "sample.json").write_bytes(b"changed")
    later = work / added
    later.mkdir(parents=True)
    (later / "account.json").write_bytes(b"new config")
    (later / marker_name).write_bytes(b"belongs to the later tree")
    sentinel = work / "user_data" / "unmanaged.bin"
    sentinel.write_bytes(b"keep")

    await service.restore("native", ts)

    assert not later.exists()
    assert (original / "sample.json").read_bytes() == b"synthetic-content"
    assert (original / marker_name).read_bytes() == b"belongs to the original tree"
    assert sentinel.read_bytes() == b"keep"
    # The pre-restore snapshot is still selectable and recovers the later account.
    undo = (await service.list("native"))[0]["time"]
    await service.restore("native", undo)
    assert (later / "account.json").read_bytes() == b"new config"
    assert (later / marker_name).read_bytes() == b"belongs to the later tree"


@pytest.mark.asyncio
@pytest.mark.parametrize("had_parent", [False, True])
async def test_second_tree_failure_rolls_back_both(pool, monkeypatch, had_parent):
    service, install = pool
    work = install.work_dir
    accounts = work / "user_data/configs"
    first = work / "configs"
    ts = (await service.ensure("native"))["time"]
    (accounts / "sample.json").unlink()
    accounts.rmdir()
    if not had_parent:
        accounts.parent.rmdir()
    else:
        (accounts.parent / "keep.bin").write_bytes(b"unmanaged")
    first.mkdir()
    (first / "current.json").write_bytes(b"keep current")
    real_restore = archive.restore_files

    def fail_on_accounts(backup, work_dir, keys, **kwargs):
        real_restore(backup, work_dir, keys, **kwargs)
        if any(key.startswith("user_data/") for key in keys):
            # Both swaps succeeded: inject a *late* failure in this transaction.
            assert not first.exists()
            assert (accounts / "sample.json").is_file()
            raise OSError("synthetic failure after the second swap")

    monkeypatch.setattr(archive, "restore_files", fail_on_accounts)
    with pytest.raises(OSError, match="synthetic failure"):
        await service.restore("native", ts)
    assert (first / "current.json").read_bytes() == b"keep current"
    assert not accounts.exists()
    assert accounts.parent.exists() == had_parent
    if had_parent:
        assert (accounts.parent / "keep.bin").read_bytes() == b"unmanaged"


@pytest.mark.asyncio
async def test_empty_dirs_and_absent_pre_restore_state_round_trip(pool):
    service, install = pool
    work = install.work_dir
    accounts = work / "user_data/configs"
    cfg = work / "configs"
    (accounts / "sample.json").unlink()
    leaf = accounts / "profiles/empty"
    leaf.mkdir(parents=True)
    cfg.mkdir()
    ts = (await service.ensure("native"))["time"]
    assert (await service.preview("native", ts))["files"] == []
    for path in (leaf, leaf.parent, accounts, accounts.parent, cfg):
        path.rmdir()

    await service.restore("native", ts)
    assert list(cfg.iterdir()) == []
    assert list(leaf.iterdir()) == []
    undo = (await service.list("native"))[0]["time"]
    keep = accounts.parent / "other.txt"
    keep.write_bytes(b"unmanaged")
    await service.restore("native", undo)
    assert not cfg.exists()
    assert not accounts.exists()
    assert keep.read_bytes() == b"unmanaged"


@pytest.mark.asyncio
async def test_legacy_backup_ignores_unrelated_files(pool):
    service, install = pool
    work = install.work_dir
    # Exact old format: regular file payload, no layout metadata.
    store = Path(Config.data_path) / "OkApBackups" / archive.config_root_key(work)
    old = archive.archive_files(
        {
            "configs/old.json": b"legacy",
            "user_data/keep.bin": b"never restore me",
        },
        store,
    )
    keep = work / "user_data/keep.bin"
    keep.write_bytes(b"original")
    await service.restore("native", old.name)
    assert (work / "configs/old.json").read_bytes() == b"legacy"
    assert not (work / "user_data/configs").exists()
    assert keep.read_bytes() == b"original"


@pytest.mark.asyncio
async def test_pre_restore_snapshot_failure_leaves_configuration_untouched(
    pool, monkeypatch
):
    service, install = pool
    work = install.work_dir
    ts = (await service.ensure("native"))["time"]
    current = work / "user_data/configs/sample.json"
    current.write_bytes(b"current")

    def fail_snapshot(*args, **kwargs):
        assert kwargs["force"]
        raise OSError("synthetic archive failure")

    monkeypatch.setattr(archive, "archive_files", fail_snapshot)
    with pytest.raises(OSError, match="synthetic archive failure"):
        await service.restore("native", ts)
    assert current.read_bytes() == b"current"
    assert not (work / "configs").exists()


@pytest.mark.asyncio
async def test_inconsistent_empty_snapshot_is_rejected_before_touching_config(pool):
    service, install = pool
    work = install.work_dir
    store = Path(Config.data_path) / "OkApBackups" / archive.config_root_key(work)
    inconsistent = archive.archive_files(
        {"_okap_no_config_dirs": b"", "configs/base.json": b"contradiction"}, store
    )
    with pytest.raises(ValueError, match="标记不一致"):
        await service.restore("native", inconsistent.name)
    assert not (work / "configs").exists()
    assert (work / "user_data/configs/sample.json").read_bytes() == b"synthetic-content"
