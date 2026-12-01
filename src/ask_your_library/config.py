"""Runtime settings, all overridable through environment variables.

With LIBRARY_DB_PATH unset, the index is the reader's own library,
$AYL_HOME/index (ADR-026), which `ayl add` fills. The demo library
`ayl init --demo` builds is a separate index, $AYL_HOME/demo/index, asked by
pointing LIBRARY_DB_PATH at it (ADR-028); so is any other LanceDB with the same
table layout (cards_<backend> / transcripts_<backend>). The answering model and
the embeddings default to a local Ollama. Where each setting is read from —
exported, the project's .env, $AYL_HOME/config.env — is ADR-027, below.
"""
import os
import shlex
import sys
from pathlib import Path
from typing import NamedTuple

from dotenv import dotenv_values, load_dotenv

from . import protected
from .hints import command

# --- where a setting comes from (ADR-027) --------------------------------------
# Highest first, and the same for every command — `ayl ask`, `ayl ui`, a script:
#   1. a variable exported in the environment;
#   2. the `.env` of the PROJECT the command is typed in (`project_env` below);
#   3. `$AYL_HOME/config.env`, the file `ayl init` writes;
#   4. the defaults in this file.
# python-dotenv never overrides a name that is already set, so loading the two
# files in this order is the whole rule. The `.env` is looked for here and not
# by `load_dotenv()`'s own search, which walks up from the CALLING FILE — this
# package — so a clone found its own `.env` from any directory and an installed
# wheel found none; and `find_dotenv(usecwd=True)` walks to `/`, so a `.env`
# in any ancestor (a home folder's, another tool's) overrode `config.env`.
PROJECT_MARKERS = (".git", "pyproject.toml")


def project_env(start: Path | None = None) -> Path | None:
    """The `.env` this process reads: in the working directory, or in a parent
    up to and including the nearest one that marks a project (a `.git` or a
    `pyproject.toml`), never above it. With no such marker above the working
    directory, only the working directory's own `.env` counts."""
    here = (Path.cwd() if start is None else Path(start)).absolute()
    folders = [here, *here.parents]
    boundary = next((at for at, folder in enumerate(folders)
                     if any((folder / marker).exists() for marker in PROJECT_MARKERS)), 0)
    return next((folder / ".env" for folder in folders[:boundary + 1]
                 if (folder / ".env").is_file()), None)


def _shown(path: Path, made_from: str | None, label: str) -> str:
    """A configuration file's path as an error at import prints it: whole,
    unless the path or the raw value of the setting it was made from
    (`made_from`: AYL_HOME for `config.env`) holds a protected value, and
    then `label`, which names the file by the setting alone. These errors
    come before any other check can run — `ayl init --print-env-resolution`
    included — and a `.env` may interpolate a key into AYL_HOME; the path is
    normalised on the way (`Path` collapses `//` and `/./`), so the raw value
    is judged as well as the printed path (`protected.holds_protected`, the
    rule that command prints every line by: a protected value of any length,
    found anywhere in either). The project's `.env` has no such setting: it is
    found from the working directory, and its path is judged as it is, so a
    folder whose name holds a protected value is not printed either.
    Compare-only."""
    raw = (os.environ.get(made_from) or "") if made_from else ""
    return label if protected.holds_protected((str(path), raw)) else str(path)


def _unreadable(shown: str, error: Exception) -> None:
    """A configuration file that cannot be read stops the process with one
    line naming it (`shown`, from `_shown`) and exit status 2 — the status
    every configuration refusal of `ayl init` and the installer uses —
    instead of a traceback out of an import."""
    print(f"error: {shown} cannot be read ({type(error).__name__}): every command reads it at its "
          f"start. Fix its permissions or its encoding (UTF-8), or move it aside, and run again.",
          file=sys.stderr)
    raise SystemExit(2)


CONFIG_ENV_LINE_RULE = ("Write config.env as plain NAME=value lines (every line with an =, "
                        "no ${...}) and run again.")


