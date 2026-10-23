"""PyInstaller entry point; only the console worker executes forecast commands."""
import os
from pathlib import Path
import sys


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    # Windowed Python has no standard streams. The separate console worker has
    # real redirected streams, so progress and errors still reach the GUI log.
    for name in ("stdout", "stderr"):
        stream = getattr(sys, name)
        if stream is None:
            setattr(sys, name, open(os.devnull, "w", encoding="utf-8"))
        elif hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
    if argv[:1] == ["--worker"]:
        import basel_sunset
        import weekly_forecast
        import ensemble_forecast
        runners = {"basel_sunset.py": basel_sunset.main,
                   "weekly_forecast.py": weekly_forecast.main,
                   "ensemble_forecast.py": ensemble_forecast.main}
        if len(argv) < 2 or argv[1] not in runners:
            print("Unknown forecast worker", file=sys.stderr)
            return 2
        return runners[argv[1]](argv[2:])
    if argv[:1] == ["--smoke-test"] and len(argv) == 2:
        from release_smoke import smoke_test
        return smoke_test(Path(argv[1]))
    if argv:
        print("Unsupported arguments", file=sys.stderr)
        return 2
    from launch_gui import main as gui_main
    gui_main()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
