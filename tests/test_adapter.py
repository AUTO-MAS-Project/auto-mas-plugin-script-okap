import asyncio
import os
from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from app.models.task import TaskItem, TaskScriptItem, TaskUserItem
from app.plugin.runtime.discover import _parse_source_package
from app.plugin.runtime.issue_report import installed_issue_report_rules
from app.plugin.runtime.loader import load
from app.plugin.runtime.markers import detect_plugin_marker
from auto_mas_core import Config, RestoreContext, TaskMode
from auto_mas_core.host.utils_common_config.restore import build_restore_service
from auto_mas_core.log_flow import Node
from auto_mas_core.utils import ProcessResult

from auto_mas_okap_adapter import PLUGIN, runtime
from auto_mas_okap_adapter import expander as workers
from auto_mas_okap_adapter.config import OkApConfig, OkApUserConfig
from auto_mas_okap_adapter.runtime import DailyResult, OkApInstallation


@pytest.fixture
def installation(tmp_path, monkeypatch):
    install = OkApInstallation(tmp_path / "蓝色星原 ok-ap")
    install.work_dir.mkdir(parents=True)
    (install.work_dir / "main.py").touch()
    install.python.parent.mkdir()
    install.python.touch()
    monkeypatch.setattr(
        runtime.process, "is_process_stopped", AsyncMock(return_value=True)
    )
    return install


def summary_line(path):
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S,000")
    return f"{stamp} INFO TaskExecutor DailyTask:日常执行情况汇总已创建（未打开）: {path}\r\n"


def write_summary(install, state):
    path = (
        install.work_dir / "user_data" / "reports" / "ok-ap" / "日常任务" / "本次.txt"
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"日常任务执行情况汇总\n{'=' * 50}\n执行状态: {state}\n\n成功任务:\n  家园每日\n\n失败任务:\n  无\n",
        encoding="utf-8",
    )
    return path


@pytest.mark.asyncio
async def test_discovery_and_declarative_setup():
    project = Path(__file__).resolve().parents[1]
    marker = detect_plugin_marker(project)
    assert marker is not None
    record = await _parse_source_package(project, marker)
    assert record.info.plugin_name == "okap_adapter"
    assert load(record).__name__ == PLUGIN.__name__
    assert PLUGIN.script_type_key == "OkAp"
    assert PLUGIN.decl.supported_modes == (TaskMode.AUTO_PROXY,)
    script = OkApConfig.build()
    await script.activate()
    hints = script.model_dump(context={"audience": "api"})["ui"]["hints"]
    root = next(field for field in hints["info"] if field["field"] == "root_path")
    assert root["path_kind"] == "folder"
    assert script.run.timeout_minutes == 120
    rules = installed_issue_report_rules(
        (record,), registered_types={"OkApConfig": "okap_adapter"}
    )
    assert rules["OkApConfig"]["rule"]["installationPathField"] == "RootPath"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("state", "expected"), [("完成", "完成"), ("部分失败", "异常")]
)
async def test_daily_result_reaches_task_tree(
    installation, monkeypatch, state, expected
):
    async def run_cli(program, *args, **options):
        assert program == installation.python
        assert args == ("-s", "main.py", "--headless", "--task", "DailyTask")
        assert options["cwd"] == installation.work_dir
        assert options["timeout"] == 17 * 60
        assert options["kill_tree_on_cancel"]
        assert "PYTHONPATH" not in options["env"]
        assert options["env"]["CI"] == "true"
        path = write_summary(installation, state)
        return ProcessResult(
            summary_line(path.relative_to(installation.work_dir)), "", 0
        )

    monkeypatch.setattr(runtime.ProcessRunner, "run_process", run_cli)
    root = TaskItem()
    await root.activate()
    sid = root.scripts.add(TaskScriptItem, payload={"info": {"script_id": "okap"}})
    await root.scripts.commit()
    script = root.scripts[sid]
    uid = script.users.add(TaskUserItem, payload={"info": {"user_id": "default"}})
    await script.users.commit()
    config = OkApConfig.build(
        info={"root_path": installation.root}, run={"timeout_minutes": 17}
    )
    await config.activate()
    assert config.info.root_path == installation.root
    stored = config.model_dump(mode="json", context={"audience": "persist"})
    assert stored["info"]["root_path"] == str(installation.root)
    expander = PLUGIN.decl.expander_class(script, config)
    expander.history = AsyncMock()
    worker = expander.build_worker(script.users[uid], None)

    await worker.run()

    assert worker.error is None
    assert script.users[uid].status == expected
    assert f"ok-ap 日常执行状态：{state}" in script.users[uid].info.result
    assert "ok-script.log" in script.log
    logged = expander.history.save_user_history.await_args.args[0][0]
    assert logged.status == {"完成": "success", "部分失败": "error"}[state]
    assert "家园每日" in logged.logs
    assert script.users[uid].log_analysis.nodes[0].text == "家园每日"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("case", "message"),
    [
        ("no-report", "生成汇总文件"),
        ("startup", "未能启动日常任务"),
        ("nonzero", "退出码 1"),
        ("stale", "启动前"),
        ("outside", "汇总路径无效"),
        ("invalid-status", "无法识别"),
    ],
)
async def test_unknown_or_failed_run_never_returns_success(
    installation, monkeypatch, case, message
):
    async def run_cli(*args, **options):
        if case == "no-report":
            return ProcessResult("", "", 0)
        if case == "startup":
            return ProcessResult(
                "2026-12-07 03:02:27,769 ERROR MainThread ok:start error", "", 0
            )
        if case == "outside":
            return ProcessResult(
                summary_line(installation.work_dir / "outside.txt"), "", 0
            )
        path = write_summary(
            installation, "未知" if case == "invalid-status" else "完成"
        )
        if case == "stale":
            os.utime(path, (10000, 10000))
        return ProcessResult(summary_line(path), "", int(case == "nonzero"))

    monkeypatch.setattr(runtime.ProcessRunner, "run_process", run_cli)
    with pytest.raises(RuntimeError, match=message):
        await installation.run_daily(120)


