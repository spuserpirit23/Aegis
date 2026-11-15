"""Plugin system: discovery, lifecycle, capabilities, permissions, config,
failure isolation, planner integration, and each built-in example plugin
against a fake HTTP session (no network)."""
import json
import logging
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from brain import permission
from brain.event_bus import EventBus
from brain.identity import AuthStatus
from plugins import (Plugin, PluginConfigError, PluginContext, PluginManifest, PluginRegistry,
                     PluginsConfig, PluginState, SkillError, SkillSpec, load_plugins_config, ok)
from plugins.builtin.discord import DiscordPlugin
from plugins.builtin.ical_calendar import CalendarPlugin, parse_ics
from plugins.builtin.robot import RobotPlugin
from plugins.builtin.smart_home import SmartHomePlugin
from plugins.builtin.spotify import SpotifyPlugin
from plugins.builtin.web_search import WebSearchPlugin


# ------------------------------------------------------------ helpers

class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def manifest(name="echo", caps=("network",), api="1.0", **kw):
    return PluginManifest(name=name, version="1.0.0", api_version=api,
                          description="test plugin", capabilities=frozenset(caps), **kw)


def make_plugin(name="echo", *, caps=("network",), skill_caps=("network",), handler=None,
                skill_name=None, min_status="guest", confirm=False, timeout_s=1.0,
                api="1.0", on_configure=None, on_start=None, on_stop=None):
    """Build a Plugin subclass with one skill."""
    calls = []

    def default_handler(text: str):
        calls.append(text)
        return ok(echo=text)

    class TestPlugin(Plugin):
        manifest = globals()["manifest"](name, caps, api)

        def configure(self, ctx):
            super().configure(ctx)
            if on_configure:
                on_configure(ctx)

        def start(self):
            if on_start:
                on_start()

        def stop(self):
            if on_stop:
                on_stop()

        def skills(self):
            return [SkillSpec(
                name=skill_name or f"{name}_say", description="Echo text back.",
                parameters={"type": "object", "properties": {"text": {"type": "string"}},
                            "required": ["text"]},
                handler=handler or default_handler, min_status=min_status,
                requires_confirmation=confirm, markers=(f"{name} please",),
                capabilities=frozenset(skill_caps), timeout_s=timeout_s,
                describe=lambda a: f"echo {a.get('text')!r}")]

    TestPlugin.calls = calls
    return TestPlugin


def registry_for(*classes, plugins=None, clock=None, event_bus=None, **config):
    names = [c.manifest.name for c in classes]
    cfg = PluginsConfig(plugins=plugins or {n: {"enabled": True} for n in names}, **config)
    reg = PluginRegistry(cfg, event_bus=event_bus, clock=clock or Clock(), env={},
                         reserved_skills=("get_weather", "remember_fact", "forget_fact"))
    for cls in classes:
        reg.add(cls)
    return reg


@pytest.fixture(autouse=True)
def clean_permissions():
    """Plugin skills register into brain.permission; never leak between tests."""
    before = dict(permission.SKILL_MIN_STATUS)
    yield
    for name in list(permission.SKILL_MIN_STATUS):
        if name not in before:
            permission.unregister_skill(name)


class FakeResponse:
    def __init__(self, status=200, payload=None, text=None):
        self.status_code = status
        self._payload = payload
        self.text = text if text is not None else (json.dumps(payload) if payload is not None else "")
        self.content = self.text.encode()

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


class FakeSession:
    """Scripted HTTP: routes maps (METHOD, url-substring) -> FakeResponse or exception."""

    def __init__(self, routes=None):
        self.routes = dict(routes or {})
        self.requests = []
        self.headers = {}

    def request(self, method, url, **kwargs):
        self.requests.append((method, url, kwargs))
        for (m, fragment), response in self.routes.items():
            if m == method and fragment in url:
                if isinstance(response, BaseException):
                    raise response
                return response
        return FakeResponse(404, {"error": "no route"})


