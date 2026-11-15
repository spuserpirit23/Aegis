"""Web search: DuckDuckGo Instant Answers (no key) or a self-hosted SearXNG.

DuckDuckGo's free API returns instant answers and related topics, not a full
list of web results; many queries return nothing, and it often refuses
automated clients outright (HTTP 202, seen in testing on 2026-11-14). SearXNG
returns real web results but you run it yourself (settings.searxng_url).
"""
from __future__ import annotations

from plugins.api import (Plugin, PluginConfigError, PluginManifest, SkillError, SkillSpec,
                         fail, ok)
from plugins.builtin._http import json_or_error, new_session, request

DDG_URL = "https://api.duckduckgo.com/"


class WebSearchPlugin(Plugin):
    manifest = PluginManifest(
        name="web_search", version="1.0.0", api_version="1.0",
        description="Look things up on the web (DuckDuckGo instant answers or SearXNG).",
        capabilities=frozenset({"network"}),
        config_defaults={"provider": "duckduckgo", "searxng_url": "", "max_results": 3},
    )

    def __init__(self, session=None):
        super().__init__()
        self.session = session or new_session()

    def configure(self, ctx):
        super().configure(ctx)
        self.provider = str(ctx.setting("provider", "duckduckgo")).lower()
        self.searxng_url = str(ctx.setting("searxng_url") or "").rstrip("/")
        self.max_results = max(1, min(10, int(ctx.setting("max_results", 3))))
        if self.provider not in ("duckduckgo", "searxng"):
            raise PluginConfigError(f"web_search: unknown provider '{self.provider}'")
        if self.provider == "searxng" and not self.searxng_url:
            raise PluginConfigError("web_search: provider searxng needs settings.searxng_url")

    def skills(self):
        return [SkillSpec(
            name="web_search",
            description=("Search the web for current facts. Returns short result snippets "
                         "with their source URLs; cite the source when answering."),
            parameters={"type": "object",
                        "properties": {"query": {"type": "string", "description": "What to search for"}},
                        "required": ["query"]},
            handler=self.search,
            min_status="guest",
            markers=("search", "look up", "google", "khojo", "dhundo", "सर्च", "खोजो"),
            capabilities=frozenset({"network"}),
            timeout_s=12,
        )]

    def search(self, query: str) -> dict:
        query = query.strip()
        if not query:
            return fail("empty query")
        results = self._searxng(query) if self.provider == "searxng" else self._duckduckgo(query)
        if not results:
            return ok(query=query, results=[], note="no results found")
        return ok(query=query, provider=self.provider, results=results[: self.max_results])

    def _duckduckgo(self, query: str) -> list[dict]:
        r = request(self.session, "GET", DDG_URL, service="DuckDuckGo",
                    params={"q": query, "format": "json", "no_html": 1, "skip_disambig": 1})
        if r.status_code == 202:
            # DuckDuckGo answers automated clients this way, with no results.
            raise SkillError("DuckDuckGo declined the automated request (HTTP 202); "
                             "set provider: searxng for reliable results")
        if r.status_code != 200:
            raise SkillError(f"DuckDuckGo returned HTTP {r.status_code}")
        data = json_or_error(r, "DuckDuckGo")
        results = []
        if data.get("Answer"):
            results.append({"title": "Answer", "snippet": str(data["Answer"]), "url": ""})
        if data.get("AbstractText"):
            results.append({"title": data.get("Heading") or query, "snippet": data["AbstractText"],
                            "url": data.get("AbstractURL", "")})
        for topic in data.get("RelatedTopics") or []:
            # Grouped topics nest their entries under "Topics".
            for item in topic.get("Topics", [topic]):
                if item.get("Text"):
                    results.append({"title": item["Text"].split(" - ")[0],
                                    "snippet": item["Text"], "url": item.get("FirstURL", "")})
        return results

    def _searxng(self, query: str) -> list[dict]:
        r = request(self.session, "GET", f"{self.searxng_url}/search", service="SearXNG",
                    params={"q": query, "format": "json"})
        if r.status_code != 200:
            raise SkillError(f"SearXNG returned HTTP {r.status_code} "
                             f"(is the json format enabled in its settings?)")
        data = json_or_error(r, "SearXNG")
        return [{"title": item.get("title", ""), "snippet": item.get("content", ""),
                 "url": item.get("url", "")} for item in data.get("results") or []]


PLUGIN_CLASS = WebSearchPlugin
