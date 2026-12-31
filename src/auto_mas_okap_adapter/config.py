from datetime import date
from typing import Annotated, Literal
from uuid import UUID

from auto_mas_core import (
    AccountGameBinding,
    ConfigCollection,
    ConfigGroup,
    FilePath,
    FolderPath,
    GameBinding,
    GameEntry,
    ScriptEntry,
    UiVisibility,
    UserEntry,
    collection,
    select,
    ui,
    ui_visibility,
)
from auto_mas_core.host.config import RefField, legacy
from pydantic import Field

from .pc_game import supports_pc_game


class PcGameRef(RefField):
    def accepts(self, entry: object) -> bool:
        return isinstance(entry, GameEntry) and supports_pc_game(entry)


def pc_game_ref() -> PcGameRef:
    original = next(
        item
        for item in GameBinding.model_fields["game_id"].metadata
        if isinstance(item, RefField)
    )
    return PcGameRef(
        target=original.target,
        default=original.default,
        allow_values=original.allow_values,
        display_field=original.display_field,
        on_delete=original.on_delete,
        on_delete_callback=original.on_delete_callback,
    )


class PcGameBinding(GameBinding):
    game_id: Annotated[UUID | Literal["-"], pc_game_ref()] = Field(
        default="-", description="蓝色星原 PC 游戏"
    )


class OkApUserConfig(UserEntry):
    game: Annotated[AccountGameBinding, ui(visibility=UiVisibility.HIDE)] = Field(
        default_factory=AccountGameBinding
    )

    class Info(UserEntry.Info):
        config_path: Annotated[str, ui(visibility=UiVisibility.HIDE)] = ""
        if_quick_config: Annotated[bool, ui(visibility=UiVisibility.HIDE)] = False
        proxy_status: Annotated[str, ui(visibility=UiVisibility.DISABLE)] = ""
        last_result: Annotated[str, ui(visibility=UiVisibility.DISABLE)] = ""
        usage_day: Annotated[date | None, ui(visibility=UiVisibility.HIDE)] = None
        usage_count: Annotated[int, ui(visibility=UiVisibility.HIDE)] = 0

    class Hooks(ConfigGroup):
        before: FilePath = Field(default=None, description="账号运行前脚本")
        after: FilePath = Field(default=None, description="账号运行后脚本")

    class Notify(UserEntry.Notify):
        if_send_statistic: bool = Field(default=False, description="是否发送统计信息")
        push_log_mode: Annotated[
            Literal["关闭", "逐条", "汇总"],
            select(),
            legacy(group="notify", name="details"),
        ] = Field(default="汇总", description="任务详情")

    info: Info = Field(default_factory=Info)
    hooks: Hooks = Field(default_factory=Hooks, description="账号前后置脚本")
    notify: Notify = Field(default_factory=Notify)

    @ui_visibility("info.mode")
    def _hide_mode(self) -> UiVisibility:
        # Keep the host enum and its migration for old Chinese mode values.
        return UiVisibility.HIDE

    @ui_visibility("info.plan_id")
    def _hide_plan(self) -> UiVisibility:
        return UiVisibility.HIDE


class OkApConfig(ScriptEntry):
    game: Annotated[
        PcGameBinding,
        ui(
            visibility=lambda entry: (
                UiVisibility.SHOW if entry.run.manage_pc_game else UiVisibility.HIDE
            )
        ),
    ] = Field(default_factory=PcGameBinding)

    class ScriptInfo(ScriptEntry.Info):
        name: str = "ok-ap"

        root_path: Annotated[FolderPath, legacy(group="Info", name="RootPath")] = Field(
            default=None, description="ok-ap 安装目录"
        )

    class Run(ConfigGroup):
        manage_pc_game: bool = Field(default=False, description="由 MAS 启动 PC 游戏")
        failure_replay_enabled: bool = Field(
            default=False, description="失败时保存 OBS 回放"
        )
        timeout_minutes: int = Field(
            default=120, ge=1, le=1440, description="运行时限（分钟）"
        )
        retries: int = Field(default=0, ge=0, le=5, description="失败重试次数")
        daily_limit: int = Field(
            default=0, ge=0, le=99, description="账号每日运行上限（0 为不限）"
        )

    info: ScriptInfo = Field(default_factory=ScriptInfo)

    run: Run = Field(default_factory=Run, description="运行设置")
    users: ConfigCollection[OkApUserConfig] = collection(OkApUserConfig)