def _config_env_values(path: Path) -> dict:
    """`$AYL_HOME/config.env` as python-dotenv reads it — after refusing the
    two forms the installer's reader refuses, with the same one-line message:
    a line with no `=` (python-dotenv holds the name with no value) and a
    `${...}` (which it expands). `ayl init` writes neither. The file is named
    in either message as `_shown` allows."""
    shown = _shown(path, "AYL_HOME", "$AYL_HOME/config.env")
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        _unreadable(shown, error)
    for number, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        reason = ("no = on the line, so python-dotenv holds the name with no value at all"
                  if "=" not in stripped else
                  "a ${...} interpolation, which python-dotenv expands from the environment"
                  if "${" in stripped.split("=", 1)[1] else None)
        if reason:
            print(f"error: {shown}, line {number}: {reason}. {CONFIG_ENV_LINE_RULE}",
                  file=sys.stderr)
            raise SystemExit(2)
    return dotenv_values(path)


EXPORTED = frozenset(os.environ)
PROJECT_ENV = project_env()
if PROJECT_ENV is not None:
    try:
        load_dotenv(PROJECT_ENV)
    except (OSError, UnicodeDecodeError) as _error:
        # Found from the working directory, not made from a setting; judged
        # all the same, as every path an error here prints is.
        _unreadable(_shown(PROJECT_ENV, None, "the project's .env"), _error)

# --- storage ---------------------------------------------------------------
# The reader's own folder, OUTSIDE any checkout (ADR-026): the home of what this
# machine builds for the reader. The index defaults to $AYL_HOME/index (below),
# the scratchpads to $AYL_HOME/scratch and the web chat's state to $AYL_HOME/ui
# (`ask_your_library.home`), the engineer's shelf's local cards live in
# $AYL_HOME/cards/tech, and the reader's own books are the index. Every one of
# them is refused inside a git work tree, wherever its path came from, unless
# AYL_ALLOW_WORK_TREE=1 (`ask_your_library.home`, ADR-032) — .gitignore is not
# a boundary.
# Blank or whitespace-only means the default, as for LIBRARY_DB_PATH below: a
# folder named " " in the working directory is nobody's home.
_ayl_home = os.environ.get("AYL_HOME") or ""
AYL_HOME = Path(_ayl_home if _ayl_home.strip() else "~/AskYourLibrary").expanduser()

# The third layer. Read after AYL_HOME is decided, and never its AYL_HOME line:
# the file cannot move the folder it lives in. Not `load_dotenv`, which would
# export that line — this process keeps the home it found the file in, while
# every child it starts (the web chat's server, `ayl init`'s doctor and demo
# build) would resolve the other folder.
HOME_CONFIG = AYL_HOME / "config.env"
if HOME_CONFIG.is_file():
    for _name, _value in _config_env_values(HOME_CONFIG).items():
        if _name != "AYL_HOME" and _name not in os.environ and _value is not None:
            os.environ[_name] = _value


def setting_source(variable: str) -> str:
    """Which layer of the rule above decided `variable`: `exported`, the
    `.env` path, the `config.env` path, or `default`. What `ayl init
    --print-env-resolution` prints beside each value; a read, nothing else."""
    if variable in EXPORTED:
        return "exported"
    for path in (PROJECT_ENV, HOME_CONFIG):
        if path is None or not path.is_file():
            continue
        if path == HOME_CONFIG and variable == "AYL_HOME":
            continue
        if variable in dotenv_values(path):
            return str(path)
    return "default"

# --- embeddings ------------------------------------------------------------
# Backend selects both the embedder and the table suffix, so query and document
# vectors always come from the same model.
# The values each of the two mode switches accepts, EMBED_BACKEND here and
# LLM_BACKEND below; `ayl init` checks both against this tuple.
BACKENDS = ("ollama", "openrouter")
EMBED_BACKEND = os.environ.get("EMBED_BACKEND", "ollama")
if EMBED_BACKEND not in BACKENDS:
    # Refused here, at import like LLM_BACKEND below, and not at the first
    # embedding: every command builds its table names from it, and the
    # preflight of `ayl doctor`, `ayl books` and `ayl ask` printed them
    # ("missing tables: transcripts_<value>"). Blank is refused too: no
    # embedder answers to it. The setting is named, not its value: a `.env`
    # may interpolate anything into it, a key included. One line and exit 2,
    # as `_unreadable` above, not a traceback: `ayl init` and the installer
    # refuse this value with 2 and no traceback, and the test of that parity
    # (tests/test_install_script.py) holds them to it.
    print(f"error: EMBED_BACKEND must be {' or '.join(map(repr, BACKENDS))} (blank is not the "
          f"default for this one); the value set is neither (not shown). Fix it where it is set, "
          f"and run again.", file=sys.stderr)
    raise SystemExit(2)
OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434")
OLLAMA_EMBED_MODEL = os.environ.get("OLLAMA_EMBED_MODEL", "bge-m3")
OPENROUTER_EMBED_MODEL = os.environ.get("OPENROUTER_EMBED_MODEL", "openai/text-embedding-3-small")

def tables_for(backend: str) -> dict[str, str]:
    """The two table names of an index built by `backend`.

    A function and not only the pair below, because a command may be pointed at
    ANOTHER index than the configured one — `--db <dir> --backend <name>` — and
    the checks over it must ask for that index's tables, not this process's."""
    return {
        "cards": f"cards_{backend}",              # distilled book cards (plot / characters / takeaways)
        "transcripts": f"transcripts_{backend}",  # full book text, chapter-aware chunks
    }


TABLES = tables_for(EMBED_BACKEND)

# --- where the index is (ADR-026) ---------------------------------------------
# The index used to default to `data/lancedb`, relative, i.e. wherever the
# command was typed. Its default is now $AYL_HOME/index. An index already built
# at the old place is not moved, copied or deleted by anything here: it is
# READ where it is, with one line saying so, until LEGACY_DB_SUNSET, when that
# clause becomes an error naming the same two commands. 0.6.0 and not 0.5.0:
# 0.4.0 was never tagged, so a 0.3.1 reader would have had no release of
# warning at all, and 0.6.0 is where the two old command names go too.
# tests/test_db_path.py fails once the package version reaches this number
# while clause 2 still answers with a path, so the bump cannot pass silently.
LEGACY_DB_PATH = Path("data") / "lancedb"
LEGACY_DB_SUNSET = "0.6.0"


class DbPathChoice(NamedTuple):
    """Which index a process opens when no `--db` names one, and why.

    `clause` is the rule that decided it: 1 `LIBRARY_DB_PATH` is set, 2 an index
    built before the move is in the working directory's `data/lancedb`, 3 the
    default under `AYL_HOME`. `reason` is the sentence `ayl doctor` prints."""
    path: Path
    clause: int
    reason: str


def resolve_db_path(named: str | None = None, cwd: Path | None = None,
                    backend: str | None = None, home: Path | None = None) -> DbPathChoice:
    """The three-clause rule, in order. Pure: it reads, and prints and creates
    nothing, so it can run at import — `--help` and `--version` included.
    Which path it picks says nothing about whether that path may be used: the
    git-work-tree refusal applies to the index whatever clause chose it, and
    is `confirm_db_path`'s, at the first use (ADR-032).

    1. `LIBRARY_DB_PATH` set (and not blank) -> that path, as written: no
       `AYL_HOME`, no notice. The developer's and CI's way to name an index,
       and every test's (tests/conftest.py pins it outside any checkout).
    2. Unset, and `<cwd>/data/lancedb` holds a `transcripts_<backend>` table ->
       that index, where it is. A `data/lancedb` without that table is not an
       index this configuration could answer from, and does not count.
    3. Otherwise -> `$AYL_HOME/index`, absolute, created by the first write.

    A blank `LIBRARY_DB_PATH` (a copied `.env` line with nothing after the
    `=`) is unset: `Path("")` is the working directory itself, which is no
    index anybody meant.

    `named` is the variable's value; None reads it from the environment. The
    others default to the working directory, `EMBED_BACKEND` and `AYL_HOME`."""
    if named is None:
        named = os.environ.get("LIBRARY_DB_PATH") or ""
    if named.strip():
        return DbPathChoice(Path(named), 1, "LIBRARY_DB_PATH is set, and this is the path it "
                                            "names")
    table = tables_for(EMBED_BACKEND if backend is None else backend)["transcripts"]
    legacy = (Path.cwd() if cwd is None else Path(cwd)).absolute() / LEGACY_DB_PATH
    if (legacy / f"{table}.lance").is_dir():
        return DbPathChoice(legacy, 2, (
            f"LIBRARY_DB_PATH is unset and the working directory holds an index at the old "
            f"default, {LEGACY_DB_PATH} (it has a {table} table): it is read where it is "
            f"until {LEGACY_DB_SUNSET}, and nothing is moved"))
    default = Path(AYL_HOME if home is None else home).expanduser().resolve() / "index"
    why = (f"{LEGACY_DB_PATH} here has no {table} table" if legacy.is_dir()
           else f"there is no {LEGACY_DB_PATH} in the working directory")
    return DbPathChoice(default, 3, f"LIBRARY_DB_PATH is unset and {why}, so the default "
                                    f"under AYL_HOME")