@pytest.mark.asyncio
async def test_busy_install_does_not_launch(installation, monkeypatch):
    monkeypatch.setattr(
        runtime.process, "is_process_stopped", AsyncMock(return_value=False)
    )
    runner = AsyncMock()
    monkeypatch.setattr(runtime.ProcessRunner, "run_process", runner)

    with pytest.raises(ValueError, match="无法确认 ok-ap 已退出"):
        await installation.run_daily(120)
    runner.assert_not_awaited()


@pytest.mark.asyncio
async def test_timeout_and_cancellation_release_run_lock(installation, monkeypatch):
    runner = AsyncMock(
        side_effect=[TimeoutError, asyncio.CancelledError, ProcessResult("", "", 0)]
    )
    monkeypatch.setattr(runtime.ProcessRunner, "run_process", runner)

    with pytest.raises(RuntimeError, match="超过 3 分钟"):
        await installation.run_daily(3)
    with pytest.raises(asyncio.CancelledError):
        await installation.run_daily(3)
    with pytest.raises(RuntimeError, match="生成汇总文件"):
        await asyncio.wait_for(installation.run_daily(3), timeout=2)


@pytest.mark.asyncio
async def test_hooks_retry_and_daily_limit(installation, tmp_path, monkeypatch):
    before = tmp_path / "before.cmd"
    after = tmp_path / "after.cmd"
    before.touch()
    after.touch()
    account = OkApUserConfig.build(
        hooks={"before": before, "after": after}, notify={"push_log_mode": "汇总"}
    )
    await account.activate()
    config = OkApConfig.build(
        info={"root_path": installation.root}, run={"retries": 1, "daily_limit": 1}
    )
    await config.activate()
    timeline = []
    executions = iter(
        (
            DailyResult("部分失败", ()),
            DailyResult(
                "完成",
                (
                    Node(
                        sequence=1,
                        node_type="一键日常",
                        source="file",
                        status="success",
                        text="家园每日",
                    ),
                    Node(
                        sequence=2,
                        node_type="一键日常",
                        source="file",
                        status="success",
                        text="家园每日",
                    ),
                ),
            ),
        )
    )

    async def call_hook(path, _label):
        timeline.append(path.name)
        return True

    async def launch(_install, _timeout):
        item = next(executions)
        timeline.append(item.state)
        return item

    stats = AsyncMock()
    report = AsyncMock()
    monkeypatch.setattr(workers, "execute_script_task", call_hook)
    monkeypatch.setattr(workers.OkApInstallation, "run_daily", launch)
    monkeypatch.setattr(workers.Notify, "push_statistics_report", stats)
    monkeypatch.setattr(workers.Notify, "push_proxy_result", report)

    async def dispatch():
        task = TaskItem()
        await task.activate()
        sid = task.scripts.add(TaskScriptItem, payload={"info": {"name": "ok-ap"}})
        await task.scripts.commit()
        script = task.scripts[sid]
        uid = script.users.add(
            TaskUserItem, payload={"info": {"user_id": "default", "name": "测试账号"}}
        )
        await script.users.commit()
        user = script.users[uid]
        expander = workers.OkApExpander(script, config)
        expander.history = AsyncMock()
        await expander.build_worker(user, account).run()
        await expander.finish()
        return user

    completed = await dispatch()
    assert completed.status == "完成"
    assert account.info.last_result == completed.info.result
    assert (await dispatch()).status == "跳过"
    assert account.info.last_result == completed.info.result
    assert timeline == ["before.cmd", "部分失败", "完成", "after.cmd"]
    assert account.info.usage_count == 1
    stats.assert_awaited_once()
    assert "家园每日 ×2" in stats.await_args.kwargs["payload"].text
    summary, skipped = [call.kwargs["report"] for call in report.await_args_list]
    assert summary.completed_count == 1 and "家园每日 ×2" in summary.result
    assert skipped.uncompleted_count == 0 and "已达每日运行上限" in skipped.result


