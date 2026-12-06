"""Keep isolated test data in the workspace on restricted Windows runners."""

from pathlib import Path
from uuid import uuid4


def pytest_configure(config):
    if config.option.basetemp is None:
        workspace = Path(__file__).resolve().parent.parent
        scratch = workspace / "tmp"
        scratch.mkdir(exist_ok=True)
        # A fresh path avoids deleting any prior user or test data.
        config.option.basetemp = scratch / f"pytest-{uuid4().hex}"
