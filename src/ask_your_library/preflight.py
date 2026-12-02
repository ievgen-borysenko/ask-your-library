"""Environment checks that run BEFORE the first LLM call.

The three typical first-run failures (no API key, no database, embedding
backend down) used to surface as long tracebacks — and only after plan had
already made a billed LLM call. Interfaces call check_environment() first and
show the problems as plain text instead.

Besides fatal problems there are non-fatal notices: the environment works, but
in a degraded shape the user should know about (an index without book cards).
They ride along on the result, which is still the list of problems it always
was, so an interface that only iterates it keeps working unchanged.

Each problem is also recorded by KIND, on `.kinds`. The shipped default answers
on a local model, so the first run of a fresh clone fails in one of two ways
that are not the caller's mistake and are not each other: Ollama is not there
yet, or there is no index yet. A script that wraps the CLI needs to tell them
apart without matching on translated prose, so `exit_code()` turns the kinds
into the distinct status the CLI exits with.
"""
import sys
from pathlib import Path
from typing import NamedTuple

import lancedb
import requests
# Bound here so the except clauses survive a stubbed `requests`. HTTPError is a
# RequestException, so it must be caught first where both are handled.
from requests import HTTPError, RequestException

from .config import (DB_PATH, EMBED_BACKEND, LLM_BACKEND, OLLAMA_EMBED_MODEL, OLLAMA_LLM_MODEL, OLLAMA_URL,
                     OPENROUTER_NEEDS_KEY, ORCHESTRATOR_MODEL, TABLES, confirm_db_path,
                     refuse_index_in_work_tree, tables_for)
from .dataflow import shown_url
from .embeddings import get_embedder, openrouter_api_key
from .hints import command, script
from .home import shown_path
from .i18n import t
from .index_meta import check_index, warn_version_mismatch


# The exit status an interface gives the shell for each class of first-run
# problem. 1 stays what it always was — "the environment is not ready" — so a
# caller that only tests for non-zero is unaffected; the three below are the
# named cases a first run actually hits. 2 is skipped: argparse already exits
# with it on a bad command line, and the two must not be confused. The numbers
# match the ones scripts/install-mac.sh's own verification step uses for the
# same two conditions, so one table covers the installer and the CLI.
EXIT_OK = 0
EXIT_NOT_READY = 1        # something else, including an index/embedder mismatch
EXIT_NO_INDEX = 3         # no database, or one without the transcripts table
EXIT_NO_KEY = 4           # a hosted backend is configured and has no key
EXIT_NO_LOCAL_RUNTIME = 5 # Ollama is unreachable, answers badly, or lacks a model

# Which kinds belong to which code. Ollama comes first: with the default local
# backend nothing else can be attempted until there is a model to answer with,
# and a run with no Ollama usually has no index either — reporting the index
# would send the reader to a 30-minute build they cannot finish anyway.
_LOCAL_RUNTIME_KINDS = frozenset({"no_ollama", "ollama_bad_reply", "no_local_model", "no_embed_model"})
_INDEX_KINDS = frozenset({"no_db", "no_tables"})


class PreflightResult(list):
    """The list of fatal problems (as before), plus `.notices`: non-fatal,
    user-visible degradations, and `.kinds`: the stable identifier of each
    problem, in the order the problems appear. `bool()`, iteration and `== []`
    are unchanged."""

    def __init__(self, problems=(), notices=(), kinds=()):
        super().__init__(problems)
        self.notices: list[str] = list(notices)
        self.kinds: list[str] = list(kinds)


def no_db_problem(db) -> str:
    """The no-index sentence, with the command in this install's form. One
    function, because `scripts/install-mac.sh` rebuilds the same sentence to
    tell an expected missing index from an unexpected problem."""
    return t("pf_no_db", path=shown_path(db), add=command("ayl add"))


def no_tables_problem(db, tables: str) -> str:
    """The missing-tables sentence, the same way (`no_db_problem`)."""
    return t("pf_no_tables", path=shown_path(db), tables=tables, add=command("ayl add"),
             script=script("scripts/ingest_demo_corpus.py --stage ingest"))