def ctx_for(plugin_cls, settings=None, secrets=None):
    merged = {**dict(plugin_cls.manifest.config_defaults), **(settings or {})}
    return PluginContext(plugin=plugin_cls.manifest.name, config=merged,
                         secrets=dict(secrets or {}), log=logging.getLogger("test"))


def configured(plugin, settings=None, secrets=None):
    plugin.configure(ctx_for(type(plugin), settings, secrets))
    plugin.start()
    return plugin


# ------------------------------------------------------------ discovery & config

def test_builtin_plugins_are_discovered_but_none_start_by_default():
    reg = PluginRegistry(load_plugins_config(), env={})
    found = reg.discover()
    assert set(found) == {"web_search", "spotify", "calendar", "discord", "smart_home", "robot"}
    assert reg.start_all() == []                       # all ship disabled
    assert all(r.state is PluginState.DISCOVERED for r in reg.records.values())
    assert reg.tool_schemas() == []


def test_user_plugin_folder_and_broken_module(tmp_path):
    (tmp_path / "hello.py").write_text(
        "from plugins import Plugin, PluginManifest, SkillSpec, ok\n"
        "class Hello(Plugin):\n"
        "    manifest = PluginManifest(name='hello', version='0.1.0', api_version='1.0',\n"
        "                              description='hi')\n"
        "    def skills(self):\n"
        "        return [SkillSpec(name='say_hello', description='Say hello.',\n"
        "                          parameters={'type': 'object', 'properties': {}},\n"
        "                          handler=lambda: ok(text='hello'), min_status='guest')]\n"
        "PLUGIN_CLASS = Hello\n")
    (tmp_path / "broken.py").write_text("import does_not_exist_anywhere\n")
    reg = PluginRegistry(PluginsConfig(plugins={"hello": {"enabled": True}}), env={})
    reg.discover(package="plugins.builtin", extra_dir=str(tmp_path))
    assert reg.records["broken"].state is PluginState.REJECTED
    assert "import failed" in reg.records["broken"].error
    assert reg.start_all() == ["hello"]
    assert reg.invoke("say_hello", {}) == {"ok": True, "text": "hello"}


def test_config_file_loading_and_kill_switch(tmp_path):
    path = tmp_path / "plugins.yaml"
    path.write_text("offline: true\ndenied_capabilities: [actuator.motion]\nmax_failures: 2\n"
                    "plugins:\n  robot: {enabled: true}\n")
    cfg = load_plugins_config(path, env={})
    assert cfg.offline and cfg.denied_capabilities == {"actuator.motion"} and cfg.max_failures == 2
    assert cfg.entry("robot") == {"enabled": True}
    assert load_plugins_config(path, env={"AEGIS_PLUGINS": "0"}).enabled is False


# ------------------------------------------------------------ validation

def test_registration_rejects_invalid_plugins():
    reg = registry_for(make_plugin("old", api="2.0"))
    assert reg.records["old"].state is PluginState.REJECTED
    assert "api_version" in reg.records["old"].error

    clash = make_plugin("weather2", skill_name="get_weather")
    reg = registry_for(clash)
    reg.start_all()
    assert reg.records["weather2"].state is PluginState.REJECTED
    assert "built-in" in reg.records["weather2"].error

    undeclared = make_plugin("sneaky", caps=("network",), skill_caps=("actuator.motion",))
    reg = registry_for(undeclared)
    reg.start_all()
    assert "undeclared capabilities" in reg.records["sneaky"].error
    assert "sneaky_say" not in permission.SKILL_MIN_STATUS


def test_two_plugins_cannot_provide_the_same_skill():
    reg = registry_for(make_plugin("aa", skill_name="shared"), make_plugin("bb", skill_name="shared"))
    assert reg.start_all() == ["aa"]
    assert "already provided by plugin 'aa'" in reg.records["bb"].error


def test_skill_and_manifest_validation():
    with pytest.raises(ValueError):
        SkillSpec(name="Bad Name", description="x", parameters={"type": "object"}, handler=print)
    with pytest.raises(ValueError):
        SkillSpec(name="ok_name", description="x", parameters={"type": "string"}, handler=print)
    with pytest.raises(ValueError):
        PluginManifest(name="p", version="one", api_version="1.0", description="x")


