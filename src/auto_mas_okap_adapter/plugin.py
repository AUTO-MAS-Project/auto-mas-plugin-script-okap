import sys

from auto_mas_core import ScriptAdapterPlugin, ScriptEntry, ScriptTypeDecl, TaskMode
from auto_mas_core.adapters.script import (
    ExecutionSessionCheckContext,
    ExecutionSessionCheckReason,
)
from auto_mas_core.host.utils import is_admin

from .backup import RESTORE_POOL
from .config import OkApConfig, OkApUserConfig
from .expander import OkApExpander


def execution_session_check(
    config: ScriptEntry, context: ExecutionSessionCheckContext
) -> ExecutionSessionCheckReason | None:
    """A child session inherits this user's elevation; a local-user channel does not."""
    if (
        sys.platform == "win32"
        and context.session.kind == "child_session"
        and isinstance(config, OkApConfig)
        and config.info.root_path is not None
        and is_admin()
    ):
        return None
    return "unsupported_config"


class OkApAdapterPlugin(ScriptAdapterPlugin):
    wants = ("obs.save_replay",)
    script_type_key = "OkAp"
    decl = ScriptTypeDecl(
        script_type=OkApConfig,
        user_type=OkApUserConfig,
        expander_class=OkApExpander,
        supported_modes=(TaskMode.AUTO_PROXY,),
        restore_pools=(RESTORE_POOL,),
        execution_session_check=execution_session_check,
    )