def legacy_db_move(choice: DbPathChoice, home: Path | None = None) -> str:
    """The move of a clause-2 index, as commands: back it up, restore it to the
    default, move the old folder away. The restore names both targets, the
    index and the chat database, so it lands in the same place whichever of
    the two is still at its old default — and it says to move the checkout's
    chat.db away too, because while that file is there the web chat keeps
    reading it and never the restored copy (`ui.launcher.chainlit_dir`).

    The old index is usually inside the checkout it was built in, and then
    `ayl backup` refuses to open it like every other command (ADR-032): the
    backup line carries `AYL_ALLOW_WORK_TREE=1` for that one command, which
    is what lets the copy out. The same when the chat database the backup
    reads is inside a work tree (a checkout's old `.chainlit/chat.db`): the
    backup opens it read-write, and is refused there without the override.

    Every path that lands in a command or an assignment is shell-quoted: the
    reader copies these lines into a terminal, and an `AYL_HOME` with a space
    in it would split the argument, one with a `$` or a backtick would run."""
    from .home import ALLOW_WORK_TREE, HIDDEN, git_work_tree_of, screened  # home imports this
    from .ingest.backup import default_chat_db               # imports this module too
    base = Path(AYL_HOME if home is None else home).expanduser().resolve()
    index, chat = shlex.quote(str(base / "index")), shlex.quote(str(base / "ui" / ".chainlit" /
                                                                  "chat.db"))
    chat_source = default_chat_db()
    reads_a_work_tree = (git_work_tree_of(choice.path) is not None
                         or (chat_source.is_file() and git_work_tree_of(chat_source) is not None))
    allow = f"{ALLOW_WORK_TREE}=1 " if reads_a_work_tree else ""
    then = (f"then move {LEGACY_DB_PATH} out of this directory, and the checkout's "
            f".chainlit/chat.db (with its -wal/-shm) if there is one")
    restore = command('ayl restore <dir>/<timestamp>')
    return screened(
        f"To move it: `{allow}{command('ayl backup <dir>')}`, then "
        f"`{restore} --db {index} --chat-db {chat}`, {then}",
        f"To move it: `{allow}{command('ayl backup <dir>')}`, then `{restore}` with --db "
        f"naming $AYL_HOME/index and --chat-db $AYL_HOME/ui/.chainlit/chat.db ({HIDDEN}), "
        f"{then}", base, kind="index")


def legacy_db_notice(choice: DbPathChoice, home: Path | None = None) -> str:
    """The one line a clause-2 process prints: the new default, the path being
    read, and the move, as commands (`legacy_db_move`). Printed only when the
    index may be read at all — outside any git work tree, or inside one with
    `AYL_ALLOW_WORK_TREE=1`. The way to keep it where it is names the folder
    with `LIBRARY_DB_PATH` (absolute, shell-quoted), so it outlives clause 2,
    which this same line says is going away; inside a work tree the override
    goes with it, since a `LIBRARY_DB_PATH` there is refused too."""
    from .home import ALLOW_WORK_TREE, HIDDEN, git_work_tree_of, screened  # home imports this
    base = Path(AYL_HOME if home is None else home).expanduser().resolve()
    keep = f"LIBRARY_DB_PATH={shlex.quote(str(Path(choice.path).absolute()))}"
    if git_work_tree_of(choice.path) is not None:
        keep += f" {ALLOW_WORK_TREE}=1"
    until = (f"the old place is read until {LEGACY_DB_SUNSET}, when it becomes an error. "
             f"Nothing is moved for you. {legacy_db_move(choice, home)}")
    return screened(
        f"note: reading the index at {choice.path}, the old default. The default is now "
        f"{base / 'index'} ($AYL_HOME/index); {until}; or set {keep} to keep the index where "
        f"it is.",
        f"note: reading the index at the old default, {LEGACY_DB_PATH} in the working directory "
        f"({HIDDEN}). The default is now $AYL_HOME/index; {until}; or set LIBRARY_DB_PATH to "
        f"its absolute path to keep the index where it is.",
        choice.path, Path(choice.path).absolute(), base, kind="index")


