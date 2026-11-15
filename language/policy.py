"""
Reply-language policy appended to any model prompt.

Provider-neutral: the language engine attaches this to every generation
request (``context["language_instruction"]``), so whichever model backend
answers receives the same rule without knowing about language detection.

Hindi follows the user's writing style: Devanagari in, Devanagari out;
romanized Hindi/Hinglish in, romanized Hinglish out. English stays English.
"""

LANGUAGE_NAMES = {"en": "English", "hi": "Hindi"}


def language_instruction(lang: str | None, style: str | None = None) -> str:
    """``style`` is the reply script for Hindi: "latin" (Hinglish) or
    anything else (Devanagari)."""
    lang = (lang or "en").lower()
    if lang == "hi" and style == "latin":
        # No sample sentence here: small local models copied it verbatim into
        # replies. Local prompts get example_exchange() as a chat turn instead.
        return (
            "[LANGUAGE]\n"
            "The user writes Hindi in Roman (Latin) letters, Hinglish style. Reply "
            "the same way: Hindi words written in Roman letters, mixing in everyday "
            "English words naturally as the user does. Do not use Devanagari script, "
            "and do not switch to plain English."
        )
    if lang == "hi":
        return (
            "[LANGUAGE]\n"
            "Reply in pure Hindi written in Devanagari script, not Hinglish. "
            "Do not mix Hindi and English words unless the user explicitly asks "
            "for a switch or code-mixing. Keep the sentence structure, "
            "vocabulary, and tone natural for Hindi."
        )
    name = LANGUAGE_NAMES.get(lang, f"the language with code '{lang}'")
    return (
        "[LANGUAGE]\n"
        f"Reply in {name}. Match the user's language unless they ask you to switch."
    )


_HINGLISH_EXAMPLE = [
    {"role": "user", "content": "kaise ho aap?"},
    {"role": "assistant", "content": "Main badhiya hoon, thanks! Aap batao, aaj ka din kaisa raha?"},
]


def example_exchange(lang: str | None, style: str | None = None) -> list[dict[str, str]]:
    """A one-turn example conversation to put before the history in a small
    local model's prompt. Small models follow the shape of prior turns far
    more than system text: on Hinglish this kept replies in romanized Hindi
    without the verbatim copying a sample sentence in the instruction caused.
    Empty when no example is needed (English, Devanagari Hindi)."""
    if (lang or "").lower() == "hi" and style == "latin":
        return [dict(m) for m in _HINGLISH_EXAMPLE]
    return []
