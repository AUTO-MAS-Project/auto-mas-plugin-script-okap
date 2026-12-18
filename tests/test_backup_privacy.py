"""All tests use synthetic config in temporary directories, not a running ok-ap install."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from auto_mas_core import Config, RestoreContext
from auto_mas_core.host.utils_common_config import restore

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
    config = SimpleNamespace(Info=SimpleNamespace(RootPath=install.root))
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
        pytest.skip(f"directory symlinks unavailable: {error}")
    with pytest.raises(ValueError):
        await service.restore("native", ts)
    assert sentinel.read_bytes() == b"unchanged"