DB_CHOICE = resolve_db_path()
# The name every module imports. Decided once, at import, like every other knob
# here; what is NOT done at import is saying anything about it (`confirm_db_path`).
DB_PATH = DB_CHOICE.path



def db_path_persists(choice: DbPathChoice | None = None) -> bool:
    """Whether the index chosen without a `--db` is one the NEXT command, typed
    in a new shell, opens too — so a printed hint may name it by leaving the
    variable out.

    Yes for clause 3 (the default under AYL_HOME), and for clause 1 when
    LIBRARY_DB_PATH comes from a file: the project's `.env` or
    `$AYL_HOME/config.env` (`setting_source`). No for clause 1 from the
    process environment — exported, or written in front of the command
    (`LIBRARY_DB_PATH=~/x ayl add ~/books`), which the next shell does not
    have — and no for clause 2, an old index found in the working directory,
    which only a command typed in that same directory reads."""
    choice = DB_CHOICE if choice is None else choice
    if choice.clause == 3:
        return True
    return choice.clause == 1 and setting_source("LIBRARY_DB_PATH") != "exported"


# Whether this process has printed the clause-2 notice. Only the notice is said
# once: the work-tree check is made again on every call (`confirm_db_path`).
_db_notice_said = False


def refuse_index_in_work_tree(path: Path, choice: DbPathChoice | None = None) -> Path:
    """`path`, refused (`home.WorkTreeRefusal`, a RuntimeError) when it lies
    inside a git work tree and `AYL_ALLOW_WORK_TREE` is not `1` — whatever
    decided the path: clause 1, 2 or 3 of `resolve_db_path`, or a `--db`
    (ADR-032). The index holds the full text of the books it was built from,
    and since 0.5.0 those are the reader's own by default; what may never be
    committed is the content, so the rule follows it to every path setting.

    `choice`, when the path is the configured index, adds the move to a
    clause-2 refusal: an index at the old default sits in the checkout it was
    built in, and the reader is told how to get it out (`legacy_db_move`).

    The path is judged as the writers open it, and a leading `~` names two
    folders: the file operations of a restore or a move take `~/x` literally
    (`<cwd>/~/x`), while `lancedb.connect` expands it to `$HOME/x` on every
    open. A `LIBRARY_DB_PATH` keeps it literal, so both are judged, and either
    inside a work tree refuses; a `--db` was expanded by its command already."""
    from .home import WorkTreeRefusal, refuse_in_work_tree      # home imports this module
    given = Path(path)
    opened = [given] + ([given.expanduser()] if given.expanduser() != given else [])
    try:
        for each in opened:
            refuse_in_work_tree(each, "index")
    except WorkTreeRefusal as error:
        if choice is None or choice.clause != 2:
            raise
        raise WorkTreeRefusal(f"{error} It is the old default, {LEGACY_DB_PATH}, read from the "
                              f"working directory. {legacy_db_move(choice)}.") from None
    return path


def confirm_db_path() -> Path:
    """Called where a command is about to use the configured index — never at
    import, so `--help` and `--version` stay silent. On every call:

    - every clause checks `DB_PATH` itself — the path resolved at import, the
      one that will be opened, not `AYL_HOME` read again — and refuses it
      inside a git work tree (`refuse_index_in_work_tree`), naming
      LIBRARY_DB_PATH and AYL_ALLOW_WORK_TREE as the ways out (RuntimeError).
      Read commands are refused as well as writes: an index inside a checkout
      is already one `git add` from a commit, and a reader who only ever asks
      would otherwise never hear about it;
    - clause 2 then prints the notice (stderr, once per process: only the
      notice is remembered, never the consent — an override removed between
      two calls refuses the second, like any other sink, which reads it per
      call).

    Returns `DB_PATH`."""
    global _db_notice_said
    refuse_index_in_work_tree(DB_PATH, DB_CHOICE)
    if DB_CHOICE.clause == 2 and not _db_notice_said:
        print(legacy_db_notice(DB_CHOICE), file=sys.stderr)
        _db_notice_said = True
    return DB_PATH