@pytest.mark.asyncio
async def test_native_archive_and_restore_use_host_service(
    installation, tmp_path, monkeypatch
):
    monkeypatch.setattr(Config, "data_path", tmp_path / "mas-data")
    config = OkApConfig.build(info={"root_path": installation.root})
    await config.activate()
    ctx = RestoreContext(Config, config, "okap")
    service = build_restore_service(ctx, list(PLUGIN.decl.restore_pools))
    configs = installation.work_dir / "configs"
    account_dir = installation.work_dir / "user_data" / "configs"
    configs.mkdir()
    account_dir.mkdir(parents=True)
    daily = configs / "DailyTask.json"
    account = account_dir / "account_scoped_overrides.json"
    daily.write_text('{"任务": true}', encoding="utf-8")
    account.write_text('{"账号": "private"}', encoding="utf-8")
    first = await service.ensure("native")
    assert first["created"]
    assert not (await service.ensure("native"))["created"]
    listed = await service.preview("native", first["time"])
    assert {entry["path"] for entry in listed["files"]} == {
        "configs/DailyTask.json",
        "user_data/configs/account_scoped_overrides.json",
    }
    preview = await service.read_backup_file(
        "native", first["time"], "user_data/configs/account_scoped_overrides.json"
    )
    assert "private" not in preview["content"]
    daily.write_text("{}", encoding="utf-8")
    account.write_text("{}", encoding="utf-8")
    side_file = account_dir.parent / "not-config.txt"
    side_file.write_text("preserved", encoding="utf-8")
    await service.restore("native", first["time"])
    assert "true" in daily.read_text(encoding="utf-8")
    assert "private" in account.read_text(encoding="utf-8")
    assert side_file.read_text(encoding="utf-8") == "preserved"
    assert len(await service.list("native")) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("stopped_state", "stopped_heading", "pending_heading", "first", "second", "third"),
    [
        ("已中止", "已中止任务:", "未处理任务:", "家园每日", "委托每日", "每日收菜"),
        ("已中止", "已中止任務:", "未處理任務:", "家園每日", "每日委託", "每日收菜"),
        (
            "Stopped",
            "Stopped tasks:",
            "Unprocessed tasks:",
            "Home Daily",
            "Commission Daily",
            "Daily Claim",
        ),
        (
            "中止",
            "中止したタスク:",
            "未処理のタスク:",
            "農園デイリー",
            "デイリー依頼",
            "デイリー報酬受け取り",
        ),
        (
            "중단됨",
            "중단된 작업:",
            "미처리 작업:",
            "홈 데일리",
            "의뢰 데일리",
            "일일 보상 수령",
        ),
    ],
    ids=["zh-CN", "zh-TW", "en-US", "ja-JP", "ko-KR"],
)
@pytest.mark.parametrize("stopped", [True, False])
async def test_native_interruption_details(
    installation,
    monkeypatch,
    stopped_state,
    stopped_heading,
    pending_heading,
    first,
    second,
    third,
    stopped,
):
    # Labels and translated task names are from native ok-ap v0.11.7
    # daily_summary.py and i18n_src/{daily,game_text,home}.json.
    # The status prefix and original three section headers remain Chinese.
    state = stopped_state if stopped else "异常结束"

    async def run_cli(*args, **options):
        path = write_summary(installation, state)
        path.write_text(
            "\n".join(
                [
                    "日常任务执行情况汇总",
                    "=" * 50,
                    f"执行状态: {state}",
                    "",
                    "成功任务:",
                    f"  {first}",
                    "",
                    "失败任务:",
                    f"  {'无' if stopped else second}",
                    "",
                    stopped_heading,
                    f"  {second if stopped else '无'}",
                    "",
                    "跳过任务:",
                    "  无",
                    "",
                    pending_heading,
                    f"  {third}",
                    "",
                ]
            ),
            encoding="utf-8",
        )
        return ProcessResult(
            summary_line(path.relative_to(installation.work_dir)), "", 0
        )

    monkeypatch.setattr(runtime.ProcessRunner, "run_process", run_cli)
    result = await installation.run_daily(120)
    assert result.state == ("已中止" if stopped else "异常结束")
    middle_status = "warning" if stopped else "failed"
    middle_type = "一键日常 · 已中止" if stopped else "一键日常"
    assert [(node.status, node.text, node.node_type) for node in result.nodes] == [
        ("success", first, "一键日常"),
        (middle_status, second, middle_type),
        ("info", third, "一键日常 · 未处理"),
    ]
    expected_details = (
        f"成功：{first}",
        f"{'已中止' if stopped else '失败'}：{second}",
        f"未处理：{third}",
    )
    assert workers._details(result, "逐条") == expected_details
    assert workers._details(result, "汇总") == expected_details
    assert workers._details(result, "关闭") == ()
