"""Spotify playback control through the Spotify Web API.

Needs a Spotify app (client id + secret) and a refresh token for your
account with the scopes user-modify-playback-state and
user-read-currently-playing. Playback control also needs Spotify Premium and
an active device (the Spotify app open somewhere). Set in .env:
    SPOTIFY_CLIENT_ID, SPOTIFY_CLIENT_SECRET, SPOTIFY_REFRESH_TOKEN
"""
from __future__ import annotations

import threading
import time

from plugins.api import Plugin, PluginManifest, SkillError, SkillSpec, ok
from plugins.builtin._http import json_or_error, new_session, request

TOKEN_URL = "https://accounts.spotify.com/api/token"
API = "https://api.spotify.com/v1"


class SpotifyPlugin(Plugin):
    manifest = PluginManifest(
        name="spotify", version="1.0.0", api_version="1.0",
        description="Play, pause and report music on the user's Spotify account.",
        capabilities=frozenset({"network", "media.control"}),
        secrets=("SPOTIFY_CLIENT_ID", "SPOTIFY_CLIENT_SECRET", "SPOTIFY_REFRESH_TOKEN"),
    )

    def __init__(self, session=None, clock=time.time):
        super().__init__()
        self.session = session or new_session()
        self.clock = clock
        self._token: str | None = None
        self._token_expires = 0.0
        self._token_lock = threading.Lock()

    def configure(self, ctx):
        super().configure(ctx)
        # All three are required; a missing one fails configure, not a turn.
        self.client_id = ctx.secret("SPOTIFY_CLIENT_ID")
        self.client_secret = ctx.secret("SPOTIFY_CLIENT_SECRET")
        self.refresh_token = ctx.secret("SPOTIFY_REFRESH_TOKEN")

    def skills(self):
        caps = frozenset({"network", "media.control"})
        markers = ("spotify", "play song", "play music", "pause music", "gaana", "gaana bajao",
                   "gaana chalao", "गाना")
        return [
            SkillSpec(
                name="spotify_play",
                description=("Play music on the user's Spotify. With a query, search for a track "
                             "and play it; with no query, resume playback."),
                parameters={"type": "object", "properties": {
                    "query": {"type": "string", "description": "Song, artist or album; optional"}}},
                handler=self.play, markers=markers, capabilities=caps,
                describe=lambda a: f"play {a['query']!s} on Spotify" if a.get("query")
                else "resume Spotify"),
            SkillSpec(
                name="spotify_pause", description="Pause the user's Spotify playback.",
                parameters={"type": "object", "properties": {}},
                handler=self.pause, markers=markers, capabilities=caps,
                describe=lambda a: "pause Spotify"),
            SkillSpec(
                name="spotify_now_playing", description="Say what is playing on Spotify now.",
                parameters={"type": "object", "properties": {}},
                handler=self.now_playing, markers=markers, capabilities=caps),
        ]

    # -- auth --------------------------------------------------------

    def _access_token(self) -> str:
        with self._token_lock:
            if self._token and self.clock() < self._token_expires:
                return self._token
            r = request(self.session, "POST", TOKEN_URL, service="Spotify",
                        data={"grant_type": "refresh_token", "refresh_token": self.refresh_token},
                        auth=(self.client_id, self.client_secret))
            if r.status_code != 200:
                raise SkillError(f"Spotify sign-in failed (HTTP {r.status_code}); "
                                 f"check the SPOTIFY_* settings")
            data = json_or_error(r, "Spotify")
            self._token = data["access_token"]
            self._token_expires = self.clock() + int(data.get("expires_in", 3600)) - 60
            return self._token

    def _api(self, method: str, path: str, **kwargs):
        headers = {"Authorization": f"Bearer {self._access_token()}"}
        r = request(self.session, method, f"{API}{path}", service="Spotify",
                    headers=headers, **kwargs)
        if r.status_code == 404 and method != "GET":
            raise SkillError("no active Spotify device; open Spotify on a phone or computer first")
        if r.status_code == 403:
            raise SkillError("Spotify refused: playback control needs Spotify Premium")
        if r.status_code == 401:
            self._token = None
            raise SkillError("Spotify sign-in expired; try again")
        if r.status_code >= 400:
            raise SkillError(f"Spotify returned HTTP {r.status_code}")
        return r

    # -- skills ------------------------------------------------------

    def play(self, query: str | None = None) -> dict:
        if not query:
            self._api("PUT", "/me/player/play")
            return ok(action="resumed")
        r = self._api("GET", "/search", params={"q": query, "type": "track", "limit": 1})
        items = (json_or_error(r, "Spotify").get("tracks") or {}).get("items") or []
        if not items:
            raise SkillError(f"no Spotify track found for '{query}'")
        track = items[0]
        self._api("PUT", "/me/player/play", json={"uris": [track["uri"]]})
        return ok(action="playing", track=track.get("name"),
                  artists=[a.get("name") for a in track.get("artists", [])])

    def pause(self) -> dict:
        self._api("PUT", "/me/player/pause")
        return ok(action="paused")

    def now_playing(self) -> dict:
        r = self._api("GET", "/me/player/currently-playing")
        if r.status_code == 204 or not r.content:
            return ok(playing=False)
        data = json_or_error(r, "Spotify")
        item = data.get("item") or {}
        return ok(playing=bool(data.get("is_playing")), track=item.get("name"),
                  artists=[a.get("name") for a in item.get("artists", [])])


PLUGIN_CLASS = SpotifyPlugin