# --- orchestrator LLM (OpenAI-compatible endpoint; local Ollama by default) --
# The shipped default is LLM_BACKEND=ollama: every agent node runs on a local
# model through Ollama's OpenAI-compatible endpoint, so a fresh clone answers
# with no account, no key and nothing to pay. LLM_BACKEND=openrouter sends the
# question and the retrieved passages to OpenRouter instead and needs a key.
# The measured numbers in docs/eval-results/ were produced in that hosted
# configuration; a local model is a different system, and every eval report
# names the backend it ran with in its fingerprint.
def _env(name: str, default: str) -> str:
    """An empty or blank variable (a copied .env.example, an unset shell line)
    means the default, never an empty value."""
    value = os.environ.get(name, "")
    return value if value.strip() else default


def _number(name: str, default: str, kind=int):
    """A numeric setting, parsed — refused without its value: a `.env` may
    interpolate anything into it, a key included, and `int()`'s and
    `float()`'s own errors repeat the string they could not read. Every
    later check of a number here names its setting and its bounds and never
    the number: a key may be digits (a PIN) and parse."""
    try:
        return kind(_env(name, default))
    except ValueError:
        what = "a whole number" if kind is int else "a number"
        raise ValueError(f"{name} must be {what}; the value set is not one (not shown)") from None


LLM_BACKEND = _env("LLM_BACKEND", "ollama")   # ollama | openrouter
if LLM_BACKEND not in ("openrouter", "ollama"):
    # A typo ("ollma") must not silently fall back to either backend. Falling
    # back to the hosted one would send the question and passages outside while
    # the user believes the run is local; falling back to the local one would
    # leave a run that was meant to be hosted asking Ollama for a model nobody
    # pulled. The setting is named, not its value: a `.env` may interpolate
    # anything into it, a key included, and an error is printed.
    raise ValueError("LLM_BACKEND must be 'openrouter' or 'ollama'; the value set is neither "
                     "(not shown)")
# qwen2.5:14b (9.0 GB) over qwen2.5:7b (4.7 GB): the local mini-eval in
# docs/eval-results/2026-09-10-local-models.md is where the two were compared,
# and 14b answers a multi-part question whole where 7b answers one half of it.
OLLAMA_LLM_MODEL = _env("OLLAMA_LLM_MODEL", "qwen2.5:14b")
# OPENROUTER_BASE_URL stays the OpenRouter endpoint in both modes: the
# embeddings backend (EMBED_BACKEND=openrouter) uses it independently of where
# the answering model runs. The answering model's endpoint is LLM_BASE_URL.
OPENROUTER_BASE_URL = _env("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1")
if LLM_BACKEND == "ollama":
    # The local mode is configured by the OLLAMA_* variables only (model:
    # OLLAMA_LLM_MODEL, endpoint: OLLAMA_URL). ORCHESTRATOR_MODEL and the
    # OpenRouter prices in a .env copied from the example are OpenRouter
    # settings and are not applied here, so a copied .env cannot route the
    # local mode to the hosted provider.
    ORCHESTRATOR_MODEL = OLLAMA_LLM_MODEL
    LLM_BASE_URL = f"{OLLAMA_URL.rstrip('/')}/v1"
else:
    ORCHESTRATOR_MODEL = _env("ORCHESTRATOR_MODEL", "deepseek/deepseek-v4-flash-0731")
    LLM_BASE_URL = OPENROUTER_BASE_URL
LLM_NEEDS_KEY = LLM_BACKEND != "ollama"
# Thinking on the hosted backend. `off` sends OpenRouter's
# `reasoning: {"enabled": false}`, which turns a hybrid model's thinking off;
# the default hosted model was measured that way, and the same family with its
# thinking on answered about three times slower (2.8x on the core set,
# docs/eval-results/2026-09-19-hosted-default-quality.md). `provider` sends nothing and
# leaves the model's own default. Not applied to the local backend, which has
# its own switch in llm.py. Anything else refuses to start.
LLM_REASONING = _env("LLM_REASONING", "off")
if LLM_REASONING not in ("off", "provider"):
    # Named without its value, like LLM_BACKEND above.
    raise ValueError("LLM_REASONING must be 'off' or 'provider'; the value set is neither "
                     "(not shown)")
# The key is also needed when the embeddings come from OpenRouter, whatever
# runs the answering model; preflight and the UI gate check this one.
OPENROUTER_NEEDS_KEY = LLM_NEEDS_KEY or EMBED_BACKEND == "openrouter"
# Opt-in fallback: a file scanned for OPENROUTER_API_KEY=... ONLY when this
# variable is set — the app must not silently read dotfiles by default.
_env_file = os.environ.get("OPENROUTER_ENV_FILE", "")
OPENROUTER_ENV_FILE = Path(_env_file).expanduser() if _env_file else None

