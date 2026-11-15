"""Versioning and release: one version source, the public namespace, the
deprecation mechanism, data-format compatibility and the release checks."""
import importlib
import importlib.util
import json
import re
import subprocess
import sys
import tomllib
import warnings
from pathlib import Path

import pytest

import aegis

ROOT = Path(__file__).resolve().parent.parent


def load_release_script():
    spec = importlib.util.spec_from_file_location("aegis_release_script", ROOT / "scripts" / "release.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ------------------------------------------------------------ version

def test_single_version_source_and_format():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert "version" not in project["project"] and "version" in project["project"]["dynamic"]
    assert project["tool"]["setuptools"]["dynamic"]["version"] == {"attr": "aegis.__version__"}
    assert re.fullmatch(r"\d+\.\d+\.\d+((a|b|rc)\d+)?", aegis.__version__)


def test_changelog_has_an_entry_for_this_version():
    text = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    versions = re.findall(r"^## \[([^\]]+)\]", text, flags=re.M)
    assert versions[0] == "Unreleased"
    assert versions[1] == aegis.__version__


def test_api_versions_match_the_code():
    from plugins.api import API_VERSION
    assert aegis.API_VERSIONS["plugins"] == API_VERSION
    assert set(aegis.API_VERSIONS) == {"plugins", "hardware", "models", "config", "bridge"}


def test_version_is_visible_everywhere(capsys, tmp_path):
    from core import cli
    with pytest.raises(SystemExit):
        cli.main(["--version"])
    assert capsys.readouterr().out.strip() == f"Aegis {aegis.__version__} ({aegis.RELEASE_NAME})"
    from aegis_bridge import AegisBridge
    from tests.fakes import offline_planner
    planner = offline_planner(str(tmp_path / "m.json"))
    assert AegisBridge(planner).version_state()["version"] == aegis.__version__
    assert planner.provider_info()["aegis_version"] == aegis.__version__


# ------------------------------------------------------------ public namespace

@pytest.mark.parametrize("public,internal", [
    ("aegis.plugins", "plugins.api"),
    ("aegis.hardware", "hal.interfaces"),
    ("aegis.models", "generation.models.provider"),
    ("aegis.config", "core.settings"),
])
def test_public_modules_reexport_the_internal_objects(public, internal):
    pub, inner = importlib.import_module(public), importlib.import_module(internal)
    for name in pub.__all__:
        assert hasattr(pub, name), f"{public}.{name} missing"
        if hasattr(inner, name):
            assert getattr(pub, name) is getattr(inner, name)


def test_importing_aegis_does_not_load_the_core():
    code = "import aegis, sys; print(aegis.__version__, 'brain' in sys.modules, 'plugins' in sys.modules)"
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True).stdout
    assert out.split() == [aegis.__version__, "False", "False"]


def test_examples_use_only_the_public_namespace():
    for path in (ROOT / "examples").rglob("*.py"):
        imports = re.findall(r"^from (\S+) import", path.read_text(encoding="utf-8"), flags=re.M)
        internal = [m for m in imports if m.split(".")[0] in
                    ("plugins", "hal", "generation", "core", "brain", "language")]
        assert not internal, f"{path.name} imports internal modules: {internal}"


# ------------------------------------------------------------ deprecation

def test_deprecated_function_warns_with_removal_version():
    from core import deprecation
    from brain.mind_loader import load_mind
    deprecation._warned.discard("brain.mind_loader.load_mind")
    with pytest.warns(DeprecationWarning, match=r"since Aegis 0\.5\.0 and will be removed in 0\.6\.0"):
        assert load_mind() == ""
    assert load_mind.__deprecated__["alternative"].startswith("brain.mind.Mind")


def test_deprecations_in_code_are_listed_in_the_changelog():
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    deprecated_section = changelog.split("### Deprecated", 1)[1].split("###", 1)[0]
    for path in list((ROOT / "brain").rglob("*.py")) + list((ROOT / "core").rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        for match in re.finditer(r"@deprecated\(since=\"([^\"]+)\", removal=\"([^\"]+)\"", text):
            module = ".".join(path.relative_to(ROOT).with_suffix("").parts)
            func = re.search(r"def (\w+)", text[match.end():]).group(1)
            assert f"{module}.{func}" in deprecated_section, f"{module}.{func} not in CHANGELOG"


# ------------------------------------------------------------ data compatibility

def test_memory_file_gets_a_schema_version(tmp_path):
    from brain.memory import SCHEMA_VERSION, Memory
    path = tmp_path / "memory.json"
    path.write_text(json.dumps({"users": {"sam": {"turns": [], "facts": {"name": "Sam"},
                                                  "identity": {"user_id": "usr_1", "display_name": "Sam",
                                                               "credentials": {}}}},
                                "last_user": "sam"}), encoding="utf-8")
    Memory(path=str(path))                                   # loading an older file upgrades it
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["schema_version"] == SCHEMA_VERSION == 1
    assert data["users"]["sam"]["facts"]["name"] == "Sam"   # nothing else lost


def test_memory_from_a_newer_aegis_is_never_overwritten(tmp_path, capsys):
    from brain.memory import Memory
    path = tmp_path / "memory.json"
    original = {"schema_version": 99, "users": {"sam": {"turns": [], "facts": {"name": "Sam"},
                                                        "identity": {"user_id": "usr_1"},
                                                        "future_field": [1, 2]}},
                "last_user": None, "something_new": True}
    path.write_text(json.dumps(original), encoding="utf-8")
    memory = Memory(path=str(path))
    assert memory.read_only and "written by a newer Aegis" in capsys.readouterr().out
    memory.get_user("Sam").add_turn("user", "hello")         # would normally save
    assert json.loads(path.read_text(encoding="utf-8")) == original
    from brain.memory import repair
    with pytest.raises(SystemExit, match="newer Aegis"):      # the repair tool refuses too
        repair(str(path), ["sam"])
    assert json.loads(path.read_text(encoding="utf-8")) == original


# ------------------------------------------------------------ release check

def test_release_checks_individually(tmp_path, monkeypatch):
    release = load_release_script()
    r = release.Report()
    release.check_version(r)
    assert all(ok for _, ok, _ in r.rows), r.rows
    r = release.Report()
    release.check_generated(r)
    assert r.ok
    monkeypatch.setattr(release, "ROOT", tmp_path)          # a tree without a license
    r = release.Report()
    release.check_license(r)
    assert not r.ok and "Choose a license" in r.rows[0][2]
    (tmp_path / "LICENSE").write_text("license text")
    r = release.Report()
    release.check_license(r)
    assert r.ok


def test_release_check_reports_and_exits_nonzero_when_not_ready(monkeypatch, tmp_path, capsys):
    release = load_release_script()
    monkeypatch.setattr(release, "check_license",
                        lambda r: r.add("license", False, "no LICENSE file"))
    assert release.main(["--skip-tests", "--allow-dirty"]) == 1
    out = capsys.readouterr().out
    assert "[FAIL] license" in out and "Not ready: license." in out
    assert "git tag" not in out                               # no publish steps when not ready
