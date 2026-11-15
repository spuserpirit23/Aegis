"""Example plugin: dice and coins. The smallest useful Aegis plugin.

Shows: a manifest, settings with defaults, two skills, a JSON Schema for
arguments, a guest-level permission, routing markers, and a SkillError for
an expected failure. No network, no hardware, no secrets.

Run it (from the project root):
    AEGIS_PLUGINS_DIR=examples/hello_plugin \
    AEGIS_PLUGINS_CONFIG=examples/hello_plugin/plugins.yaml  aegis start --cli
Skills are called by the cloud model, so a GEMINI_API_KEY is needed for
Aegis to use them in conversation; the tests call them directly.
"""
from __future__ import annotations

import random

from aegis.plugins import Plugin, PluginConfigError, PluginManifest, SkillError, SkillSpec, ok


class DicePlugin(Plugin):
    manifest = PluginManifest(
        name="dice",
        version="1.0.0",
        api_version="1.0",                     # the plugin API this targets
        description="Roll dice and flip coins.",
        capabilities=frozenset(),              # needs no network, hardware or data
        config_defaults={"max_dice": 10, "seed": None},
    )

    def configure(self, ctx):
        super().configure(ctx)                 # keeps ctx on self.ctx
        self.max_dice = int(ctx.setting("max_dice", 10))
        if self.max_dice < 1:
            raise PluginConfigError("dice: max_dice must be at least 1")
        self.rng = random.Random(ctx.setting("seed"))   # a seed makes tests repeatable

    def skills(self):
        return [
            SkillSpec(
                name="roll_dice",
                description="Roll one or more dice and report each result and the total.",
                parameters={"type": "object", "properties": {
                    "sides": {"type": "integer", "description": "Sides per die, default 6"},
                    "count": {"type": "integer", "description": "How many dice, default 1"}}},
                handler=self.roll,
                min_status="guest",            # harmless: anyone may use it
                markers=("roll a die", "roll dice", "dice", "paasa"),
            ),
            SkillSpec(
                name="flip_coin",
                description="Flip a coin: heads or tails.",
                parameters={"type": "object", "properties": {}},
                handler=self.flip,
                min_status="guest",
                markers=("flip a coin", "toss a coin", "sikka"),
            ),
        ]

    def roll(self, sides: int | None = None, count: int | None = None) -> dict:
        sides, count = int(sides or 6), int(count or 1)
        if sides < 2:
            raise SkillError("a die needs at least 2 sides")    # expected failure: told to the user
        if not 1 <= count <= self.max_dice:
            raise SkillError(f"I can roll between 1 and {self.max_dice} dice")
        rolls = [self.rng.randint(1, sides) for _ in range(count)]
        return ok(sides=sides, rolls=rolls, total=sum(rolls))

    def flip(self) -> dict:
        return ok(result=self.rng.choice(["heads", "tails"]))


PLUGIN_CLASS = DicePlugin                      # how the registry finds the plugin
