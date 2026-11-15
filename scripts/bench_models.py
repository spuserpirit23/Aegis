"""Benchmark the local models on this machine (meant for the Raspberry Pi 5).

    python scripts/bench_models.py                 # both models, 3 runs per prompt
    python scripts/bench_models.py --with-voice    # also load the TTS engine first
    python scripts/bench_models.py --models qwen2.5-0.5b --runs 5 --json out.json

For each model it measures, through the same LlamaCppProvider Aegis uses:
  - process RSS and system-available RAM before load, after load, after unload
  - load time
  - time to first token (≈ prompt evaluation) and generation tokens/second
  - the reply text for English, Devanagari Hindi and Hinglish prompts, so
    language quality can be judged by a person (it is not scored here)

Models run one at a time, unloaded between, as in Aegis. Numbers printed
here are the only basis for changing est_ram_mb / reserve_mb in
generation/models.yaml.
"""
import argparse
import gc
import json
import os
import platform
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from brain.mind import Mind  # noqa: E402
from generation.models import available_ram_mb, load_config  # noqa: E402
from generation.models.llama_cpp import LlamaCppProvider  # noqa: E402
from language.policy import language_instruction  # noqa: E402

PROMPTS = {
    "en": ("en", None, "What do you enjoy most about learning new things?"),
    "hi": ("hi", "devanagari", "आज तुम्हारा दिन कैसा रहा? थोड़ा बताओ।"),
    "hinglish": ("hi", "latin", "yaar aaj ka din kaisa raha, kuch batao na"),
}


def rss_mb() -> float | None:
    try:
        import psutil  # type: ignore
        return psutil.Process().memory_info().rss / 2**20
    except ImportError:
        pass
    try:
        with open("/proc/self/status", encoding="ascii") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) / 1024
    except OSError:
        pass
    return None


def snapshot(label: str) -> dict:
    gc.collect()
    return {"label": label, "rss_mb": rss_mb(), "available_mb": available_ram_mb()}


def messages_for(lang: str, style: str | None, text: str) -> list[dict]:
    system = Mind().load().as_compact_prompt("medium", "neutral")
    system += "\n\n" + language_instruction(lang, style).replace("[LANGUAGE]\n", "")
    return [{"role": "system", "content": system}, {"role": "user", "content": text}]


def run_once(llm, spec, messages) -> dict:
    t0 = time.perf_counter()
    first = None
    parts = []
    for chunk in llm.create_chat_completion(messages=messages, max_tokens=spec.max_tokens,
                                            temperature=spec.temperature, top_p=spec.top_p,
                                            repeat_penalty=spec.repeat_penalty, stream=True):
        delta = chunk["choices"][0].get("delta", {}).get("content")
        if delta:
            if first is None:
                first = time.perf_counter()
            parts.append(delta)
    end = time.perf_counter()
    tokens = len(parts)  # stream chunks ≈ tokens
    gen_s = (end - first) if first else 0.0
    return {
        "ttft_s": round((first or end) - t0, 3),
        "total_s": round(end - t0, 3),
        "tokens": tokens,
        "gen_tok_s": round((tokens - 1) / gen_s, 2) if tokens > 1 and gen_s > 0 else None,
        "text": "".join(parts).strip(),
    }


def bench_model(spec, runs: int) -> dict:
    result = {"model": spec.name, "file_mb": round(os.path.getsize(spec.path) / 2**20, 1),
              "n_ctx": spec.n_ctx, "n_threads": spec.n_threads, "memory": []}
    result["memory"].append(snapshot("before_load"))
    provider = LlamaCppProvider(spec)
    t0 = time.perf_counter()
    provider.load()
    result["load_s"] = round(time.perf_counter() - t0, 3)
    result["memory"].append(snapshot("after_load"))

    result["prompts"] = {}
    for key, (lang, style, text) in PROMPTS.items():
        msgs = messages_for(lang, style, text)
        samples = [run_once(provider._llm, spec, msgs) for _ in range(runs)]
        result["prompts"][key] = {
            "ttft_s_median": sorted(s["ttft_s"] for s in samples)[len(samples) // 2],
            "gen_tok_s_median": sorted((s["gen_tok_s"] or 0) for s in samples)[len(samples) // 2],
            "samples": samples,
        }
        result["memory"].append(snapshot(f"after_{key}"))

    provider.unload()
    result["memory"].append(snapshot("after_unload"))
    return result


def main() -> int:
    # Replies include Devanagari; a Windows console (cp1252) can't encode it.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--models", nargs="*", help="model names (default: all configured)")
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--with-voice", action="store_true",
                        help="initialise the TTS engine and import STT first, so RAM numbers "
                             "include the voice stack")
    parser.add_argument("--json", help="write full results to this file")
    args = parser.parse_args()

    if not LlamaCppProvider.runtime_available():
        print("llama-cpp-python is not installed: pip install -r requirements-slm.txt")
        return 2
    config = load_config()
    names = args.models or list(config.specs)
    report = {"machine": {"platform": platform.platform(), "machine": platform.machine(),
                          "python": platform.python_version(), "cpus": os.cpu_count()},
              "baseline": snapshot("start"), "models": []}

    if args.with_voice:
        import voice.stt  # noqa: F401
        from voice import tts
        tts._create_engine()
        report["voice"] = snapshot("after_voice_init")

    for name in names:
        spec = config.specs[name]
        if not os.path.isfile(spec.path):
            print(f"{name}: missing {spec.path} (run scripts/fetch_models.py)")
            continue
        print(f"== {name}")
        r = bench_model(spec, args.runs)
        report["models"].append(r)
        mem = {m["label"]: m for m in r["memory"]}
        before, loaded, after = mem["before_load"], mem["after_load"], mem["after_unload"]

        def delta(a, b, key):
            return None if a[key] is None or b[key] is None else round(b[key] - a[key])

        print(f"  file {r['file_mb']} MB, load {r['load_s']} s")
        print(f"  RSS +{delta(before, loaded, 'rss_mb')} MB on load, "
              f"{delta(before, after, 'rss_mb'):+} MB after unload; "
              f"system available {before['available_mb']} -> {loaded['available_mb']} -> "
              f"{after['available_mb']} MB")
        peak = max((m["rss_mb"] or 0) for m in r["memory"])
        print(f"  peak RSS {peak:.0f} MB")
        for key, p in r["prompts"].items():
            print(f"  {key:9s} first token {p['ttft_s_median']:.2f} s, "
                  f"{p['gen_tok_s_median']:.1f} tok/s  | {p['samples'][0]['text'][:90]!r}")

    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump(report, f, ensure_ascii=False, indent=2)
        print(f"wrote {args.json}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
