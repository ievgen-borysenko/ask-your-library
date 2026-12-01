"""Which values in the environment are protected, and whether a text holds one.

One rule for every place that prints text made from the configuration before
anything else can check it: `ayl init --print-env-resolution`, which prints
every line through it (`init_cmd.held_back`), and the errors `config` prints at
import about a configuration file whose path is made from `AYL_HOME`.

A variable is protected when its NAME carries a part of `NAME_PARTS` — the
OpenRouter key, a LangSmith key, any `*_TOKEN`, `*_SECRET` or `*_PASSWORD` the
shell happens to hold. Its value is protected wherever it turns up, because a
`.env` may interpolate it into any other setting (`${OPENROUTER_API_KEY}`).

Compare-only: `holds_protected` answers yes or no and nothing else. No value is
returned, kept, logged, hashed or substituted into anything, so a caller can
only print its own text whole or print a fixed line instead of it.

Imports nothing from this package, so `config` can use it at import.
"""
import os
from collections.abc import Iterable, Mapping

# A variable whose name carries one of these holds a protected value.
NAME_PARTS = ("KEY", "TOKEN", "SECRET", "PASSWORD")

# Shorter than this, a value is looked for only as a delimited token (below):
# looked for anywhere, a one- to three-character value would hide every text
# holding that letter or digit, and a value that short is found where it was
# interpolated as a token of its own (`model-8zQ`, `https://8zQ.example`).
MATCH_MIN = 4

# Values no credential has, compared case-insensitively and never matched:
# a variable whose name only looks protected holds them as switches
# (`TOKENIZERS_PARALLELISM=false`, zsh's `KEYTIMEOUT=1`), and matching them
# would hide every line that says `false` or holds a `1`. A blank value is
# not matched either: it holds nothing to print.
NOT_SECRET = frozenset({"true", "false", "yes", "no", "on", "off", "0", "1"})


def is_protected_name(name: str) -> bool:
    """Whether the variable called `name` holds a protected value."""
    return any(part in name for part in NAME_PARTS)


def _found(value: str, text: str) -> bool:
    """Whether `value` is in `text`: anywhere when it is MATCH_MIN characters
    or longer, else as a delimited token — an occurrence whose first and last
    characters, where they are letters or digits, do not continue into a
    letter or a digit of `text` (or sit at its edge). A value that starts or
    ends with punctuation is not held to a boundary on that side, so `-8z`
    in `model-8z` and `/` in any path are found."""
    if len(value) >= MATCH_MIN:
        return value in text
    at = text.find(value)
    while at != -1:
        end = at + len(value)
        opens = not value[0].isalnum() or at == 0 or not text[at - 1].isalnum()
        closes = not value[-1].isalnum() or end == len(text) or not text[end].isalnum()
        if opens and closes:
            return True
        at = text.find(value, at + 1)
    return False


def holds_protected(texts: Iterable[str], environ: Mapping[str, str] | None = None) -> bool:
    """Whether any of `texts` holds the value of a protected variable of
    `environ` (the process environment by default): the value as set, and the
    value with surrounding whitespace stripped, each by `_found`. Values in
    NOT_SECRET and blank ones are never matched.

    A caller passes what it prints AND what that was made from — the raw
    value of every setting the text was built from — because a printed form
    is not always the value as set: a URL is cut to its scheme and host, a
    path is normalised, and either can carry part of a protected value that
    the printed text alone no longer holds whole."""
    texts = [text for text in texts if text]
    for name, value in (os.environ if environ is None else environ).items():
        if not value or not is_protected_name(name):
            continue
        stripped = value.strip()
        if not stripped or stripped.lower() in NOT_SECRET:
            continue
        for form in {value, stripped}:
            if any(_found(form, text) for text in texts):
                return True
    return False
