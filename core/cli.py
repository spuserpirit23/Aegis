"""The `aegis` command.

    aegis start [-e rover] [--cli] [--script FILE]   start Aegis (foreground)
    aegis stop                                       stop the running instance
    aegis status                                     is it running? which body?
    aegis doctor [--hardware] [--report FILE]        check the installation
    aegis config [--json]                            effective settings and where each came from
    aegis env-example [--write] [--yaml]             regenerate .env.example / aegis.example.yaml
    aegis logs [-n 50]                               show the end of the application log
    aegis embodiments | plugins                      list what is available
    aegis models fetch | bench [args...]             download / benchmark local models
    aegis release-check [--skip-tests] [--build]     is the tree ready to tag a release?
    aegis --version

Run it as `aegis` after `pip install -e .`, or `python -m core.cli`, or with
the aegis.bat / ./aegis.sh wrappers that use the project's .venv.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

from . import doctor, runtime
from . import settings as settings_mod
from .settings import PROJECT_DIR


def cmd_start(args) -> int:
    import main
    return main.main([*(["--embodiment", args.embodiment] if args.embodiment else []),
                      *(["--cli"] if args.cli else []),
                      *(["--no-godot"] if args.no_godot else []),
                      *(["--script", args.script] if args.script else [])])


def cmd_stop(args) -> int:
    ok, detail = runtime.stop(timeout_s=args.timeout)
    print(detail)
    return 0 if ok else 1


def cmd_status(args) -> int:
    st = runtime.status()
    if args.json:
        print(json.dumps(st, indent=2, default=str))
    elif not st.get("running"):
        print(f"Aegis is not running ({st.get('detail')}).")
    else:
        print(f"Aegis is running: pid {st['pid']}, embodiment {st['embodiment']}, ui {st['ui']}")
        if st.get("bridge"):
            print(f"  bridge: {st['bridge']}")
    return 0 if st.get("running") else 1


def cmd_doctor(args) -> int:
    checks, s = doctor.run(hardware=args.hardware)
    print(doctor.format_checks(checks))
    if args.report:
        Path(args.report).write_text(json.dumps(doctor.report(checks, s), indent=2, default=str),
                                     encoding="utf-8")
        print(f"report written to {args.report} (secrets masked, no conversation data)")
    return 1 if any(c.status == doctor.FAIL for c in checks) else 0


def cmd_config(args) -> int:
    s = settings_mod.load()
    public = s.public()
    if args.json:
        print(json.dumps({"settings": public, "issues": [i.__dict__ for i in s.issues]}, indent=2,
                         default=str))
        return 1 if s.errors else 0
    section = None
    for key, row in public.items():
        if row["section"] != section:
            section = row["section"]
            print(f"\n[{section}]")
        value = "" if row["value"] is None else row["value"]
        print(f"  {key:24} = {value!s:32} ({row['source']}; {row['env']})")
    for issue in s.issues:
        print(f"\n{issue.level.upper()}: {issue.message}")
    return 1 if s.errors else 0


def cmd_env_example(args) -> int:
    text = settings_mod.yaml_example() if args.yaml else settings_mod.env_example()
    if args.write:
        target = PROJECT_DIR / ("aegis.example.yaml" if args.yaml else ".env.example")
        target.write_text(text, encoding="utf-8")
        print(f"wrote {target.name}")
    else:
        print(text, end="")
    return 0


def cmd_logs(args) -> int:
    from .logging_setup import log_file_from
    path = log_file_from(settings_mod.load())
    if path is None or not path.exists():
        print("no log file yet (it is created when Aegis starts)")
        return 1
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    print("\n".join(lines[-args.lines:]))
    return 0


def cmd_embodiments(args) -> int:
    from hal import available_profiles, load_embodiment
    selected = str(settings_mod.load().get("embodiment"))
    for name in available_profiles():
        try:
            body = load_embodiment(name)
            tag = " *" if name == selected else ""
            sim = " (simulated)" if body.simulated else ""
            print(f"{name}{tag}{sim}: ui {body.ui}; "
                  f"{', '.join(sorted(body.capabilities())) or 'no hardware capabilities'}")
        except ValueError as exc:
            print(f"{name}: INVALID: {exc}")
    return 0


def cmd_plugins(args) -> int:
    from plugins.registry import PluginRegistry, load_plugins_config
    cfg = load_plugins_config()
    registry = PluginRegistry(cfg)
    registry.discover()
    for name, record in sorted(registry.records.items()):
        if record.cls is None:
            print(f"{name}: REJECTED: {record.error}")
            continue
        m = record.cls.manifest
        state = "enabled" if cfg.entry(name).get("enabled") else "disabled"
        print(f"{name} {m.version} [{state}]: {m.description}")
        print(f"    capabilities: {', '.join(sorted(m.capabilities)) or 'none'}"
              + (f"; secrets: {', '.join(m.secrets)}" if m.secrets else ""))
    return 0


def cmd_models(args) -> int:
    script = {"fetch": "fetch_models.py", "bench": "bench_models.py"}[args.action]
    return subprocess.call([sys.executable, str(PROJECT_DIR / "scripts" / script), *args.rest],
                           cwd=PROJECT_DIR)


def cmd_release_check(args) -> int:
    flags = [f for f, on in (("--skip-tests", args.skip_tests), ("--build", args.build),
                             ("--allow-dirty", args.allow_dirty)) if on]
    return subprocess.call([sys.executable, str(PROJECT_DIR / "scripts" / "release.py"), *flags],
                           cwd=PROJECT_DIR)


def build_parser() -> argparse.ArgumentParser:
    import aegis
    parser = argparse.ArgumentParser(prog="aegis", description="Aegis assistant framework.")
    parser.add_argument("--version", action="version",
                        version=f"Aegis {aegis.__version__} ({aegis.RELEASE_NAME})")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("start", help="start Aegis in the foreground")
    p.add_argument("--embodiment", "-e")
    p.add_argument("--cli", action="store_true")
    p.add_argument("--no-godot", action="store_true", help="web UI only (no Godot window)")
    p.add_argument("--script")
    p.set_defaults(func=cmd_start)
    p = sub.add_parser("stop", help="stop the running instance")
    p.add_argument("--timeout", type=float, default=15.0)
    p.set_defaults(func=cmd_stop)
    p = sub.add_parser("status", help="show the running instance")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_status)
    p = sub.add_parser("doctor", help="check the installation")
    p.add_argument("--hardware", action="store_true", help="also start and probe devices")
    p.add_argument("--report", help="write a JSON report (secrets masked)")
    p.set_defaults(func=cmd_doctor)
    p = sub.add_parser("config", help="show effective settings")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_config)
    p = sub.add_parser("env-example", help="print or write .env.example")
    p.add_argument("--write", action="store_true")
    p.add_argument("--yaml", action="store_true", help="aegis.example.yaml instead")
    p.set_defaults(func=cmd_env_example)
    p = sub.add_parser("logs", help="show the end of the log")
    p.add_argument("-n", "--lines", type=int, default=50)
    p.set_defaults(func=cmd_logs)
    sub.add_parser("embodiments", help="list embodiment profiles").set_defaults(func=cmd_embodiments)
    sub.add_parser("plugins", help="list plugins").set_defaults(func=cmd_plugins)
    p = sub.add_parser("release-check", help="verify the tree is ready to tag a release")
    p.add_argument("--skip-tests", action="store_true")
    p.add_argument("--build", action="store_true", help="also build and inspect the wheel")
    p.add_argument("--allow-dirty", action="store_true", help="rehearsal: uncommitted changes OK")
    p.set_defaults(func=cmd_release_check)
    p = sub.add_parser("models", help="fetch or benchmark local models")
    p.add_argument("action", choices=["fetch", "bench"])
    p.add_argument("rest", nargs=argparse.REMAINDER)
    p.set_defaults(func=cmd_models)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
