"""Release readiness check (docs/releasing.md).

    python scripts/release.py                 all checks, including the test suite
    python scripts/release.py --skip-tests    quick check while preparing
    python scripts/release.py --build         also build the wheel into dist/ and inspect it
    python scripts/release.py --allow-dirty   don't require a clean git tree (dry runs)

Exits 0 only when every check passes. It never commits, tags or pushes: it
prints the commands for a maintainer to run.
"""
from __future__ import annotations

import argparse
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import aegis  # noqa: E402

# PEP 440 release or pre-release: 0.5.0, 0.6.0a1, 0.6.0b2, 0.6.0rc1
VERSION_RE = re.compile(r"^\d+\.\d+\.\d+((a|b|rc)\d+)?$")


class Report:
    def __init__(self):
        self.rows: list[tuple[str, bool, str]] = []

    def add(self, name: str, ok: bool, detail: str) -> bool:
        self.rows.append((name, ok, detail))
        print(f"[{'PASS' if ok else 'FAIL'}] {name}: {detail}")
        return ok

    @property
    def ok(self) -> bool:
        return all(ok for _, ok, _ in self.rows)


def changelog_versions(text: str) -> list[str]:
    return re.findall(r"^## \[([^\]]+)\]", text, flags=re.M)


def check_version(r: Report) -> None:
    v = aegis.__version__
    r.add("version format", bool(VERSION_RE.match(v)), f"{v} (PEP 440: X.Y.Z or X.Y.Z(a|b|rc)N)")
    changelog = ROOT / "CHANGELOG.md"
    if not changelog.exists():
        r.add("changelog", False, "CHANGELOG.md is missing")
        return
    released = [x for x in changelog_versions(changelog.read_text(encoding="utf-8"))
                if x.lower() != "unreleased"]
    r.add("changelog entry", bool(released) and released[0] == v,
          f"newest released entry is {released[0] if released else 'none'}; version is {v}")
    from plugins.api import API_VERSION
    r.add("plugin API version", API_VERSION == aegis.API_VERSIONS["plugins"],
          f"plugins.api {API_VERSION} vs aegis.API_VERSIONS {aegis.API_VERSIONS['plugins']}")


def check_license(r: Report) -> None:
    found = [p.name for p in ROOT.iterdir() if p.name.upper().startswith(("LICENSE", "COPYING"))]
    r.add("license", bool(found), ", ".join(found) if found else
          "no LICENSE file: others have no right to use the code. Choose a license first.")


def check_generated(r: Report) -> None:
    from core import settings
    env_ok = (ROOT / ".env.example").read_text(encoding="utf-8") == settings.env_example()
    yaml_ok = (ROOT / "aegis.example.yaml").read_text(encoding="utf-8") == settings.yaml_example()
    table_ok = settings.markdown_table() in (ROOT / "docs" / "configuration.md").read_text(encoding="utf-8")
    r.add("generated files", env_ok and yaml_ok and table_ok,
          "up to date" if env_ok and yaml_ok and table_ok else
          "run `aegis env-example --write` (+ `--yaml`) and update docs/configuration.md")


def git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True).stdout.strip()


def check_git(r: Report, allow_dirty: bool) -> None:
    dirty = git("status", "--porcelain")
    count = len(dirty.splitlines())
    if allow_dirty:
        r.add("git tree", True, f"{count} uncommitted change(s) allowed (--allow-dirty)")
    else:
        r.add("git tree", not dirty, "clean" if not dirty else f"{count} uncommitted change(s)")
    tag = f"v{aegis.__version__}"
    exists = bool(git("tag", "--list", tag))
    r.add("tag", not exists, f"{tag} is free" if not exists else f"{tag} already exists")


def check_tests(r: Report) -> None:
    result = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"],
                            cwd=ROOT, capture_output=True, text=True)
    last = (result.stdout.strip().splitlines() or ["no output"])[-1]
    r.add("tests", result.returncode == 0, last)


def check_build(r: Report) -> None:
    dist = ROOT / "dist"
    dist.mkdir(exist_ok=True)
    result = subprocess.run([sys.executable, "-m", "pip", "wheel", "--no-deps", "--no-build-isolation",
                             "-w", str(dist), str(ROOT)], cwd=ROOT, capture_output=True, text=True)
    for leftover in (ROOT / "build", *ROOT.glob("*.egg-info")):
        shutil.rmtree(leftover, ignore_errors=True)
    if result.returncode != 0:
        r.add("wheel build", False, (result.stderr.strip().splitlines() or ["failed"])[-1])
        return
    wheel = dist / f"aegis_assistant-{aegis.__version__}-py3-none-any.whl"
    if not wheel.exists():
        r.add("wheel build", False, f"expected {wheel.name} in dist/")
        return
    with zipfile.ZipFile(wheel) as zf:
        names = set(zf.namelist())
        metadata = next((zf.read(n).decode() for n in names if n.endswith("METADATA")), "")
    needed = {"aegis/__init__.py", "plugins/api.py", "hal/interfaces.py",
              "generation/models/provider.py", "core/cli.py", "generation/models.yaml",
              "plugins/plugins.yaml"}
    missing = sorted(needed - names)
    # METADATA line endings follow the build platform (CRLF on Windows).
    version_ok = f"Version: {aegis.__version__}" in metadata.splitlines()
    r.add("wheel build", not missing and version_ok,
          f"{wheel.name}: " + ("contents and version OK" if not missing and version_ok else
                               f"missing {missing}" if missing else "METADATA version mismatch"))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check that the tree is ready to release.")
    parser.add_argument("--skip-tests", action="store_true")
    parser.add_argument("--build", action="store_true")
    parser.add_argument("--allow-dirty", action="store_true")
    args = parser.parse_args(argv)

    print(f"Aegis {aegis.__version__} ({aegis.RELEASE_NAME}): release check\n")
    r = Report()
    check_version(r)
    check_license(r)
    check_generated(r)
    check_git(r, args.allow_dirty)
    if not args.skip_tests:
        check_tests(r)
    if args.build:
        check_build(r)

    v = aegis.__version__
    if r.ok:
        print(f"\nReady. To publish (maintainer, by hand):\n"
              f"  git tag -a v{v} -m \"Aegis {v} ({aegis.RELEASE_NAME})\"\n"
              f"  git push origin main v{v}\n"
              f"  then create the release from the tag, pasting the CHANGELOG.md entry for {v}.")
        return 0
    failed = [name for name, ok, _ in r.rows if not ok]
    print(f"\nNot ready: {', '.join(failed)}.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