def exit_code(result: PreflightResult) -> int:
    """The status an interface exits with for `result`.

    Not a subset test but an order of precedence: a fresh clone typically has
    several problems at once, and the code names the one to fix FIRST. Every
    problem is still printed — the code only says which remedy leads.
    """
    kinds = set(getattr(result, "kinds", ()))
    if not result:
        return EXIT_OK
    if kinds & _LOCAL_RUNTIME_KINDS:
        return EXIT_NO_LOCAL_RUNTIME
    if "no_key" in kinds:
        return EXIT_NO_KEY
    if kinds & _INDEX_KINDS:
        return EXIT_NO_INDEX
    return EXIT_NOT_READY


def _pulled(model: str, names: set[str]) -> bool:
    """`ollama pull qwen3.6` lists the model as `qwen3.6:latest`, so a
    configured name without a tag is satisfied by the `:latest` entry too."""
    return model in names or f"{model}:latest" in names


def check_api_key() -> str | None:
    """The key half of check_environment alone: no database, no embedding
    backend, no network. Returns a human-readable problem, or None when a key
    is available. Interfaces that must refuse *before* a user is in front of
    them (the web chat's startup gate) use this; the full check still runs later."""
    if not OPENROUTER_NEEDS_KEY:
        return None          # local model AND local embeddings: no key by design
    try:
        openrouter_api_key()
    except RuntimeError:
        return t("pf_no_key")
    return None


def pull_models(llm_backend: str | None = None, embed_backend: str | None = None) -> list[str]:
    """The models a configuration needs pulled into Ollama, in the order they
    are wanted: the answering model first, then the embedding one.

    The configured pair by default; `ayl init` passes the pair of the mode it
    is about to write, which this process has not loaded. Naming the configured
    models instead of a hard-coded pair is what keeps the answer true when
    OLLAMA_LLM_MODEL or OLLAMA_EMBED_MODEL is something else — a message that
    says `ollama pull bge-m3` to somebody running nomic-embed-text sends them to
    fetch a model their run will never open."""
    llm = LLM_BACKEND if llm_backend is None else llm_backend
    embed = EMBED_BACKEND if embed_backend is None else embed_backend
    models = []
    if llm == "ollama":
        # ORCHESTRATOR_MODEL is OLLAMA_LLM_MODEL whenever the CONFIGURED backend
        # is local (config); asked about a local mode this process was not
        # configured for, it is the hosted model's name, so the local one is read.
        models.append(ORCHESTRATOR_MODEL if LLM_BACKEND == "ollama" else OLLAMA_LLM_MODEL)
    if embed == "ollama":
        models.append(OLLAMA_EMBED_MODEL)
    return models


def no_ollama_action(platform: str | None = None) -> str:
    """The one line that says what to do about an Ollama that is not running,
    for the platform this runs on: `sys.platform` unless a test names one.

    macOS gets the Ollama app or Homebrew (and, from a clone, the macOS
    installer, which `i18n._setup` adds there alone); everything else gets the
    download page or `ollama serve`. Both end on `ayl init`, in the form this
    install types it, because that is what pulls the models — so the line
    carries no `ollama pull` of its own."""
    platform = sys.platform if platform is None else platform
    return t("pf_no_ollama_mac" if platform == "darwin" else "pf_no_ollama_other")


class OllamaTags(NamedTuple):
    """What `GET /api/tags` said. `kind` is None when Ollama answered with a
    list (then `names` holds what is pulled), `no_ollama` when nothing answered
    and `ollama_bad_reply` when something answered that is not Ollama's list;
    `status` is the HTTP status, for the message, or "?"."""
    kind: str | None
    names: frozenset
    status: object