# ------------------------------------------------------------ lifecycle

def test_lifecycle_start_stop_and_permission_registration():
    events = []
    bus = EventBus()
    bus.subscribe("*", events.append)
    stopped = []
    reg = registry_for(make_plugin("echo", on_stop=lambda: stopped.append(1)), event_bus=bus)
    assert reg.start_all() == ["echo"]
    assert permission.check_permission("echo_say", AuthStatus.GUEST).allowed
    assert reg.tool_schemas()[0]["name"] == "echo_say"
    assert reg.markers() == ("echo please",)
    reg.stop_all()
    assert stopped == [1]
    assert reg.records["echo"].state is PluginState.STOPPED
    assert "echo_say" not in permission.SKILL_MIN_STATUS       # unregistered
    assert reg.invoke("echo_say", {"text": "x"})["ok"] is False
    topics = [e["event"] for e in events]
    assert "plugin.started" in topics and "plugin.stopped" in topics


def test_configure_or_start_failure_disables_only_that_plugin():
    def bad_config(ctx):
        raise PluginConfigError("needs a token")

    def bad_start():
        raise RuntimeError("device busy")

    reg = registry_for(make_plugin("good"), make_plugin("cfg", on_configure=bad_config),
                       make_plugin("dev", on_start=bad_start))
    assert reg.start_all() == ["good"]
    assert reg.records["cfg"].state is PluginState.FAILED
    assert "configure failed" in reg.records["cfg"].error
    assert "start failed" in reg.records["dev"].error
    assert "dev_say" not in permission.SKILL_MIN_STATUS


def test_stop_errors_are_swallowed():
    def boom():
        raise RuntimeError("stuck")

    reg = registry_for(make_plugin("echo", on_stop=boom))
    reg.start_all()
    reg.stop_all()                                            # must not raise
    assert reg.records["echo"].state is PluginState.STOPPED


# ------------------------------------------------------------ capabilities & permissions

def test_denied_and_offline_capabilities_keep_plugins_off():
    reg = registry_for(make_plugin("net"), make_plugin("arm", caps=("actuator.motion",),
                                                        skill_caps=("actuator.motion",)),
                       offline=True)
    assert reg.start_all() == ["arm"]
    assert reg.records["net"].state is PluginState.DISABLED
    assert reg.records["net"].error == "capability denied: network"

    reg = registry_for(make_plugin("arm", caps=("actuator.motion",),
                                   skill_caps=("actuator.motion",)),
                       denied_capabilities=frozenset({"actuator.motion"}))
    assert reg.start_all() == []


def test_overrides_tighten_but_never_loosen():
    plugins = {"tt": {"enabled": True, "overrides": {"tt_say": {"min_status": "verified",
                                                               "requires_confirmation": True}}},
               "ll": {"enabled": True, "overrides": {"ll_say": {"min_status": "guest"}}}}
    reg = registry_for(make_plugin("tt", min_status="guest"),
                       make_plugin("ll", min_status="claimed"), plugins=plugins)
    reg.start_all()
    assert not permission.check_permission("tt_say", AuthStatus.CLAIMED).allowed
    verified = permission.check_permission("tt_say", AuthStatus.VERIFIED)
    assert verified.allowed and verified.requires_confirmation
    assert not permission.check_permission("ll_say", AuthStatus.GUEST).allowed   # not loosened
    assert reg.status()["plugins"]["tt"]["skills"]["tt_say"] == {
        "min_status": "verified", "requires_confirmation": True}


def test_builtin_skill_policies_cannot_be_replaced():
    with pytest.raises(ValueError):
        permission.register_skill("forget_fact", AuthStatus.GUEST)
    permission.unregister_skill("forget_fact")                # no-op
    assert permission.check_permission("forget_fact", AuthStatus.CLAIMED).requires_confirmation


# ------------------------------------------------------------ failure isolation

