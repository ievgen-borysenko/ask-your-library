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

# Shorter than this, a value is looked for in PRINTED text only as a delimited
# token (`_found`): looked for anywhere there, a one- to three-character value
# would hide every line holding that letter or digit by chance — inside a
# folder's name, a port, a model's tag. In the RAW values a text was made
# from it is looked for anywhere (`holds_protected`), because that is where an
# interpolation lands, joined to whatever is around it (`model8zQ`).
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


def holds_protected(printed: Iterable[str], raw: Iterable[str] = (), *,
                    environ: Mapping[str, str] | None = None) -> bool:
    """Whether a text holds the value of a protected variable of `environ`
    (the process environment by default) — the value as set, and the value
    with surrounding whitespace stripped. Values in NOT_SECRET and blank ones
    are never matched.

    `printed` is what the caller would print; `raw` is the value, as set, of
    every setting that text was made from. Both are asked, because a printed
    form is not always the value as set: a URL is cut to its scheme and host,
    a path is normalised, and either can print part of a protected value the
    printed text no longer holds whole. In `printed` a value is found by
    `_found`: anywhere from MATCH_MIN characters, as a delimited token below
    that. In `raw` it is found anywhere, whatever its length: an interpolation
    lands in a raw value, and joined to the text around it (`model${PIN}`
    is `model8zQ`, `https://h${PIN}.example`) a short value is no token.

    The accepted cost: a line made from a setting whose raw value holds a one-
    to three-character protected value anywhere — by interpolation or by
    chance (a PIN `11` and an `OLLAMA_URL` on port 11434) — is hidden. A
    short value in printed text that was not made from it (a folder's name in
    a path found from the working directory) still has to be a token."""
    printed = [text for text in printed if text]
    raw = [text for text in raw if text]
    for name, value in (os.environ if environ is None else environ).items():
        if not value or not is_protected_name(name):
            continue
        stripped = value.strip()
        if not stripped or stripped.lower() in NOT_SECRET:
            continue
        for form in {value, stripped}:
            if any(form in text for text in raw) or any(_found(form, text) for text in printed):
                return True
    return False
