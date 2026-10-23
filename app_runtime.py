"""Paths and child-process commands shared by source and Windows bundles."""
from pathlib import Path
import sys

from history_store import default_history_path

WORKER_SCRIPTS = frozenset({"basel_sunset.py", "weekly_forecast.py", "ensemble_forecast.py"})


def working_directory(source_directory):
    # A frozen bundle may live in a read-only folder. Keep caches and results
    # next to the existing per-user database, never in PyInstaller's resources.
    if getattr(sys, "frozen", False):
        return default_history_path().parent
    return Path(source_directory)


def worker_command(program, arguments):
    program = Path(program)
    if program.name not in WORKER_SCRIPTS:
        raise ValueError(f"Unsupported worker: {program.name}")
    if getattr(sys, "frozen", False):
        worker = Path(sys.executable).with_name("BaselSunsetWorker.exe")
        if not worker.is_file():
            raise FileNotFoundError("找不到后台程序，请完整解压 Windows 下载包。")
        return [str(worker), "--worker", program.name, *arguments]
    return [sys.executable, "-u", str(program), *arguments]
