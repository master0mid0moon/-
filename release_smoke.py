"""Offline release checks run inside the actual Windows GUI executable."""
import json
from pathlib import Path
import queue
import ssl
import subprocess
import tempfile
import traceback
from datetime import datetime
from zoneinfo import ZoneInfo


def smoke_test(report_path):
    report = {"ok": False, "checks": []}
    root = None
    store = None
    try:
        import tkinter as tk
        import launch_gui
        from app_runtime import worker_command
        from history_store import HistoryStore
        from scoring_profiles import ProfileStore, default_profile
        from formula_reference import reference_text

        today = datetime.now(ZoneInfo("Europe/Zurich")).date()
        report["checks"].append("Bundled Europe/Zurich timezone")
        ssl.create_default_context()
        report["checks"].append("TLS support")
        with tempfile.TemporaryDirectory(prefix="basel-release-") as temporary:
            directory = Path(temporary)
            store = HistoryStore(directory / "history.sqlite3")
            profiles = ProfileStore(directory / "profiles")
            assert profiles.load_active()["profile_sha256"] == default_profile()["profile_sha256"]
            assert len(reference_text()) > 1000
            report["checks"].append("SQLite, profiles and formula resources")
            root = tk.Tk()
            app = launch_gui.SunsetApp(root, store=store)
            root.update_idletasks()
            root.update()
            assert len(app.tabs.tabs()) == 8
            for tab in app.tabs.tabs():
                app.tabs.select(tab)
                root.update_idletasks()
            report["checks"].append("Real Tk GUI: all eight tabs construct and render")

            for name in ("basel_sunset.py", "weekly_forecast.py", "ensemble_forecast.py"):
                command = worker_command(launch_gui.BASE / name, ["--help"])
                result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8",
                                        errors="replace", cwd=directory, timeout=45,
                                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                assert result.returncode == 0, result.stderr
                assert "usage:" in result.stdout, result.stdout
            report["checks"].append("All three packaged forecast workers and their CLI output")

            # Exercise the very same Popen/queue route used by the forecast button.
            # No API request: a deliberately empty cache must produce no score.
            output = directory / "offline-result"
            arguments = ["predict", "--date", today.isoformat(), "--models", "icon_d2",
                         "--offline", "--cache-dir", str(directory / "empty-cache"),
                         "--output", str(output)]
            app._worker(launch_gui.BASE / "basel_sunset.py", arguments, output)
            events = []
            while True:
                try:
                    events.append(app.events.get_nowait())
                except queue.Empty:
                    break
            assert any(e[0] == "done" and e[1] == 2 for e in events), events
            assert not any(e[0] == "error" for e in events), events
            summary = json.loads((output / "summary.json").read_text(encoding="utf-8"))
            assert summary["results"][0]["score"] is None
            report["checks"].append("GUI worker pipe, UTF-8 logs, offline output and missing-data abstention")
            root.destroy()
            root = None
            store.close()
            store = None
        report["ok"] = True
    except Exception:
        report["error"] = traceback.format_exc()
    finally:
        if store is not None:
            store.close()
        if root is not None:
            root.destroy()
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0 if report["ok"] else 1
