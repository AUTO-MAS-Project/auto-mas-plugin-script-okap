import os
import sys
from importlib.util import find_spec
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

sys.path[:0] = [str(host), str(host / "plugins/auto_mas_core/src")]
if os.environ.get("OKAP_TEST_INSTALLED_WHEEL") == "1":
    spec = find_spec("auto_mas_okap_adapter")
    if (
        not spec
        or not spec.origin
        or Path(spec.origin).resolve().is_relative_to(project / "src")
    ):
        raise pytest.UsageError("Expected the installed OK-AP wheel.")
else:
    sys.path.insert(0, str(project / "src"))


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
