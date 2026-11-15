"""Download the local Qwen2.5 GGUF models listed in generation/models.yaml.

    python scripts/fetch_models.py              # both models
    python scripts/fetch_models.py qwen2.5-0.5b # one model

Files go to models/ (gitignored). Downloads resume if interrupted, and a
file is only moved into place after its GGUF header checks out. Weights
are the official Qwen GGUF releases on Hugging Face (Apache-2.0).
"""
import os
import sys
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from generation.models.config import load_config  # noqa: E402

SOURCES = {
    "qwen2.5-0.5b": "https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct-GGUF/resolve/main/",
    "qwen2.5-1.5b": "https://huggingface.co/Qwen/Qwen2.5-1.5B-Instruct-GGUF/resolve/main/",
}
CHUNK = 1 << 20


def download(url: str, dest: str) -> None:
    part = dest + ".part"
    have = os.path.getsize(part) if os.path.exists(part) else 0
    request = urllib.request.Request(url, headers={"User-Agent": "aegis-model-fetch/1.0"})
    if have:
        request.add_header("Range", f"bytes={have}-")
    with urllib.request.urlopen(request, timeout=60) as response:
        if have and response.status != 206:
            have = 0  # server ignored the range: start over
        total = have + int(response.headers.get("Content-Length") or 0)
        with open(part, "ab" if have else "wb") as f:
            done = have
            while chunk := response.read(CHUNK):
                f.write(chunk)
                done += len(chunk)
                if total:
                    print(f"\r  {done / 2**20:7.1f} / {total / 2**20:.1f} MB", end="", flush=True)
    print()
    with open(part, "rb") as f:
        if f.read(4) != b"GGUF":
            raise RuntimeError(f"{part} is not a GGUF file; delete it and retry")
    os.replace(part, dest)


def main(names: list[str]) -> int:
    config = load_config()
    names = names or list(config.specs)
    for name in names:
        spec = config.specs.get(name)
        if spec is None or name not in SOURCES:
            print(f"unknown model '{name}'; choose from {', '.join(config.specs)}")
            return 2
        if os.path.isfile(spec.path):
            print(f"{name}: already present at {spec.path}")
            continue
        os.makedirs(os.path.dirname(spec.path), exist_ok=True)
        url = SOURCES[name] + os.path.basename(spec.path)
        print(f"{name}: downloading {url}")
        download(url, spec.path)
        print(f"{name}: saved {spec.path} ({os.path.getsize(spec.path) / 2**20:.0f} MB)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