def ollama_tags(url: str | None = None) -> OllamaTags:
    """The first question the Ollama half asks, on its own: is a server there,
    and what has it pulled. `check_environment` turns the answer into problems;
    `ayl init` asks it before pulling, through this same function, so the two
    cannot classify one reply two ways."""
    url = OLLAMA_URL if url is None else url
    tags = None
    try:
        tags = requests.get(f"{url}/api/tags", timeout=3)
        tags.raise_for_status()
    except HTTPError:
        # A server DID answer, with 4xx/5xx: `ollama serve` is not the remedy
        # (something else may hold that port, or this Ollama is unwell), so
        # this is a bad reply, and the status code is the useful part of it.
        return OllamaTags("ollama_bad_reply", frozenset(), getattr(tags, "status_code", "?"))
    except RequestException:
        # Nothing answered at all: the endpoint is the problem, and installing
        # and starting Ollama is the fix. A reply we cannot read is a different
        # problem and must not be reported as this one.
        return OllamaTags("no_ollama", frozenset(), "?")
    try:
        # Not JSON, no "models" key, or entries that are not objects: something
        # answers on that URL, but it is not Ollama's /api/tags. An empty list
        # is a valid reply — nothing is pulled yet; so is a `null`, which is what
        # Go encodes an empty slice as and what older Ollama builds return. Read
        # in BOTH modes: local embeddings call the same server, so a 200 that is
        # not Ollama would otherwise pass preflight and fail on the first
        # embedding request, deep inside retrieval.
        names = frozenset(m.get("name", "") for m in (tags.json()["models"] or []))
    except (ValueError, TypeError, KeyError, AttributeError):
        return OllamaTags("ollama_bad_reply", frozenset(), getattr(tags, "status_code", "?"))
    return OllamaTags(None, names, getattr(tags, "status_code", "?"))


