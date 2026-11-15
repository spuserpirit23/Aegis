"""Post a message to a Discord channel through a webhook.

Create a webhook in the channel's settings (Integrations > Webhooks) and put
its URL in .env as DISCORD_WEBHOOK_URL. Sending is outward-facing, so it
always waits for the speaker's "yes", and @everyone / role / user mentions
are disabled so a message can never ping people.
"""
from __future__ import annotations

from plugins.api import Plugin, PluginConfigError, PluginManifest, SkillError, SkillSpec, ok
from plugins.builtin._http import new_session, request

MAX_LENGTH = 2000  # Discord's limit for message content


class DiscordPlugin(Plugin):
    manifest = PluginManifest(
        name="discord", version="1.0.0", api_version="1.0",
        description="Send a message to a Discord channel via webhook.",
        capabilities=frozenset({"network", "messaging.send"}),
        config_defaults={"username": "Aegis"},
        secrets=("DISCORD_WEBHOOK_URL",),
    )

    def __init__(self, session=None):
        super().__init__()
        self.session = session or new_session()

    def configure(self, ctx):
        super().configure(ctx)
        self.webhook = ctx.secret("DISCORD_WEBHOOK_URL")
        if not self.webhook.startswith(("https://discord.com/api/webhooks/",
                                        "https://discordapp.com/api/webhooks/")):
            raise PluginConfigError("discord: DISCORD_WEBHOOK_URL is not a Discord webhook URL")
        self.username = str(ctx.setting("username") or "Aegis")[:80]

    def skills(self):
        return [SkillSpec(
            name="discord_send",
            description="Post a message to the user's configured Discord channel.",
            parameters={"type": "object", "properties": {
                "message": {"type": "string", "description": f"At most {MAX_LENGTH} characters"}},
                "required": ["message"]},
            handler=self.send,
            requires_confirmation=True,
            describe=lambda a: f"post to Discord: \"{str(a.get('message', ''))[:80]}\"",
            markers=("discord", "message the server", "post to discord"),
            capabilities=frozenset({"network", "messaging.send"}),
        )]

    def send(self, message: str) -> dict:
        message = message.strip()
        if not message:
            raise SkillError("the message is empty")
        if len(message) > MAX_LENGTH:
            raise SkillError(f"the message is {len(message)} characters; Discord allows {MAX_LENGTH}")
        r = request(self.session, "POST", self.webhook, service="Discord",
                    json={"content": message, "username": self.username,
                          "allowed_mentions": {"parse": []}})
        if r.status_code == 429:
            raise SkillError("Discord is rate-limiting; try again in a minute")
        if r.status_code in (401, 403, 404):
            raise SkillError("Discord rejected the webhook; it may have been deleted")
        if r.status_code >= 400:
            raise SkillError(f"Discord returned HTTP {r.status_code}")
        return ok(sent=True, characters=len(message))


PLUGIN_CLASS = DiscordPlugin