def test_exceptions_become_results_and_repeated_failures_bench_the_plugin():
    def explode(text):
        raise RuntimeError("driver crashed")

    clock = Clock()
    events = []
    bus = EventBus()
    bus.subscribe("*", events.append)
    reg = registry_for(make_plugin("flaky", handler=explode), clock=clock, event_bus=bus,
                       max_failures=3, cooldown_s=60)
    reg.start_all()
    for _ in range(3):
        result = reg.invoke("flaky_say", {"text": "hi"})
        assert result["ok"] is False and "driver crashed" in result["error"]
    benched = reg.invoke("flaky_say", {"text": "hi"})
    assert "paused after repeated failures" in benched["error"]
    assert reg.status()["plugins"]["flaky"]["benched_for_s"] == 60
    assert any(e["event"] == "plugin.benched" for e in events)
    clock.now += 61
    assert "driver crashed" in reg.invoke("flaky_say", {"text": "hi"})["error"]  # tried again


def test_timeouts_and_bad_results_are_contained():
    reg = registry_for(make_plugin("slow", handler=lambda text: time.sleep(2), timeout_s=0.05),
                       make_plugin("odd", handler=lambda text: "not a dict"))
    reg.start_all()
    t0 = time.monotonic()
    result = reg.invoke("slow_say", {"text": "x"})
    assert time.monotonic() - t0 < 1.0
    assert result["ok"] is False and "timed out" in result["error"]
    assert "not a result dict" in reg.invoke("odd_say", {"text": "x"})["error"]


def test_skill_errors_and_bad_arguments_do_not_count_as_failures():
    def refuse(text):
        raise SkillError("no active device")

    reg = registry_for(make_plugin("polite", handler=refuse), max_failures=1)
    reg.start_all()
    for _ in range(3):
        assert reg.invoke("polite_say", {"text": "x"}) == {"ok": False, "error": "no active device"}
    assert reg.invoke("polite_say", {}) == {"ok": False, "error": "missing required argument 'text'"}
    assert "unexpected argument" in reg.invoke("polite_say", {"text": "x", "rm": "-rf"})["error"]
    assert "must be a string" in reg.invoke("polite_say", {"text": 5})["error"]
    assert reg.records["polite"].failures == 0 and reg.records["polite"].benched_until == 0


# ------------------------------------------------------------ planner integration

def plugin_planner(path, tmp_path, monkeypatch, client, plugin_code):
    from tests.fakes import online_planner
    plugin_dir = tmp_path / "user_plugins"
    plugin_dir.mkdir()
    (plugin_dir / "lamp.py").write_text(plugin_code)
    config = tmp_path / "plugins.yaml"
    config.write_text("plugins:\n  lamp: {enabled: true}\n")
    monkeypatch.setenv("AEGIS_PLUGINS", "1")
    monkeypatch.setenv("AEGIS_PLUGINS_CONFIG", str(config))
    monkeypatch.setenv("AEGIS_PLUGINS_DIR", str(plugin_dir))
    return online_planner(path, client)


LAMP = (
    "from plugins import Plugin, PluginManifest, SkillSpec, ok\n"
    "STATE = {'on': False, 'stopped': False}\n"
    "class Lamp(Plugin):\n"
    "    manifest = PluginManifest(name='lamp', version='1.0.0', api_version='1.0',\n"
    "        description='desk lamp', capabilities=frozenset({'home.control'}))\n"
    "    def stop(self):\n"
    "        STATE['stopped'] = True\n"
    "    def skills(self):\n"
    "        return [SkillSpec(name='lamp_on', description='Turn the desk lamp on.',\n"
    "            parameters={'type': 'object', 'properties': {}},\n"
    "            handler=self.on, min_status='{status}', requires_confirmation={confirm},\n"
    "            describe=lambda a: 'turn on the desk lamp',\n"
    "            capabilities=frozenset({'home.control'}))]\n"
    "    def on(self):\n"
    "        STATE['on'] = True\n"
    "        return ok(lamp='on')\n"
    "PLUGIN_CLASS = Lamp\n"
)


