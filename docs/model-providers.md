# Custom model provider guide

Aegis's local models run through a **model provider**: one class that knows
how to load, run and unload a model in a particular runtime. The built-in
provider is in-process llama.cpp (`generation/models/llama_cpp.py`). Write
your own to use another runtime, such as Ollama, a llama.cpp server, MLC or
an NPU SDK, without touching the model manager, the task router or the
generation chain.

The tested reference is
[`examples/ollama_provider/ollama_provider.py`](../examples/ollama_provider/ollama_provider.py).

## What the rest of Aegis does for you

Your provider handles one model. The `ModelManager` and `ModelSelector`
handle everything around it:

- **Choosing a model:** deterministic task routing. Simple tasks get the small
  model; complex and Hindi tasks get the large one. A loaded model that's good
  enough is kept rather than swapped.
- **Residency:** one model resident at a time. Switching unloads the current
  one first.
- **Memory:** a free-RAM check with a reserve before loading (`est_ram_mb`,
  `reserve_mb`).
- **Idle unload and preload.**
- **Failure handling:** after repeated failures a model is benched for a
  cooldown, and a failed generation unloads the model.
- **Reply checks:** wrong script, or the base model claiming a foreign
  identity, make the chain fall through to the next backend.

## Implement the interface

```python
from aegis.models import (GenerationParams, GenerationTimeout, ModelError,
                                        ModelLoadError, ModelProvider, ModelSpec, ProviderOutput)

class MyRuntimeProvider(ModelProvider):
    def __init__(self, spec: ModelSpec):
        super().__init__(spec)          # self.spec: name, path, n_ctx, limits, extra{...}
        self._model = None

    @classmethod
    def runtime_available(cls) -> bool:
        # Cheap check that the library/binary exists. No loading.
        import importlib.util
        return importlib.util.find_spec("my_runtime") is not None

    @classmethod
    def model_available(cls, spec: ModelSpec) -> bool:
        # Default: spec.path is a file. Override if models aren't local files.
        return super().model_available(spec)

    def load(self) -> None:
        try:
            import my_runtime
            self._model = my_runtime.load(self.spec.path, context=self.spec.n_ctx)
        except Exception as exc:
            raise ModelLoadError(f"{type(exc).__name__}: {exc}") from exc

    def unload(self) -> None:
        model, self._model = self._model, None
        if model is not None:
            model.close()               # free native memory now, not at GC time

    @property
    def is_loaded(self) -> bool:
        return self._model is not None

    def generate(self, messages, params: GenerationParams) -> ProviderOutput:
        # messages: [{"role": "system"|"user"|"assistant", "content": str}, ...]
        try:
            text = self._model.chat(messages, max_tokens=params.max_tokens,
                                    temperature=params.temperature, top_p=params.top_p,
                                    stop=list(params.stop), timeout=params.timeout_s)
        except TimeoutError as exc:
            raise GenerationTimeout(str(exc)) from exc
        except Exception as exc:
            raise ModelError(f"{type(exc).__name__}: {exc}") from exc
        return ProviderOutput(text.strip())
```

Contract details:

| Method | Must | Must not |
|---|---|---|
| `runtime_available` | be fast; return False when the runtime isn't installed | load anything |
| `model_available` | say whether this model could load | contact a server for minutes |
| `load` | raise `ModelLoadError` on any failure | leave half-loaded state |
| `unload` | free memory; be safe to call twice | raise |
| `generate` | respect `params.timeout_s` (raise `GenerationTimeout`, or return complete sentences with `truncated=True`); raise `ModelError` otherwise | return partial words or sentences |

The manager serializes calls: a provider is never used from two threads at once.

## Select it in the models config

```yaml
# generation/models.yaml, or a copy pointed to by AEGIS_MODELS_CONFIG
runtime: "my_package.my_runtime:MyRuntimeProvider"     # importable module
# or:    "providers/my_runtime.py:MyRuntimeProvider"   # file, relative to the project root
models:
  qwen2.5-1.5b:
    file: qwen2.5-1.5b.mybin     # becomes spec.path (models_dir/file); defaults to the model name
    tier: 2
    est_ram_mb: 1300
    my_option: 42                # unknown keys arrive in spec.extra
```

A bad `runtime` (not importable, or not a `ModelProvider` subclass) disables
local models with a message at startup. The rest of Aegis keeps working.

## Measure, then set the numbers

`est_ram_mb`, `max_tokens` and `timeout_s` decide whether and how a model
runs. Measure on the target machine:

```bash
aegis models bench           # built-in llama.cpp provider
```

For your own provider, time `load()` and `generate()` against the same
prompts, and record peak memory (`psutil.Process().memory_info().rss`). If the
runtime holds weights in another process, as Ollama does, Aegis can't see that
memory: lower `est_ram_mb` and raise `reserve_mb` instead.

## Test it

Fake the runtime, and run the real manager and selector over it. Copy the
`FakeModelRuntime` pattern from `tests/fakes.py`, or the Ollama example's
tests in `tests/test_examples.py`:

```python
from generation.models import build_manager, load_config
config = load_config("my_models.yaml")
manager, selector = build_manager(config, ram_probe=lambda: 8000)
output, info = manager.generate("qwen2.5-1.5b", [{"role": "user", "content": "hi"}])
```

## The cloud model

The cloud model is Gemini, created inside the Planner, which also runs its
tool loop. Swapping in another cloud vendor currently needs a core change; it
is on the plan (see [Architecture](architecture.md#known-structural-debts)).
`generation.cloud.CloudLLMBackend` already accepts any object with
`generate(request)`, so the change is limited to the Planner's wiring.
