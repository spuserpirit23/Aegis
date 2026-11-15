"""Facial expression for the animated face, derived from measured state.

The face shows AEGIS's own regulated response tendency (brain/emotion_context.py),
never a mirror of the user. Mapping lives here rather than in the Godot UI so
it is tested with the rest of the emotion pipeline; the UI just renders the
``expression`` and ``intensity`` it is given.
"""

from __future__ import annotations

# Expressions the Godot ExpressionController implements.
EXPRESSIONS = ("NEUTRAL", "HAPPY", "SAD", "ANGRY", "SURPRISED", "THINKING", "CONFUSED", "CONCERNED")

_TENDENCY_TO_EXPRESSION = {
    # Positive tendencies.
    "happy": "HAPPY", "joyful": "HAPPY", "excited": "HAPPY", "amused": "HAPPY",
    "grateful": "HAPPY", "hopeful": "HAPPY", "proud": "HAPPY", "loving": "HAPPY",
    # Regulation turns negative user states into steady concern. Should a
    # provider ever hand AEGIS a raw negative label, it still shows concern,
    # never anger: the face must not escalate with the speaker.
    "concerned": "CONCERNED", "sad": "CONCERNED", "angry": "CONCERNED",
    "frustrated": "CONCERNED", "afraid": "CONCERNED", "anxious": "CONCERNED",
    "disappointed": "CONCERNED", "lonely": "CONCERNED", "guilty": "CONCERNED",
    # Cognitive states.
    "thinking": "THINKING", "curious": "THINKING", "focused": "NEUTRAL",
    "confused": "CONFUSED", "cautious": "CONFUSED",
    "surprised": "SURPRISED",
    # Resting states.
    "neutral": "NEUTRAL", "calm": "NEUTRAL", "relaxed": "NEUTRAL",
}

# A non-neutral expression is never drawn weaker than this, so a mild but
# real tendency is still visible; full engine intensity reaches the full pose.
_MIN_VISIBLE_WEIGHT = 0.35
# While a reply is being generated the face shows it is working on it.
_THINKING_WEIGHT = 0.7


def expression_for(tendency: str | None) -> str:
    return _TENDENCY_TO_EXPRESSION.get((tendency or "").strip().lower(), "NEUTRAL")


def face_state(context, status: str = "ready") -> dict:
    """Face pose for a ResponseEmotionContext and the bridge's current status.

    ``source`` says what drove the pose: "emotion" (the engine's tendency),
    "status" (a processing state such as thinking) or "baseline" (no
    emotional evidence yet)."""
    aegis = context.aegis
    tendency = aegis.tendency
    raw = max(0.0, min(1.0, float(aegis.intensity)))
    expression = expression_for(tendency)

    if status in ("thinking", "transcribing"):
        return {"expression": "THINKING", "intensity": _THINKING_WEIGHT,
                "tendency": tendency, "engine_intensity": round(raw, 3), "source": "status"}

    if expression == "NEUTRAL" or raw <= 0.0:
        expression, weight = "NEUTRAL", 0.0
    else:
        weight = _MIN_VISIBLE_WEIGHT + (1.0 - _MIN_VISIBLE_WEIGHT) * raw
    source = "baseline" if aegis.source == "baseline" else "emotion"
    return {"expression": expression, "intensity": round(weight, 3),
            "tendency": tendency, "engine_intensity": round(raw, 3), "source": source}
