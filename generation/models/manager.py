"""Loads, unloads and schedules local models: at most one resident at a time.

Scheduling rules (deterministic, no background guessing):
- One model resident. Switching models unloads the current one first.
- Before loading, *measured* free RAM minus the model's estimate must stay
  above ``reserve_mb`` (headroom for STT, TTS, the UI bridge and the OS).
- A model idle for ``idle_unload_s`` is unloaded (reap_idle()).
- After ``max_failures`` consecutive load/generation failures a model is
  put in cooldown for ``cooldown_s`` and reported unavailable, so a broken
  model can't add latency to every turn.
- Any generation failure unloads the model; its native state may be bad.
"""
import os
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from .provider import (GenerationParams, InsufficientMemory, Message, ModelError, ModelLoadError,
                       ModelProvider, ModelSpec, ModelUnavailable, ProviderOutput)


def available_ram_mb() -> int | None:
    """Currently available physical memory in MB, or None if unknown."""
    try:
        import psutil  # type: ignore
        return int(psutil.virtual_memory().available // (1024 * 1024))
    except ImportError:
        pass
    if sys.platform.startswith("linux"):
        try:
            with open("/proc/meminfo", encoding="ascii") as f:
                for line in f:
                    if line.startswith("MemAvailable:"):
                        return int(line.split()[1]) // 1024
        except OSError:
            return None
    if sys.platform == "win32":
        import ctypes

        class _MemStatus(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

        status = _MemStatus()
        status.dwLength = ctypes.sizeof(_MemStatus)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            return int(status.ullAvailPhys // (1024 * 1024))
    return None


@dataclass
class ModelStats:
    loads: int = 0
    load_failures: int = 0
    generations: int = 0
    generation_failures: int = 0
    consecutive_failures: int = 0
    cooldown_until: float = 0.0
    last_load_s: float | None = None
    last_generation_s: float | None = None
    last_error: str | None = None
    extra: dict = field(default_factory=dict)


@dataclass
class GenerationInfo:
    model: str
    load_s: float | None            # None when the model was already resident
    generation_s: float
    truncated: bool
    completion_tokens: int | None


class ModelManager:
    def __init__(
        self,
        specs: dict[str, ModelSpec],
        provider_cls: type[ModelProvider],
        *,
        reserve_mb: int = 600,
        idle_unload_s: float = 600.0,
        max_failures: int = 3,
        cooldown_s: float = 300.0,
        ram_probe: Callable[[], int | None] = available_ram_mb,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.specs = dict(specs)
        self.provider_cls = provider_cls
        self.reserve_mb = reserve_mb
        self.idle_unload_s = idle_unload_s
        self.max_failures = max_failures
        self.cooldown_s = cooldown_s
        self.ram_probe = ram_probe
        self.clock = clock
        self.stats = {name: ModelStats() for name in self.specs}
        self._lock = threading.RLock()
        self._provider: ModelProvider | None = None
        self._last_used = 0.0
        self._reaper: threading.Thread | None = None
        self._stop = threading.Event()

    # -- availability -------------------------------------------------

    @property
    def loaded_name(self) -> str | None:
        provider = self._provider
        return provider.spec.name if provider is not None and provider.is_loaded else None

    def unavailable_reason(self, name: str) -> str | None:
        """Why ``name`` can't be used right now (None = usable). RAM is checked separately."""
        spec = self.specs.get(name)
        if spec is None:
            return "unknown model"
        if not self.provider_cls.runtime_available():
            return "runtime not installed"
        if not self.provider_cls.model_available(spec):
            return "model file missing"
        if self.clock() < self.stats[name].cooldown_until:
            return "cooling down after failures"
        return None

    def usable(self) -> list[str]:
        return [n for n in self.specs if self.unavailable_reason(n) is None]

    def fits(self, name: str) -> bool:
        """Planning check: would ``name`` fit once the current model is unloaded?
        Unknown free RAM counts as fitting (the load itself is the final test)."""
        provider = self._provider
        loaded = provider is not None and provider.is_loaded
        if loaded and provider.spec.name == name:
            return True
        free = self.ram_probe()
        if free is None:
            return True
        current = provider.spec.est_ram_mb if loaded else 0
        return free + current - self.specs[name].est_ram_mb >= self.reserve_mb

    # -- lifecycle -----------------------------------------------------

    def acquire(self, name: str) -> tuple[ModelProvider, float | None]:
        """Make ``name`` the resident model. Returns (provider, load seconds or None)."""
        with self._lock:
            reason = self.unavailable_reason(name)
            if reason:
                raise ModelUnavailable(f"{name}: {reason}")
            if self.loaded_name == name:
                return self._provider, None
            self.unload()
            spec = self.specs[name]
            free = self.ram_probe()
            if free is not None and free - spec.est_ram_mb < self.reserve_mb:
                raise InsufficientMemory(
                    f"{name}: needs ~{spec.est_ram_mb} MB + {self.reserve_mb} MB reserve, "
                    f"{free} MB available")
            provider = self.provider_cls(spec)
            t0 = self.clock()
            try:
                provider.load()
            except Exception as exc:
                provider.unload()
                self._record_failure(name, exc, load=True)
                if isinstance(exc, ModelError):
                    raise
                raise ModelLoadError(f"{name}: {type(exc).__name__}: {exc}") from exc
            load_s = self.clock() - t0
            stats = self.stats[name]
            stats.loads += 1
            stats.last_load_s = load_s
            self._provider = provider
            self._last_used = self.clock()
            print(f"[models] loaded {name} in {load_s:.2f}s")
            return provider, load_s

    def unload(self) -> None:
        with self._lock:
            provider, self._provider = self._provider, None
            if provider is not None:
                try:
                    provider.unload()
                finally:
                    print(f"[models] unloaded {provider.spec.name}")

    def generate(self, name: str, messages: list[Message],
                 stop: tuple[str, ...] = ()) -> tuple[ProviderOutput, GenerationInfo]:
        with self._lock:
            provider, load_s = self.acquire(name)
            spec = self.specs[name]
            t0 = self.clock()
            try:
                output = provider.generate(messages, GenerationParams.from_spec(spec, stop))
            except Exception as exc:
                self._record_failure(name, exc, load=False)
                self.unload()  # native state may be inconsistent after a failure
                if isinstance(exc, ModelError):
                    raise
                raise ModelError(f"{name}: {type(exc).__name__}: {exc}") from exc
            elapsed = self.clock() - t0
            stats = self.stats[name]
            stats.generations += 1
            stats.consecutive_failures = 0
            stats.last_generation_s = elapsed
            self._last_used = self.clock()
            return output, GenerationInfo(name, load_s, elapsed, output.truncated,
                                          output.completion_tokens)

    def _record_failure(self, name: str, exc: Exception, load: bool) -> None:
        stats = self.stats[name]
        if load:
            stats.load_failures += 1
        else:
            stats.generation_failures += 1
        stats.consecutive_failures += 1
        stats.last_error = f"{type(exc).__name__}: {exc}"
        if stats.consecutive_failures >= self.max_failures:
            stats.cooldown_until = self.clock() + self.cooldown_s
            stats.consecutive_failures = 0
            print(f"[models] {name} failed {self.max_failures}x; cooling down {self.cooldown_s:.0f}s")

    # -- background scheduling ------------------------------------------

    def reap_idle(self) -> bool:
        """Unload the resident model if idle too long. Returns True if it unloaded."""
        with self._lock:
            if self.loaded_name and self.clock() - self._last_used >= self.idle_unload_s:
                self.unload()
                return True
            return False

    def start_reaper(self, interval_s: float = 30.0) -> None:
        if self._reaper is not None or self.idle_unload_s <= 0:
            return

        def loop():
            while not self._stop.wait(interval_s):
                self.reap_idle()

        self._reaper = threading.Thread(target=loop, name="model-reaper", daemon=True)
        self._reaper.start()

    def preload(self, name: str, background: bool = True) -> None:
        """Warm a model so the first turn doesn't pay the load time. Failures
        are recorded, never raised (the chain still falls back)."""
        def run():
            try:
                if self.fits(name):
                    self.acquire(name)
            except ModelError as exc:
                print(f"[models] preload of {name} skipped: {exc}")

        if background:
            threading.Thread(target=run, name="model-preload", daemon=True).start()
        else:
            run()

    def close(self) -> None:
        self._stop.set()
        self.unload()

    def status(self) -> dict:
        return {
            "loaded": self.loaded_name,
            "available_ram_mb": self.ram_probe(),
            "reserve_mb": self.reserve_mb,
            "runtime_installed": self.provider_cls.runtime_available(),
            "models": {
                name: {
                    "tier": spec.tier,
                    "est_ram_mb": spec.est_ram_mb,
                    "unavailable": self.unavailable_reason(name),
                    "loads": self.stats[name].loads,
                    "generations": self.stats[name].generations,
                    "failures": self.stats[name].load_failures + self.stats[name].generation_failures,
                    "last_load_s": self.stats[name].last_load_s,
                    "last_generation_s": self.stats[name].last_generation_s,
                    "last_error": self.stats[name].last_error,
                }
                for name, spec in self.specs.items()
            },
        }