def test_planner_offers_plugin_tools_and_runs_them(tmp_path, monkeypatch):
    from tests.fakes import FakeClient, call
    client = FakeClient([call("lamp_on")], "The lamp is on.")
    planner = plugin_planner(str(tmp_path / "m.json"), tmp_path, monkeypatch, client,
                             LAMP.replace("{status}", "guest").replace("{confirm}", "False"))
    assert "lamp_on" in [t["name"] for t in planner.tools]
    assert planner.respond("turn on my lamp") == "The lamp is on."
    assert [t["name"] for t in client.calls[0]["tools"]][-1] == "lamp_on"
    result = json.loads(client.function_results()[0]["result"][0]["text"])
    assert result == {"ok": True, "lamp": "on"}
    assert planner.provider_info()["plugins"]["plugins"]["lamp"]["state"] == "running"
    planner.close()
    planner.close()                                            # idempotent
    import sys
    assert sys.modules["aegis_user_plugin_lamp"].STATE["stopped"] is True
    assert "lamp_on" not in permission.SKILL_MIN_STATUS


def test_planner_holds_confirmation_plugin_skills_until_yes(tmp_path, monkeypatch):
    import sys
    from tests.fakes import FakeClient, call
    client = FakeClient([call("lamp_on")], "Should I turn on the desk lamp?", "Done, it's on.")
    planner = plugin_planner(str(tmp_path / "m.json"), tmp_path, monkeypatch, client,
                             LAMP.replace("{status}", "claimed").replace("{confirm}", "True"))
    planner.set_user("Sam")
    planner.respond("lamp on please")
    state = sys.modules["aegis_user_plugin_lamp"].STATE
    assert state["on"] is False                                # held, not run
    assert planner.pending_action.description == "turn on the desk lamp"
    planner.respond("yes")
    assert state["on"] is True
    planner.close()


def test_planner_permission_blocks_guest_from_claimed_plugin_skill(tmp_path, monkeypatch):
    import sys
    from tests.fakes import FakeClient, call
    client = FakeClient([call("lamp_on")], "Sorry, I can't do that yet.")
    planner = plugin_planner(str(tmp_path / "m.json"), tmp_path, monkeypatch, client,
                             LAMP.replace("{status}", "claimed").replace("{confirm}", "False"))
    planner.respond("turn on the lamp")
    result = json.loads(client.function_results()[0]["result"][0]["text"])
    assert result["ok"] is False and "requires a claimed identity" in result["error"]
    assert sys.modules["aegis_user_plugin_lamp"].STATE["on"] is False
    planner.close()


def test_bridge_reports_plugins(tmp_path, monkeypatch):
    from aegis_bridge import AegisBridge
    from tests.fakes import FakeClient
    planner = plugin_planner(str(tmp_path / "m.json"), tmp_path, monkeypatch, FakeClient(),
                             LAMP.replace("{status}", "guest").replace("{confirm}", "False"))
    bridge = AegisBridge(planner)
    assert bridge.plugins_state()["plugins"]["lamp"]["state"] == "running"
    tools = bridge.tools_state()
    assert "lamp_on" in [t["name"] for t in tools["tools"]]
    assert "lamp_on" in tools["allowed_skills"]
    planner.close()


# ------------------------------------------------------------ web search

def test_web_search_duckduckgo_parses_answers_and_topics():
    session = FakeSession({("GET", "duckduckgo"): FakeResponse(200, {
        "Heading": "Mars", "AbstractText": "Mars is the fourth planet.",
        "AbstractURL": "https://en.wikipedia.org/wiki/Mars",
        "RelatedTopics": [{"Text": "Phobos - a moon of Mars", "FirstURL": "https://x/phobos"},
                          {"Name": "Group", "Topics": [{"Text": "Deimos - moon", "FirstURL": "https://x/d"}]}]})})
    plugin = configured(WebSearchPlugin(session=session), {"max_results": 2})
    result = plugin.search("mars")
    assert result["ok"] and len(result["results"]) == 2
    assert result["results"][0]["url"] == "https://en.wikipedia.org/wiki/Mars"
    assert session.requests[0][2]["params"]["q"] == "mars"


