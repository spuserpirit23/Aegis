"""Start Aegis in one embodiment.

    python main.py                         desktop: bridge + Godot UI (default)
    python main.py --cli                   same body, keyboard/voice in the terminal
    python main.py --embodiment rover      simulated rover (see embodiments/)
    python main.py --embodiment rover --script commands.txt   headless, scripted
    python main.py --list-embodiments

The cognitive core (Planner) is the same in every embodiment; the profile
chooses the voice devices, actuators, sensors and user interface.
AEGIS_EMBODIMENT sets the default profile.
"""
import argparse
import logging
import signal
import sys
from pathlib import Path

from brain.memory import Memory
from brain.planner import Planner
from core import runtime
from core import settings as settings_mod
from core.logging_setup import configure_logging, log_file_from
from hal import available_profiles, load_embodiment
from hal.ui import find_godot as _find_godot  # noqa: F401  (kept for older imports)
from hal.ui import make_ui

log = logging.getLogger("aegis")


def build_planner(embodiment=None, memory_path: str = "memory.json") -> Planner:
    memory = Memory(path=memory_path)
    return Planner(memory, embodiment=embodiment)


def _sigterm_to_interrupt(signum, frame):
    # `aegis stop` (or a service manager) sends SIGTERM: shut down the same
    # way as Ctrl+C, so plugins stop, motion halts and models unload.
    raise KeyboardInterrupt


def run(embodiment_name: str | None = None, force_cli: bool = False,
        script: str | None = None, no_godot: bool = False) -> int:
    settings = settings_mod.load()
    if settings.errors:
        for issue in settings.errors:
            print(f"Configuration error: {issue.message}")
        print("Fix .env / aegis.yaml (see .env.example), or run `aegis doctor`.")
        return 2
    settings_mod.apply(settings)
    log_path = configure_logging(settings.get("log_level", "INFO"), log_file_from(settings))
    try:
        embodiment = load_embodiment(embodiment_name or settings.get("embodiment"))
    except ValueError as exc:
        print(f"Can't load embodiment: {exc}")
        return 2
    if force_cli:
        embodiment.ui = "cli"
    if no_godot:
        embodiment.settings["launch_godot"] = False   # web UI at /ui/ only
    lines = None
    if script:
        lines = Path(script).read_text(encoding="utf-8").splitlines()

    print(f"Embodiment: {embodiment.name}{' (simulated)' if embodiment.simulated else ''} "
          f"| capabilities: {', '.join(sorted(embodiment.capabilities())) or 'none'}")
    log.info("starting: embodiment=%s ui=%s log=%s", embodiment.name, embodiment.ui, log_path)
    if threading_is_main():
        signal.signal(signal.SIGTERM, _sigterm_to_interrupt)
    runtime.write_pid(embodiment.name, "headless" if lines is not None else embodiment.ui)
    for problem in embodiment.start():
        print(f"[hal] {problem}")
    planner = None
    try:
        planner = build_planner(embodiment, str(settings.get("memory_path", "memory.json")))
        make_ui(embodiment, lines).run(planner)
    except KeyboardInterrupt:
        print("\nshutting down.")
    finally:
        if planner is not None:
            planner.close()        # stops plugins and unloads local models
        embodiment.stop()          # halts motion, then shuts devices down
        runtime.clear_pid()
        log.info("stopped cleanly")
    return 0


def threading_is_main() -> bool:
    import threading
    return threading.current_thread() is threading.main_thread()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Start Aegis.")
    parser.add_argument("--embodiment", "-e", help="profile name in embodiments/ or a .yaml path")
    parser.add_argument("--cli", action="store_true", help="use the terminal instead of the UI")
    parser.add_argument("--no-godot", action="store_true",
                        help="don't launch the Godot UI; use the web UI link instead")
    parser.add_argument("--script", help="run these lines headless (one utterance per line)")
    parser.add_argument("--list-embodiments", action="store_true")
    args = parser.parse_args(argv)
    if args.list_embodiments:
        print("\n".join(available_profiles()))
        return 0
    return run(args.embodiment, force_cli=args.cli, script=args.script, no_godot=args.no_godot)


if __name__ == "__main__":
    sys.exit(main())
