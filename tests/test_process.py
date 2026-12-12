import os
import signal
import subprocess
from unittest.mock import MagicMock

import pytest

from atlaseval.adapters.process import invoke


@pytest.mark.skipif(os.name != "posix", reason="POSIX supervisor signals")
@pytest.mark.parametrize("cleanup", ["finished", "hung", "disabled"])
def test_timeout_stays_a_timeout_during_teardown(tmp_path, monkeypatch, cleanup):
    child = MagicMock(returncode=None, pid=12345)
    popen = MagicMock()
    popen.return_value.__enter__.return_value = child
    monkeypatch.setattr(subprocess, "Popen", popen)
    kill_group = MagicMock()
    monkeypatch.setattr(os, "killpg", kill_group)
    deadline = subprocess.TimeoutExpired("harbor", 10)

    def communicate(*args, timeout):
        if timeout == 10:
            raise deadline
        assert timeout == 30
        child.terminate.assert_called_once_with()
        if cleanup == "hung":
            raise subprocess.TimeoutExpired("harbor", 30)
        child.returncode = 0
        return b"late result", None

    child.communicate.side_effect = communicate
    with pytest.raises(subprocess.TimeoutExpired) as exc:
        invoke(["harbor"], tmp_path, 10, {}, terminate_grace=0 if cleanup == "disabled" else 30)
    assert exc.value is deadline
    assert child.terminate.call_count == int(cleanup != "disabled")
    if cleanup == "finished":
        kill_group.assert_not_called()
    else:
        kill_group.assert_called_once_with(child.pid, signal.SIGKILL)
        child.wait.assert_called_once_with()
