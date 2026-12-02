"""Which values in the environment are protected, and whether a text holds one.

One rule for every place that prints text made from the configuration before
anything else can check it: `ayl init --print-env-resolution`, which prints
every line through it (`init_cmd.held_back`), and the errors `config` prints at
import about a configuration file it cannot read.

A variable is protected when its NAME carries a part of `NAME_PARTS`, in any
case — the OpenRouter key, a LangSmith key, any `*_TOKEN`, `*_SECRET`,
`*_PASSWORD`, `*_PASSWD`, `*_PASS` or `*_PASSPHRASE` the shell happens to
hold, `my_service_password` as well — unless the name is one of
`NOT_SECRET_NAMES`. It covers at least every name the installer's
`is_secret_name` covers (`scripts/install-mac.sh`), which prints the same
resolution before this package is installed. Its
value is protected wherever it turns up, because a `.env` may interpolate it
into any other setting (`${OPENROUTER_API_KEY}`).

Compare-only: `holds_protected` answers yes or no and nothing else. No value is
returned, kept, logged, hashed or substituted into anything, so a caller can
only print its own text whole or print a fixed line instead of it.

Imports nothing from this package, so `config` can use it at import.
"""
import os
from collections.abc import Iterable, Mapping

# A variable whose name carries one of these, in any case, holds a protected
# value. `PASS` covers `PASSWORD`, `PASSWD`, `PASSPHRASE` and `_PASS`; like
# `KEY` it over-matches (`COMPASS`, `MONKEY`), which hides lines and never
# prints a value.
NAME_PARTS = ("KEY", "TOKEN", "SECRET", "PASS")

# Variables whose names only look protected: switches that hold no secret by
# what they are, known by name (Hugging Face's `TOKENIZERS_PARALLELISM` and
# `HF_HUB_DISABLE_IMPLICIT_TOKEN`, zsh's `KEYTIMEOUT`, and this project's
# `AYL_ALLOW_START_WITHOUT_KEY`, which `ui/app.py` reads as `1` or not and
# nothing else). Matched exactly but
# for case, and the only exemption by name: whatever value any other
# protected variable holds — `false` and `1` included — is a value that may
# be a credential, and it is looked for like any other.
NOT_SECRET_NAMES = frozenset({"TOKENIZERS_PARALLELISM", "HF_HUB_DISABLE_IMPLICIT_TOKEN",
                              "KEYTIMEOUT", "AYL_ALLOW_START_WITHOUT_KEY"})


def is_protected_name(name: str) -> bool:
    """Whether the variable called `name` holds a protected value: its name,
    upper-cased, carries a part of NAME_PARTS and is not one of
    NOT_SECRET_NAMES."""
    folded = name.upper()
    return folded not in NOT_SECRET_NAMES and any(part in folded for part in NAME_PARTS)


def holds_protected(texts: Iterable[str], *, environ: Mapping[str, str] | None = None) -> bool:
    """Whether any of `texts` holds, anywhere, the value of a protected
    variable of `environ` (the process environment by default): the value as
    set, or the value with surrounding whitespace stripped. Whatever its
    length, a value is a plain substring test — no token boundary, no
    allow-list of values — so a short PIN joined to a folder's name or to an
    interpolated model name (`model8zQ`) is found as well as a whole key. A
    value that is empty or whitespace alone holds nothing printable, and is
    not looked for: matched, it would hide every line with a space in it.

    A caller passes what it would print AND the raw value of every setting
    that text was made from, because a printed form is not always the value as
    set: a URL is cut to its scheme and host, a path is normalised, and
    either can print part of a protected value the printed text no longer
    holds whole.

    The accepted cost: a one- to three-character protected value turns up in
    many texts by chance — a letter of a folder's name, a digit of a port —
    and every one of them is held back. That hides lines; it never prints a
    value."""
    texts = [text for text in texts if text]
    for name, value in (os.environ if environ is None else environ).items():
        if not is_protected_name(name) or not value.strip():
            continue
        for form in {value, value.strip()}:
            if any(form in text for text in texts):
                return True
    return False
