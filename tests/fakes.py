"""Shared test doubles: an offline planner and a scriptable fake Gemini client."""
import os
from types import SimpleNamespace
from unittest.mock import patch

from brain.memory import Memory


def offline_planner(path):
    from brain.planner import Planner

    with patch("brain.planner.load_env_file", return_value={}), \
            patch.dict(os.environ, {"AEGIS_EMOTION_PROVIDER": "rule"}):
        os.environ.pop("GEMINI_API_KEY", None)
        return Planner(Memory(path=path))


def call(name, call_id="c1", **arguments):
    return SimpleNamespace(type="function_call", name=name, id=call_id, arguments=arguments)


class FakeClient:
    """Stands in for genai.Client. Each create() pops the next scripted
    response: a string (final text), a list of function-call steps, or an
    exception to raise."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []
        self.interactions = self

    def create(self, **kwargs):
        self.calls.append(kwargs)
        nxt = self.responses.pop(0) if self.responses else "ok"
        if isinstance(nxt, BaseException):
            raise nxt
        n = len(self.calls)
        if isinstance(nxt, list):
            return SimpleNamespace(id=f"i{n}", steps=nxt, output_text="")
        return SimpleNamespace(id=f"i{n}", steps=[], output_text=nxt)

    def function_results(self, index=-1):
        return self.calls[index]["input"]


def online_planner(path, client):
    planner = offline_planner(path)
    planner.client = client
    return planner


# ------------------------------------------------------------ local models

class FakeModelRuntime:
    """A scriptable stand-in for llama.cpp. ``replies`` maps model name to a
    string, a callable(messages) -> str, or an exception (raised on generate).
    ``load_errors`` maps model name to an exception raised on load. Every
    load/unload/generate is recorded in ``log``; ``calls`` keeps the messages."""

    def __init__(self, replies=None, load_errors=None, installed=True):
        self.replies = dict(replies or {})
        self.load_errors = dict(load_errors or {})
        self.installed = installed
        self.log: list[tuple[str, str]] = []
        self.calls: list[tuple[str, list]] = []
        self.provider_cls = self._make_provider_cls()

    def _make_provider_cls(self):
        from generation.models.provider import ModelProvider, ProviderOutput

        runtime = self

        class FakeProvider(ModelProvider):
            @classmethod
            def runtime_available(cls):
                return runtime.installed

            def __init__(self, spec):
                super().__init__(spec)
                self._loaded = False

            @property
            def is_loaded(self):
                return self._loaded

            def load(self):
                runtime.log.append(("load", self.spec.name))
                error = runtime.load_errors.get(self.spec.name)
                if error is not None:
                    raise error
                self._loaded = True

            def unload(self):
                if self._loaded:
                    runtime.log.append(("unload", self.spec.name))
                self._loaded = False

            def generate(self, messages, params):
                runtime.log.append(("generate", self.spec.name))
                runtime.calls.append((self.spec.name, messages))
                reply = runtime.replies.get(self.spec.name, "Okay.")
                if isinstance(reply, BaseException):
                    raise reply
                text = reply(messages) if callable(reply) else reply
                return ProviderOutput(text, completion_tokens=len(text.split()))

        return FakeProvider

    def generated_by(self):
        return [name for event, name in self.log if event == "generate"]


SMALL, LARGE = "qwen2.5-0.5b", "qwen2.5-1.5b"


def write_models_config(tmp_dir, *, files=(SMALL, LARGE), reserve_mb=600, preload=""):
    """A models.yaml (from the real one) pointing at fake weight files in tmp_dir."""
    import yaml

    from generation.models.config import DEFAULT_CONFIG

    with open(DEFAULT_CONFIG, encoding="utf-8") as f:
        raw = yaml.safe_load(f)
    raw.update(models_dir=str(tmp_dir), reserve_mb=reserve_mb, preload=preload, idle_unload_s=0)
    for name in files:
        with open(os.path.join(tmp_dir, raw["models"][name]["file"]), "wb") as f:
            f.write(b"GGUF fake")
    path = os.path.join(tmp_dir, "models.yaml")
    with open(path, "w", encoding="utf-8") as f:
        yaml.safe_dump(raw, f, allow_unicode=True)
    return path


def local_planner(path, runtime, tmp_dir, *, client=None, ram_mb=8000, **config):
    """A planner whose local backend runs on FakeModelRuntime (real config,
    selector, manager and prompt building; only the runtime is fake)."""
    from generation.models import build_manager as real_build_manager

    config_path = write_models_config(tmp_dir, **config)
    with patch.dict(os.environ, {"AEGIS_LOCAL_MODELS": "1", "AEGIS_MODELS_CONFIG": config_path}), \
            patch("brain.planner.build_manager",
                  lambda cfg: real_build_manager(cfg, runtime.provider_cls,
                                                 ram_probe=lambda: ram_mb)):
        planner = offline_planner(path)
    if client is not None:
        planner.client = client
    return planner
