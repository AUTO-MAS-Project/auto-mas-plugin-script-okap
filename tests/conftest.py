import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

project = Path(__file__).resolve().parents[1]
host = Path(
    os.environ.get("AUTO_MAS_HOST_SOURCE", project.parent / "AUTO-MAS-contribution")
).resolve()
if not (host / "plugins/auto_mas_core/src").is_dir():
    raise pytest.UsageError(
        "Set AUTO_MAS_HOST_SOURCE to a compatible AUTO-MAS checkout."
    )

sys.path[:0] = [
    str(project / "src"),
    str(host),
    str(host / "plugins/auto_mas_core/src"),
]


def pytest_sessionstart(session):
    original = Path.cwd()
    workdir = TemporaryDirectory(prefix="mas-okap-tests-")

    def cleanup():
        from loguru import logger

        logger.remove()
        os.chdir(original)
        workdir.cleanup()

    session.config.add_cleanup(cleanup)
    os.chdir(workdir.name)
