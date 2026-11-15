"""Smart home control through Home Assistant's REST API.

Create a long-lived access token in Home Assistant (your profile > Security)
and put it in .env as HOME_ASSISTANT_TOKEN. Only entities listed in
settings.allowed_entities can be controlled or read, and only simple on/off
domains; locks, alarms and garage doors are never controllable here.
"""
from __future__ import annotations

from plugins.api import Plugin, PluginConfigError, PluginManifest, SkillError, SkillSpec, ok
from plugins.builtin._http import json_or_error, new_session, request

CONTROLLABLE_DOMAINS = frozenset({"light", "switch", "fan", "input_boolean", "media_player"})


class SmartHomePlugin(Plugin):
    manifest = PluginManifest(
        name="smart_home", version="1.0.0", api_version="1.0",
        description="Turn allowed Home Assistant devices on or off and read their state.",
        capabilities=frozenset({"network", "home.control"}),
        config_defaults={"base_url": "http://homeassistant.local:8123", "allowed_entities": [],
                         "confirm_control": True},
        secrets=("HOME_ASSISTANT_TOKEN",),
    )

    def __init__(self, session=None):
        super().__init__()
        self.session = session or new_session()

    def configure(self, ctx):
        super().configure(ctx)
        self.token = ctx.secret("HOME_ASSISTANT_TOKEN")
        self.base_url = str(ctx.setting("base_url") or "").rstrip("/")
        if not self.base_url.startswith(("http://", "https://")):
            raise PluginConfigError("smart_home: settings.base_url must be an http(s) URL")
        allowed = ctx.setting("allowed_entities") or []
        if not isinstance(allowed, list):
            raise PluginConfigError("smart_home: settings.allowed_entities must be a list")
        self.allowed = {str(e).strip().lower() for e in allowed if str(e).strip()}
        bad = sorted(e for e in self.allowed if e.split(".", 1)[0] not in CONTROLLABLE_DOMAINS)
        if bad:
            raise PluginConfigError(f"smart_home: these entities aren't in an on/off domain "
                                    f"({', '.join(sorted(CONTROLLABLE_DOMAINS))}): {', '.join(bad)}")
        self.confirm = bool(ctx.setting("confirm_control", True))

    def skills(self):
        entity = {"type": "object", "properties": {
            "entity_id": {"type": "string", "description": "e.g. light.living_room"}},
            "required": ["entity_id"]}
        caps = frozenset({"network", "home.control"})
        markers = ("lights", "switch on", "switch off", "turn on", "turn off",
                   "batti", "pankha", "लाइट", "पंखा")
        allowed = ", ".join(sorted(self.allowed)) or "none configured"
        return [
            SkillSpec(name="home_state", description=f"Read a home device's state. Allowed: {allowed}.",
                      parameters=entity, handler=self.state, markers=markers, capabilities=caps),
            SkillSpec(name="home_turn_on", description=f"Turn a home device on. Allowed: {allowed}.",
                      parameters=entity, handler=lambda entity_id: self.switch(entity_id, True),
                      requires_confirmation=self.confirm, markers=markers, capabilities=caps,
                      describe=lambda a: f"turn on {a.get('entity_id')}"),
            SkillSpec(name="home_turn_off", description=f"Turn a home device off. Allowed: {allowed}.",
                      parameters=entity, handler=lambda entity_id: self.switch(entity_id, False),
                      requires_confirmation=self.confirm, markers=markers, capabilities=caps,
                      describe=lambda a: f"turn off {a.get('entity_id')}"),
        ]

    def _entity(self, entity_id: str) -> str:
        entity = entity_id.strip().lower()
        if entity not in self.allowed:
            raise SkillError(f"'{entity_id}' isn't in the allowed device list")
        return entity

    def _call(self, method: str, path: str, **kwargs):
        r = request(self.session, method, f"{self.base_url}{path}", service="Home Assistant",
                    headers={"Authorization": f"Bearer {self.token}"}, **kwargs)
        if r.status_code == 401:
            raise SkillError("Home Assistant rejected the token")
        if r.status_code == 404:
            raise SkillError("Home Assistant doesn't know that device")
        if r.status_code >= 400:
            raise SkillError(f"Home Assistant returned HTTP {r.status_code}")
        return r

    def state(self, entity_id: str) -> dict:
        entity = self._entity(entity_id)
        data = json_or_error(self._call("GET", f"/api/states/{entity}"), "Home Assistant")
        return ok(entity_id=entity, state=data.get("state"),
                  name=(data.get("attributes") or {}).get("friendly_name"))

    def switch(self, entity_id: str, on: bool) -> dict:
        entity = self._entity(entity_id)
        domain = entity.split(".", 1)[0]
        service = "turn_on" if on else "turn_off"
        self._call("POST", f"/api/services/{domain}/{service}", json={"entity_id": entity})
        return ok(entity_id=entity, requested="on" if on else "off")


PLUGIN_CLASS = SmartHomePlugin