def test_web_search_searxng_and_network_errors():
    import requests
    session = FakeSession({("GET", "localhost:8888/search"): FakeResponse(200, {
        "results": [{"title": "T", "url": "https://t", "content": "C"}]})})
    plugin = configured(WebSearchPlugin(session=session),
                        {"provider": "searxng", "searxng_url": "http://localhost:8888/"})
    assert plugin.search("q")["results"] == [{"title": "T", "snippet": "C", "url": "https://t"}]
    offline = configured(WebSearchPlugin(session=FakeSession(
        {("GET", "duckduckgo"): requests.ConnectionError("down")})))
    with pytest.raises(SkillError, match="internet"):
        offline.search("q")
    declined = configured(WebSearchPlugin(session=FakeSession(
        {("GET", "duckduckgo"): FakeResponse(202, text="")})))
    with pytest.raises(SkillError, match="searxng"):
        declined.search("q")
    with pytest.raises(PluginConfigError):
        WebSearchPlugin().configure(ctx_for(WebSearchPlugin, {"provider": "searxng"}))


# ------------------------------------------------------------ spotify

SPOTIFY_SECRETS = {"SPOTIFY_CLIENT_ID": "id", "SPOTIFY_CLIENT_SECRET": "sec",
                   "SPOTIFY_REFRESH_TOKEN": "ref"}


def test_spotify_requires_secrets():
    with pytest.raises(PluginConfigError, match="SPOTIFY_CLIENT_ID"):
        SpotifyPlugin().configure(ctx_for(SpotifyPlugin))


def test_spotify_search_and_play_with_token_refresh_cached():
    session = FakeSession({
        ("POST", "accounts.spotify.com"): FakeResponse(200, {"access_token": "tok", "expires_in": 3600}),
        ("GET", "/v1/search"): FakeResponse(200, {"tracks": {"items": [
            {"uri": "spotify:track:1", "name": "Kun Faya Kun", "artists": [{"name": "A. R. Rahman"}]}]}}),
        ("PUT", "/me/player/play"): FakeResponse(204),
        ("PUT", "/me/player/pause"): FakeResponse(204),
    })
    plugin = configured(SpotifyPlugin(session=session), secrets=SPOTIFY_SECRETS)
    result = plugin.play("kun faya kun")
    assert result == {"ok": True, "action": "playing", "track": "Kun Faya Kun",
                      "artists": ["A. R. Rahman"]}
    play = [r for r in session.requests if r[0] == "PUT"][0]
    assert play[2]["json"] == {"uris": ["spotify:track:1"]}
    assert play[2]["headers"]["Authorization"] == "Bearer tok"
    plugin.pause()
    assert sum(1 for r in session.requests if r[0] == "POST") == 1   # token reused


def test_spotify_reports_no_active_device():
    session = FakeSession({
        ("POST", "accounts.spotify.com"): FakeResponse(200, {"access_token": "tok"}),
        ("PUT", "/me/player/pause"): FakeResponse(404, {"error": {"reason": "NO_ACTIVE_DEVICE"}}),
    })
    plugin = configured(SpotifyPlugin(session=session), secrets=SPOTIFY_SECRETS)
    with pytest.raises(SkillError, match="no active Spotify device"):
        plugin.pause()


# ------------------------------------------------------------ calendar

ICS = """BEGIN:VCALENDAR
VERSION:2.0
BEGIN:VEVENT
SUMMARY:Robotics club\\, room 4
DTSTART:20261116T103000Z
DTEND:20261116T113000Z
END:VEVENT
BEGIN:VEVENT
SUMMARY:Diwali holiday
DTSTART;VALUE=DATE:20261118
DTEND;VALUE=DATE:20261119
END:VEVENT
BEGIN:VEVENT
SUMMARY:Standup
DTSTART;TZID=Asia/Kolkata:20261117T093000
RRULE:FREQ=DAILY
END:VEVENT
BEGIN:VEVENT
SUMMARY:Long ago
DTSTART:20200101T100000Z
END:VEVENT
END:VCALENDAR
"""


