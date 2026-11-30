"""A syntax error in any ES module blanks the whole SPA while every API test still passes — guard against it."""
import shutil
import subprocess
from pathlib import Path

import pytest

JS = sorted((Path(__file__).resolve().parent.parent / "static" / "js").rglob("*.js"))


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
@pytest.mark.parametrize("path", JS, ids=lambda p: str(p.relative_to(p.parents[2])))
def test_module_parses(path):
    r = subprocess.run(["node", "--check", "--input-type=module"], input=path.read_bytes(), capture_output=True)
    assert r.returncode == 0, r.stderr.decode()
