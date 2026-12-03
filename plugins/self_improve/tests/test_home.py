"""No test of this plugin reaches the real home's `.nova` (its secrets.env and settings.json):
run alone, the plugin's tests load neither root conftest, so this folder's conftest gives every
test a home of its own and fails a test that opens anything under the real one."""

import os
import pwd
import sys
from pathlib import Path

REAL_NOVA = os.path.join(pwd.getpwuid(os.getuid()).pw_dir, ".nova")


def test_every_test_gets_a_temp_home(tmp_path):
    assert Path.home().is_relative_to(tmp_path)
    assert Path(os.environ["HOME"]).is_relative_to(tmp_path)
    assert Path(os.environ["NOVA_HOME"]).is_relative_to(tmp_path)
    assert not os.environ["NOVA_HOME"].startswith(REAL_NOVA)


def test_the_guard_sees_an_open_under_the_real_nova(real_nova_opens):
    """an audit event only: nothing is opened"""
    path = os.path.join(REAL_NOVA, "secrets.env")
    sys.audit("open", path, "r", 0)
    assert real_nova_opens == [path]
    real_nova_opens.clear()  # else this test's own teardown fails it


def test_the_guard_ignores_other_homes(real_nova_opens, tmp_path):
    (tmp_path / ".nova").mkdir()
    (tmp_path / ".nova" / "secrets.env").write_text("")
    (tmp_path / ".nova" / "secrets.env").read_text()
    assert real_nova_opens == []