def test_ics_parsing_handles_utc_dates_tzid_and_escapes():
    events = {e["title"]: e for e in parse_ics(ICS)}
    assert events["Robotics club, room 4"]["start"] == datetime(2026, 11, 16, 10, 30, tzinfo=timezone.utc)
    assert events["Diwali holiday"]["all_day"] is True
    standup = events["Standup"]
    assert standup["recurring"] is True
    assert standup["start"] == datetime(2026, 11, 17, 4, 0, tzinfo=timezone.utc)  # 09:30 IST


def test_calendar_upcoming_from_local_file(tmp_path):
    path = tmp_path / "cal.ics"
    path.write_text(ICS)
    now = datetime(2026, 11, 15, 0, 0, tzinfo=timezone.utc)
    plugin = configured(CalendarPlugin(now=lambda: now), {"source": str(path)})
    assert plugin.active_capabilities() == {"calendar.read"}       # no network for a file
    assert [s.name for s in plugin.skills()] == ["calendar_upcoming"]  # not writable
    result = plugin.upcoming(days=7)
    titles = [e["title"] for e in result["events"]]
    assert titles == ["Robotics club, room 4", "Standup", "Diwali holiday"]
    assert result["events"][1]["recurring_first_only"] is True


def test_calendar_add_event_writes_a_valid_file(tmp_path):
    path = tmp_path / "mine.ics"
    now = datetime(2026, 11, 15, 8, 0, tzinfo=timezone.utc)
    plugin = configured(CalendarPlugin(now=lambda: now), {"source": str(path), "writable": True})
    spec = {s.name: s for s in plugin.skills()}["calendar_add_event"]
    assert spec.requires_confirmation
    plugin.add_event("Dentist; bring card", "2026-11-16T09:00:00+00:00", 30)
    events = parse_ics(path.read_text())
    assert events[0]["title"] == "Dentist; bring card"
    assert events[0]["end"] - events[0]["start"] == timedelta(minutes=30)
    assert len(plugin.upcoming(days=3)["events"]) == 1
    with pytest.raises(SkillError, match="start time"):
        plugin.add_event("x", "next tuesday")


def test_calendar_url_needs_network_and_is_never_writable():
    plugin = CalendarPlugin(session=FakeSession())
    plugin.configure(ctx_for(CalendarPlugin, {"source": "webcal://example.com/c.ics",
                                              "writable": True}))
    assert plugin.source == "https://example.com/c.ics"
    assert "network" in plugin.active_capabilities() and not plugin.writable


# ------------------------------------------------------------ discord

HOOK = "https://discord.com/api/webhooks/123/abc"


def test_discord_sends_without_mentions_and_needs_confirmation():
    session = FakeSession({("POST", "discord.com/api/webhooks"): FakeResponse(204)})
    plugin = configured(DiscordPlugin(session=session), secrets={"DISCORD_WEBHOOK_URL": HOOK})
    assert plugin.skills()[0].requires_confirmation
    assert plugin.send("hello @everyone") == {"ok": True, "sent": True, "characters": 15}
    body = session.requests[0][2]["json"]
    assert body["allowed_mentions"] == {"parse": []} and body["content"] == "hello @everyone"
    with pytest.raises(SkillError, match="2000"):
        plugin.send("x" * 2001)


def test_discord_rejects_non_webhook_urls():
    with pytest.raises(PluginConfigError):
        DiscordPlugin().configure(ctx_for(DiscordPlugin, secrets={"DISCORD_WEBHOOK_URL": "https://evil.example"}))


# ------------------------------------------------------------ smart home