# Hard cap on output tokens per call. Every node returns short JSON or a
# short answer; without a cap the provider pre-authorizes its model maximum
# (65k tokens for the default model), which is an unbounded cost ceiling and
# fails with 402 on a low balance.
MAX_OUTPUT_TOKENS = _number("MAX_OUTPUT_TOKENS", "2048")

# What observe sees of each retrieved passage (ADR-025, superseding ADR-012).
# SEARCH_HIT_CHARS caps each hit of a search step or a coverage probe, however
# many it returned; CHAPTER_HIT_CHARS caps a chapter read (one hit). Which of
# the two a step gets follows its action (`nodes.step_hit_limit`), never its
# hit count. The provenance check compares quotes against the
# same cut, so the cut is applied once, in act, and read from here everywhere
# else.
#
# SEARCH_HIT_CHARS is no longer a knob over a chunk it cannot reach: the
# chunker packs transcript chunks to 2,400 characters
# (`ingest.chunking.TRANSCRIPT_TARGET_CHARS`), so a hit arrives whole and the
# window is the chunk. RAISING this value now buys nothing — there is no chunk
# tail behind it to reveal — and LOWERING it cuts real text out of a chunk the
# retriever ranked whole. Either way the pair is one decision, and the index
# records which chunker built it (`ingest.chunking.CHUNKER_VERSION`).
def _positive_int(name: str, default: str, unit: str = "characters", at_most: int | None = None,
                  why_at_most: str = "") -> int:
    value = _number(name, default)        # a blank line in a copied .env means the default
    if value <= 0:
        raise ValueError(f"{name} must be a positive number of {unit}; the value set is not "
                         f"(not shown)")
    if at_most is not None and value > at_most:
        raise ValueError(f"{name} must be at most {at_most} {unit}{why_at_most}; the value set "
                         f"is larger (not shown)")
    return value


SEARCH_HIT_CHARS = _positive_int("SEARCH_HIT_CHARS", "2500")     # 1,200 until 0.1.0; measured 05.09, see CHANGELOG
CHAPTER_HIT_CHARS = _positive_int("CHAPTER_HIT_CHARS", "12000")
# How much of a chapter a read may CHOOSE its window from, when the request
# says what it is looking for (ADR-025). The chapter is read this far, the
# window is cut around the best lexical match inside it, and what the model
# sees is still CHAPTER_HIT_CHARS — so this is a scan budget, not an
# observation budget: no more text reaches a prompt because of it. 120,000
# characters covers 1,242 of the 1,245 sections of the demo corpus whole
# (median 14,804, the longest 245,244; measured 24.09, after #80 and #82 moved
# the boundaries and Don Quixote's front matter stopped being a section). A
# read that names no query never scans: it takes the head, as it always did.
CHAPTER_SCAN_CHARS = _positive_int("CHAPTER_SCAN_CHARS", "120000")
if CHAPTER_SCAN_CHARS < CHAPTER_HIT_CHARS:
    # A scan narrower than the window is not a window at all: it would cut the
    # chapter before the match could be found in it, and then hand the cut text
    # on as if it had been chosen. Refused with both settings named and
    # neither number (`_number`).
    raise ValueError("CHAPTER_SCAN_CHARS must be at least CHAPTER_HIT_CHARS: a window cannot be "
                     "chosen from less text than it shows; the values set are not (not shown)")

# --- loop budgets -------------------------------------------------------------
# The measured numbers in the README are for the defaults; a change here is a
# different system and shows up in the eval fingerprint.
MAX_STEPS = _positive_int("MAX_STEPS", "4", unit="steps")                 # search / chapter-read steps per question
MAX_EMPTY_STREAK = _positive_int("MAX_EMPTY_STREAK", "2", unit="steps")   # CRAG gate: stop after this many dry steps in a row
# The bound on a model that retrieves passages and never quotes them (#29). A
# step whose every quote the provenance gate refused is still not a dry step —
# the passages were there — but a run of them proves the model cannot copy, not
# that the library has more to give, and each one costs a search plus two model
# calls. After this many in a row such a step counts as dry, so the CRAG gate
# above can end the run instead of spending the whole step budget on it.
MAX_DROPPED_STREAK = _positive_int("MAX_DROPPED_STREAK", "2", unit="steps")
# A list the reader can actually read (hits_log may name more books). At most 5: the clarify
# resolver understands the ordinals 1..5 (first..fifth, перший..п'ятий); a sixth candidate
# could be shown but never chosen by number.
MAX_CLARIFY_CANDIDATES = _positive_int("MAX_CLARIFY_CANDIDATES", "5", unit="books", at_most=5,
                                       why_at_most=" (the clarify reply resolver knows the ordinals 1..5)")

