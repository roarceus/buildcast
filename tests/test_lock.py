"""Tests for the data update lock."""

import signal
import subprocess
import sys
from pathlib import Path

import pytest

from buildcast import finish_times, ingest
from buildcast.lock import LOCK_PATH, update_lock

HOLD = """
import sys, time
from pathlib import Path
from buildcast.lock import update_lock
with update_lock(Path(sys.argv[1])):
    print("locked", flush=True)
    time.sleep(10)
"""


def test_killed_process_releases_the_lock(tmp_path: Path) -> None:
    path = tmp_path / "update.lock"
    command = [sys.executable, "-c", HOLD, str(path)]
    with subprocess.Popen(command, stdout=subprocess.PIPE, text=True) as process:
        assert process.stdout is not None
        assert process.stdout.readline() == "locked\n"
        with pytest.raises(SystemExit, match="Another data update is running"), update_lock(path):
            pass
        process.send_signal(signal.SIGKILL)
        process.wait()
    with update_lock(path):
        pass


@pytest.mark.parametrize("module", [ingest, finish_times])
def test_second_update_exits_before_it_starts(
    module: object, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = Path.cwd()
    (tmp_path / "configs").symlink_to(root / "configs")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("signal.signal", lambda *_: None)
    with update_lock(), pytest.raises(SystemExit, match="Another data update is running"):
        module.main()  # type: ignore[attr-defined]
    assert [path for path in tmp_path.rglob("*") if path.is_file()] == [tmp_path / LOCK_PATH]