def test_smart_home_controls_only_allowed_entities():
    session = FakeSession({
        ("POST", "/api/services/light/turn_on"): FakeResponse(200, []),
        ("GET", "/api/states/light.desk"): FakeResponse(200, {"state": "on", "attributes": {"friendly_name": "Desk"}}),
    })
    plugin = configured(SmartHomePlugin(session=session),
                        {"base_url": "http://ha:8123", "allowed_entities": ["light.desk"]},
                        {"HOME_ASSISTANT_TOKEN": "t"})
    assert plugin.switch("light.desk", True) == {"ok": True, "entity_id": "light.desk", "requested": "on"}
    method, url, kwargs = session.requests[0]
    assert url == "http://ha:8123/api/services/light/turn_on" and kwargs["json"] == {"entity_id": "light.desk"}
    assert kwargs["headers"]["Authorization"] == "Bearer t"
    assert plugin.state("light.desk")["name"] == "Desk"
    with pytest.raises(SkillError, match="allowed device list"):
        plugin.switch("light.bedroom", False)
    specs = {s.name: s for s in plugin.skills()}
    assert specs["home_turn_on"].requires_confirmation and not specs["home_state"].requires_confirmation


def test_smart_home_refuses_lock_and_alarm_entities():
    with pytest.raises(PluginConfigError, match="lock.front_door"):
        SmartHomePlugin().configure(ctx_for(SmartHomePlugin, {"allowed_entities": ["lock.front_door"]},
                                            {"HOME_ASSISTANT_TOKEN": "t"}))


# ------------------------------------------------------------ robot

def test_simulated_robot_tracks_pose_and_says_it_is_simulated():
    plugin = configured(RobotPlugin())
    assert plugin.health().status == "ok" and "simulated" in plugin.health().detail
    plugin.move("forward", 50)
    plugin.turn(90)
    result = plugin.move("forward", 20)
    assert result["simulated"] is True
    assert (result["x_cm"], result["y_cm"], result["heading_deg"]) == (20.0, 50.0, 90.0)
    assert plugin.halt() == {"ok": True, "stopped": True, "simulated": True}


def test_robot_safety_limits_and_policies():
    plugin = configured(RobotPlugin(), {"max_distance_cm": 30})
    with pytest.raises(SkillError, match="between 0 and 30"):
        plugin.move("forward", 31)
    with pytest.raises(SkillError):
        plugin.turn(720)
    specs = {s.name: s for s in plugin.skills()}
    assert specs["robot_move"].requires_confirmation
    assert specs["robot_stop"].min_status is AuthStatus.GUEST
    assert not specs["robot_stop"].requires_confirmation


def test_robot_serial_driver_protocol():
    class FakeSerial:
        def __init__(self, port, baud, timeout):
            self.port, self.sent, self.closed = port, [], False

        def write(self, data):
            self.sent.append(data.decode())

        def readline(self):
            return b"ERR blocked\n" if "MOVE F 99" in self.sent[-1] else b"OK\n"

        def close(self):
            self.closed = True

    from plugins.builtin.robot import SerialRobotDriver
    driver = SerialRobotDriver("/dev/ttyUSB0", serial_factory=FakeSerial)
    plugin = configured(RobotPlugin(driver=driver), {"driver": "serial", "max_distance_cm": 100})
    assert plugin.move("backward", 10)["simulated"] is False
    assert driver.conn.sent[-1] == "MOVE B 10\n"
    with pytest.raises(SkillError, match="blocked"):
        plugin.move("forward", 99)
    plugin.stop()
    assert driver.conn.sent[-1] == "STOP\n" and driver.conn.closed


def test_robot_through_registry_end_to_end():
    reg = PluginRegistry(PluginsConfig(plugins={"robot": {"enabled": True,
                                                          "settings": {"confirm_motion": False}}}),
                         env={})
    reg.discover()
    assert reg.start_all() == ["robot"]
    assert not permission.check_permission("robot_move", AuthStatus.CLAIMED).requires_confirmation
    assert reg.invoke("robot_move", {"direction": "sideways", "distance_cm": 5})["error"].startswith(
        "argument 'direction' must be one of")
    assert reg.invoke("robot_move", {"direction": "forward", "distance_cm": 5})["y_cm"] == 5.0
    reg.stop_all()
