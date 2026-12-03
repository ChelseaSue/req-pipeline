import os
import subprocess
import sys

import pytest

from orchestrator.lock import InstanceLock


def test_second_instance_refused_while_first_alive(tmp_path):
    p = tmp_path / "orchestrator.lock"
    with InstanceLock(p):
        assert p.read_text() == str(os.getpid())
        with pytest.raises(RuntimeError, match="已有编排程序在运行"):
            InstanceLock(p).__enter__()
    assert not p.exists()


def test_stale_lock_from_dead_process_is_taken_over(tmp_path):
    dead = subprocess.Popen([sys.executable, "-c", "pass"])
    dead.wait()
    p = tmp_path / "orchestrator.lock"
    p.write_text(str(dead.pid))
    with InstanceLock(p):
        assert p.read_text() == str(os.getpid())