def check_environment(index_only: bool = False, db_path: Path | None = None,
                      backend: str | None = None) -> PreflightResult:
    """Human-readable problems (empty = good to go), with `.notices` for
    non-fatal degradations and `.kinds` for what each problem was.

    `index_only` leaves out the two halves a command that merely READS the
    index cannot be stopped by: the answering model's key, and the local model
    server. `ayl books` lists the book keys the tables hold — no vector is
    computed, no model is called — so an Ollama that is not running is not that
    command's problem and must not become its exit status. The index half below
    is the same code either way, reporting the same kinds, so "no index" is
    exit 3 here exactly as it is for a question.

    `db_path` and `backend` aim the index half at ANOTHER index than the
    configured one, which is what `--db <dir>` / `--backend <name>` mean to
    every command that takes them: without it `ayl doctor --db ~/other` would
    report the database at LIBRARY_DB_PATH as missing while reading the one it
    was pointed at. They are parameters and not a write to `config`, because a
    process-wide setting changed for one check is a setting changed for
    everything that runs after it. `backend` also selects the table names and
    the embedder the fingerprint is compared against, exactly as it does for an
    ingest.

    The key is still checked when the EMBEDDER is the hosted one, because the
    fingerprint check builds that embedder and cannot without it — the
    EFFECTIVE embedder, the one `backend` names when it is given. Deriving it
    from the configured pair instead demanded a key for an index that needs
    none: a local answering model, OpenRouter embeddings in the `.env` and
    `ayl doctor --backend ollama` over a healthy local index exited 4."""
    problems = []
    notices = []
    kinds = []
    db = DB_PATH if db_path is None else Path(db_path)
    embed_backend = EMBED_BACKEND if backend is None else backend
    tables = TABLES if backend is None else tables_for(backend)
    # The two halves that can need the key, each asked about separately, and the
    # embedding one asked about the backend THIS call is checking.
    # `OPENROUTER_NEEDS_KEY` is the configured pair collapsed into one answer,
    # which cannot be taken apart again once `backend` overrides half of it.
    needs_key = embed_backend == "openrouter" or (not index_only
                                                  and LLM_BACKEND != "ollama")
    checks_local_runtime = not index_only and (embed_backend == "ollama"
                                               or LLM_BACKEND == "ollama")

    def problem(kind: str, message: str) -> None:
        """One problem, recorded twice: the sentence a reader gets, and the
        identifier `exit_code` classifies it by. Appending to one list without
        the other is what would make the exit status disagree with the text, so
        both go through here."""
        problems.append(message)
        kinds.append(kind)

    if needs_key:
        try:
            openrouter_api_key()
        except RuntimeError:
            problem("no_key", t("pf_no_key"))

    if checks_local_runtime:
        reply = ollama_tags()
        if reply.kind == "ollama_bad_reply":
            # Printed as scheme, host and port only (`dataflow.shown_url`).
            problem("ollama_bad_reply", t("pf_ollama_bad_reply", url=shown_url(OLLAMA_URL),
                                          status=reply.status))
        elif reply.kind == "no_ollama":
            # The first-run failure of the shipped default, so the message
            # carries the remedy: the one action for this platform, ending on
            # the `ayl init` that pulls the models.
            problem("no_ollama", t("pf_no_ollama", url=shown_url(OLLAMA_URL),
                                   action=no_ollama_action()))
        else:
            names = reply.names
            if LLM_BACKEND == "ollama" and not _pulled(ORCHESTRATOR_MODEL, names):
                # The local model must be pulled: a missing one fails on the
                # first (planner) call with a 404, after the user typed a question.
                # ORCHESTRATOR_MODEL is OLLAMA_LLM_MODEL in this mode (config), so the
                # model checked here is the model the client will call. Only this
                # half is conditional: with a hosted LLM nothing is pulled locally.
                problem("no_local_model", t("pf_no_local_model", model=ORCHESTRATOR_MODEL))
            if embed_backend == "ollama" and not _pulled(OLLAMA_EMBED_MODEL, names):
                # The same for the embedding model: a reachable Ollama without
                # it passes every other check and then fails on the first
                # search, which is the least legible place to learn about it.
                problem("no_embed_model", t("pf_no_embed_model", model=OLLAMA_EMBED_MODEL))

    # The first real use of the index: where the notice of an index still at
    # the old default is printed (once), and where an index inside a git work
    # tree is refused, naming LIBRARY_DB_PATH and AYL_ALLOW_WORK_TREE (ADR-032)
    # — the configured one whatever clause chose it, and one a command was
    # pointed at with --db alike. A problem here, not a traceback: `ayl ask`,
    # `doctor` and `books` READ the index, and are refused by the same rule.
    try:
        if db_path is None:
            confirm_db_path()
        else:
            refuse_index_in_work_tree(db)
    except RuntimeError as error:
        problem("index_in_checkout", str(error))
        return PreflightResult(problems, notices, kinds)
    if not db.exists():
        problem("no_db", no_db_problem(db))
    else:
        # Full text is the corpus the agent cannot work without; book cards are
        # optional, because `ayl-add` builds an index without them (they need an
        # LLM per book). library.search skips a corpus whose table is absent.
        required = {tables["transcripts"]}
        try:
            present = set(lancedb.connect(db).table_names())
        except Exception:
            present = set()
        missing = required - present
        if missing:
            problem("no_tables", no_tables_problem(db, ", ".join(sorted(missing))))
        else:
            # Degraded, not broken: search runs over full text alone. Said here
            # because library.has_table only logs it, which in the web UI is a
            # server log the person asking the question never sees.
            if not index_only and tables["cards"] not in present:
                notices.append(t("pf_no_cards", table=tables["cards"]))
            try:
                emb = get_embedder(embed_backend)
                connection = lancedb.connect(db)
                for name in sorted(set(tables.values()) & present):
                    mismatch = check_index(connection, name, emb.model, emb.dims)
                    if mismatch:
                        problem("index_mismatch", t("pf_index_mismatch", detail=mismatch))
                    # Degraded, not broken, and for that reason a NOTICE and not
                    # a problem: a table built by another chunker answers, from
                    # the chunks it has. Said to the reader and not only to the
                    # log, because the remedy is a rebuild they have to decide
                    # to spend half an hour on — and because the write path will
                    # refuse the next `ayl-add` over this index, and being told
                    # then, mid-ingest, is being told too late.
                    stale = warn_version_mismatch(connection, name)
                    if stale:
                        notices.append(t("pf_version_mismatch", detail=stale))
            except Exception as error:  # a key error for openrouter etc. is reported above
                if not problems:
                    problem("index_mismatch",
                            t("pf_index_mismatch", detail=f"{type(error).__name__}: {error}"))

    return PreflightResult(problems, notices, kinds)