# --- time budgets ---------------------------------------------------------------
# MAX_STEPS is a step budget, not a time budget. One model call is bounded by the
# client: LLM_TIMEOUT_S per attempt (read/write; the connect timeout stays the
# SDK's 5 s), LLM_MAX_RETRIES more attempts on a timeout or a transient provider
# error, plus a backoff between attempts (0.5 s doubling to 8 s, or the server's
# own Retry-After up to 2 min). The SDK's own defaults were 600 s and 2 retries;
# this tightens the per-attempt time and makes the retry count explicit. The
# retries are llm.llm_invoke's loop, not the SDK's, so a call the deadline caps
# is re-bounded before each attempt instead of reusing the first one's number
# (see llm.call_timeout_s). A node that asks for JSON may call twice (one retry
# on malformed JSON), so a step in flight can take about twice one call's bound.
# The question is bounded by QUESTION_DEADLINE_S, checked by the loop before each
# next decision (a step in flight finishes; the answer is then written from what
# was found, with an honest stop reason). 0 = no deadline. Time spent waiting for
# the reader's clarify reply does not count. A local model is slower and may load
# cold, hence the longer per-call timeout in LLM_BACKEND=ollama.
def _non_negative_int(name: str, default: str) -> int:
    value = _number(name, default)        # a blank line in a copied .env means the default
    if value < 0:
        raise ValueError(f"{name} must be 0 or a positive number of seconds; the value set is "
                         f"not (not shown)")
    return value


LLM_TIMEOUT_S = _positive_int("LLM_TIMEOUT_S", "600" if LLM_BACKEND == "ollama" else "120", unit="seconds")
LLM_MAX_RETRIES = _non_negative_int("LLM_MAX_RETRIES", "2")
# Per backend, like LLM_TIMEOUT_S and for the same reason: 300 s is a hosted
# model's whole wall clock for four steps, and a local model that loads cold can
# spend it inside the first one. It used to be one flat 300 s, which no
# recommended path ever ran with — .env.example and scripts/install-mac.sh both
# write 1200 for the local mode, and a value in a copied .env wins over this
# default — so the only configuration that got 300 was the bare clone-and-ask
# path this project advertises as equivalent. A flat 300 also capped the local
# read timeout at what was left of it and never the 600 s LLM_TIMEOUT_S names.
QUESTION_DEADLINE_S = _non_negative_int("QUESTION_DEADLINE_S", "1200" if LLM_BACKEND == "ollama" else "300")

# Prices in USD per 1M tokens for the cost estimate; override when changing the model.
# A local model costs nothing per token, so the default configuration's cost
# lines read $0.0000 — that is the arithmetic, not a rounded-down estimate.
# OLLAMA_PRICE_* exist for people who want to book electricity; the OpenRouter
# prices in a copied .env are not applied to the local mode.
if LLM_BACKEND == "ollama":
    PRICE_IN_PER_MTOK = _number("OLLAMA_PRICE_IN_PER_MTOK", "0", float)
    PRICE_OUT_PER_MTOK = _number("OLLAMA_PRICE_OUT_PER_MTOK", "0", float)
else:
    PRICE_IN_PER_MTOK = _number("PRICE_IN_PER_MTOK", "0.06", float)
    PRICE_OUT_PER_MTOK = _number("PRICE_OUT_PER_MTOK", "0.12", float)

# --- UI language -----------------------------------------------------------
# "ua" is this project's code for Ukrainian (kept distinct from the UK country code).
SUPPORTED_LANGS = ("en", "ua")
DEFAULT_LANG = os.environ.get("ASK_LANG", "en")
if DEFAULT_LANG not in SUPPORTED_LANGS:
    DEFAULT_LANG = "en"
