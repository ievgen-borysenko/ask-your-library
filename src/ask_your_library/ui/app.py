"""Ask Your Library — web chat (Chainlit) over the same core as cli.py.

  uv run --extra ui ayl ui            # the way in: launcher.py prepares the app root
  uv run --extra ui chainlit run src/ask_your_library/ui/app.py -w --host 127.0.0.1

Login: env CHAINLIT_USERNAME / CHAINLIT_PASSWORD (defaults admin / change-me;
override them for anything beyond local use).

First screen: four starters built from the index that is loaded
(@cl.set_starters, starter_questions). It is Chainlit's welcome screen, drawn
only while the thread holds no message, so nothing is sent into an empty chat
except what a broken environment has to say. chainlit.md is NOT on that screen —
Chainlit 2.12 puts it behind the header's "Readme" button — so the four starter
labels are the whole of what a first-time reader gets without clicking.

Language switch: chat profile at the top of the chat (English / Ukrainian).
Language is a property of the conversation, not the process: picking a profile
starts a new chat, and resumed threads keep the language they were created
with. set_lang() writes to a ContextVar (ask_your_library.i18n) that
cl.make_async copies into the worker thread, so concurrent tabs in different
languages don't clobber each other. ASK_LANG remains the process default and
the fallback when a thread's profile can't be determined.

Requires the same as the CLI: an answering model and an embedding backend, both
a local Ollama by default, and an index: the reader's own ($AYL_HOME/index,
filled by `ayl add`), or another LanceDB named by LIBRARY_DB_PATH, the demo
library `ayl init --demo` builds ($AYL_HOME/demo/index) among them. OPENROUTER_API_KEY is needed
only when the answering model or the embeddings are moved to OpenRouter, so with
the shipped default the key gate below never fires. When a key IS needed it is
checked at startup (before anyone can log in); the rest is checked per session,
because a login page for a server that cannot answer anything is worse than a
refusal in the terminal.
"""
import asyncio
import functools
import hmac
import html
import json
import logging
import os
import sys
import re
import secrets
import contextlib
import sqlite3
import stat
from pathlib import Path

import chainlit as cl
import chainlit.auth.cookie as chainlit_cookie
from chainlit.data.utils import queue_until_user_message
from chainlit.data.sql_alchemy import SQLAlchemyDataLayer
from chainlit.server import app as chainlit_app
from sqlalchemy import URL
from starlette.middleware.trustedhost import TrustedHostMiddleware

from ask_your_library.fake_backend import install_fake_backend

# The scripted-backend seam (fake_backend.py): a no-op unless BOTH
# AYL_UI_FAKE_BACKEND (a script path) and AYL_UI_FAKE_BACKEND_CONFIRM are set,
# which is how tests/ui/test_ui_smoke.py starts a server with no model, no key
# and no index. It runs HERE, before the imports below, because what it
# replaces is what they bind: the model client, the library readers and the
# preflight. Unset — every production start — it returns before touching
# anything, and the module below is the module that always ran.
install_fake_backend()

from ask_your_library import nodes                                  # noqa: E402
from ask_your_library.chat_db import check_and_record                # noqa: E402
from ask_your_library.graph import build_graph                      # noqa: E402
from ask_your_library.i18n import (LANG, get_lang, set_lang, source_word,  # noqa: E402
                                   status_word, t)
from ask_your_library.preflight import check_api_key, check_environment  # noqa: E402
from ask_your_library.bookkey import split_read_query, unescape_marker  # noqa: E402
from ask_your_library.ui import launcher                           # noqa: E402
from ask_your_library.provenance import match_span                  # noqa: E402
from ask_your_library.runner import failed_result, history_entry, run_question  # noqa: E402
from ask_your_library.sanitize import LINE_BREAK_RE                 # noqa: E402

# A single-user local app never needs the login cookie on a cross-site request;
# strict keeps it off one, and Chainlit's own default is lax. CHAINLIT_COOKIE_SAMESITE
# cannot deliver that here: chainlit.auth.cookie reads it once, at ITS import
# time, and under `chainlit run app.py` that has already happened before this
# file is loaded at all — the console script imports chainlit.cli, which reaches
# chainlit.auth.cookie through ensure_jwt_secret, and calls load_module(app.py)
# afterwards. A .env entry is later still (config.load_dotenv runs on the import
# above). So the two module globals are set directly; they are read at request
# time, where the cookie is written, not captured at import.
# secure stays False, which is what Chainlit computes for strict: a Secure cookie
# is dropped by the browser over plain http, i.e. over the loopback the UI serves.
# These are private names, pinned to Chainlit 2.12.0 — hence the check, and
# test_the_login_cookie_is_really_strict_under_chainlit_run.
if not all(hasattr(chainlit_cookie, name)
           for name in ("_cookie_samesite", "_cookie_secure")):
    raise SystemExit("chainlit.auth.cookie no longer has _cookie_samesite/_cookie_secure: the "
                     "login cookie policy is not being applied, check the Chainlit version")
chainlit_cookie._cookie_samesite = "strict"
chainlit_cookie._cookie_secure = False

PROFILE_EN = "English"
PROFILE_UA = "Українська"

# A page in the reader's browser can send requests to a loopback server; it
# cannot choose the Host header, and a name it controls that resolves to
# 127.0.0.1 (DNS rebinding) arrives here as that name. Refusing every Host but
# the two loopback ones costs nothing locally and closes the browser-side route
# to /login and the thread endpoints. It is the Host check, not allow_origins:
# CORS governs what a page may READ cross-origin, and a login POST does not
# need to be read to have happened.
#
# The address this server was actually bound to is the third, when it is one a
# browser can be pointed at. `chainlit run --host X` exports X as CHAINLIT_HOST
# before it loads this module, so the name here is the name uvicorn is
# listening on and `ayl ui` has already refused anything that is not an
# address or a DNS name (launcher.checked_host, which is applied again below
# because this module can be started by hand). Without it `ayl ui --host
# books.local` bound the interface the reader asked for and then answered 400
# to every browser that used that name — the CLI's own help says a non-loopback
# host serves the chat to the network, and it did not.
#
# A wildcard bind is not a name: `0.0.0.0` names no host a browser sends, so it
# adds nothing here and the loopback pair stands. Serving a LAN under a name
# means passing that name.
def _bound_host() -> list[str]:
    """`CHAINLIT_HOST` as a one-item list, when it is a host a browser can send
    and not already in the pair above; `[]` otherwise."""
    name = os.environ.get("CHAINLIT_HOST", "").strip()
    if name in launcher.WILDCARD_HOSTS or name in ("localhost", "127.0.0.1"):
        return []
    return [launcher.checked_host(name)]


ALLOWED_HOSTS = ["localhost", "127.0.0.1"] + _bound_host()

# Absolute, and decided by the launcher for a server it starts (`scratch_dir`):
# a relative default put the retrieved passages of the first answered question
# in a `.scratch/` beside whatever directory the command was typed in.
SCRATCH_DIR = launcher.scratch_dir()
# AYL_CHAINLIT_DIR exists so tests can import this module without touching the
# reader's own chat history (the import creates the chat db and the auth secret
# there). Unset, the default is `$AYL_HOME/ui/.chainlit/`, beside the config
# the launcher writes (ADR-026) — never the working directory: `<cwd>/.chainlit`
# is a directory anyone can create first, an `auth-secret` planted in
# /tmp/.chainlit would be read below as THE signing key of every login token
# this server issues, and the chat database would be a file someone else owns.
# A checkout whose web chat wrote `.chainlit/chat.db` before the move keeps
# reading it there, with one line at the start, until the sunset.
#
# The rule itself lives in `launcher.chainlit_dir`, which `ingest/backup.py`
# reads as well: `ayl backup` copies the file named here and `ayl restore`
# writes it, and two spellings of one rule disagreed the moment one of them
# learnt to expand a `~`.
CHAINLIT_DIR = launcher.chainlit_dir()
if not os.environ.get("AYL_CHAINLIT_DIR") and launcher.legacy_chat_db() is not None:
    print(launcher.legacy_chat_db_notice(launcher.legacy_chat_db()), file=sys.stderr)
CHAT_DB_PATH = CHAINLIT_DIR / "chat.db"


def _clarify_timeout_seconds() -> int:
    """How long the ask-back waits for the reader before the agent goes on
    without an answer. Five minutes for a person reading a numbered list;
    AYL_CLARIFY_TIMEOUT_S shortens it for a test that has to SEE the timeout
    (tests/ui/test_ui_smoke.py leaves a clarify unanswered on purpose). A
    nonsense value is refused rather than rounded to a default: a server whose
    clarify silently expires after 0 s would look like a model that never asks.

    Accepted: ASCII decimal digits only, with surrounding whitespace ignored (a
    `.env` line keeps its trailing spaces) and blank meaning unset, as blank
    does for every other knob here. Everything `int()` would also take is
    refused — `1_0` is ten to Python and a typo to a reader, `+5` and `-1` are
    neither what anyone meant nor worth guessing at — and `str.isdigit()` is not
    the test for that either: it is true of `²`, which `int()` then rejects."""
    raw = os.environ.get("AYL_CLARIFY_TIMEOUT_S", "").strip()
    if not raw:
        return 300
    if not re.fullmatch(r"[0-9]+", raw) or int(raw) <= 0:
        raise SystemExit("AYL_CLARIFY_TIMEOUT_S must be digits only, a number of seconds above 0")
    return int(raw)


CLARIFY_TIMEOUT_SECONDS = _clarify_timeout_seconds()

GREEN = "#16a34a"
YELLOW = "#ca8a04"
# The metrics footer carries the cost, the seconds and the real stop reason at
# 0.85em. #6b7280 on the dark ground is about 3.4:1 and fails WCAG AA; this is
# about 6.6:1 and keeps the same visual rank (design critique 16.09 §1.7).
GRAY = "#9ca3af"

log = logging.getLogger("ask_your_library.ui")

# Registered on Chainlit's own Starlette app, at import time: the middleware
# stack is built when the server starts, and adding one afterwards is too late.
# The guard is for a second import of this module in one process (the tests do
# that): chainlit.server keeps the app, so the middleware must not stack up.
if not any(m.cls is TrustedHostMiddleware for m in chainlit_app.user_middleware):
    chainlit_app.add_middleware(TrustedHostMiddleware, allowed_hosts=ALLOWED_HOSTS)

# Before anything is written into it: AYL_CHAINLIT_DIR, and the app root
# launcher.py prepares, usually point somewhere that does not exist yet.
CHAINLIT_DIR.mkdir(parents=True, exist_ok=True)

# Login tokens need a stable secret, or every server restart logs everyone
# out. Generated once and persisted to a file (gitignored).
_secret_file = CHAINLIT_DIR / "auth-secret"
if not os.environ.get("CHAINLIT_AUTH_SECRET"):   # unset OR empty (a copied .env.example)
    if not _secret_file.exists():
        # 0600 from the first byte: no world-readable window before a chmod
        _fd = os.open(_secret_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, stat.S_IRUSR | stat.S_IWUSR)
        with os.fdopen(_fd, "w") as _f:
            _f.write(secrets.token_hex(32))
    _secret_file.chmod(stat.S_IRUSR | stat.S_IWUSR)  # the secret signs login tokens
    os.environ["CHAINLIT_AUTH_SECRET"] = _secret_file.read_text().strip()

# Refuse to serve with the placeholder password: a "local" demo has a habit of
# ending up port-forwarded. AYL_ALLOW_DEFAULT_LOGIN=1 acknowledges the risk.
_password = os.environ.get("CHAINLIT_PASSWORD", "change-me")
if not _password.strip():
    # An empty value would make compare_digest(b"", b"") succeed for anyone.
    raise SystemExit("CHAINLIT_PASSWORD is empty: set a real password (or unset it and export "
                     "AYL_ALLOW_DEFAULT_LOGIN=1 for the demo login)")
if (_password == "change-me"
        and os.environ.get("AYL_ALLOW_DEFAULT_LOGIN") != "1"):
    raise SystemExit(
        "Refusing to start with the default password: set CHAINLIT_PASSWORD "
        "(and CHAINLIT_USERNAME), or export AYL_ALLOW_DEFAULT_LOGIN=1 for a "
        "throwaway local demo.")

# A missing key is otherwise only discovered by on_chat_start, i.e. after
# someone has logged in — the operator starting the server sees nothing wrong.
# Chainlit's login page cannot carry custom text, so the refusal happens here,
# at startup, next to the password guard. Only the key is checked: the index and
# the embedding backend can legitimately come up later, and this must not touch
# them. AYL_ALLOW_START_WITHOUT_KEY=1 is for importing app.py as a module
# (tests, the injection canary's UI stage), not for serving.
#
# check_api_key() returns None whenever no key is needed, which the shipped
# default (a local answering model and local embeddings) is: this gate is
# reached only by a configuration that moved one of the two to OpenRouter.
if os.environ.get("AYL_ALLOW_START_WITHOUT_KEY") != "1":
    _key_problem = check_api_key()
    if _key_problem:
        raise SystemExit(
            "Refusing to start without an OpenRouter key: this configuration sends the "
            "answering model or the embeddings there. Export OPENROUTER_API_KEY (or put "
            "it in .env, or point OPENROUTER_ENV_FILE at a file containing it), or drop "
            "back to the default local configuration, which needs no key: LLM_BACKEND="
            "ollama with EMBED_BACKEND=ollama. Export AYL_ALLOW_START_WITHOUT_KEY=1 to "
            "start anyway.")

# Compiled once per process: run_question gives every question its own
# thread_id, so one compiled graph is safe to share across sessions.
GRAPH = build_graph()


# --- persistence ---
# Schema from Chainlit's SQLAlchemy data layer docs, with UUID/JSONB
# simplified to TEXT for SQLite. Created once at startup.
CHAT_DB_SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    "id" TEXT PRIMARY KEY,
    "identifier" TEXT NOT NULL UNIQUE,
    "metadata" TEXT NOT NULL,
    "createdAt" TEXT
);
CREATE TABLE IF NOT EXISTS threads (
    "id" TEXT PRIMARY KEY,
    "createdAt" TEXT,
    "name" TEXT,
    "userId" TEXT,
    "userIdentifier" TEXT,
    "tags" TEXT,
    "metadata" TEXT,
    FOREIGN KEY ("userId") REFERENCES users("id") ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS steps (
    "id" TEXT PRIMARY KEY,
    "name" TEXT NOT NULL,
    "type" TEXT NOT NULL,
    "threadId" TEXT NOT NULL,
    "parentId" TEXT,
    "streaming" BOOLEAN NOT NULL,
    "waitForAnswer" BOOLEAN,
    "isError" BOOLEAN,
    "metadata" TEXT,
    "tags" TEXT,
    "input" TEXT,
    "output" TEXT,
    "createdAt" TEXT,
    "command" TEXT,
    "start" TEXT,
    "end" TEXT,
    "generation" TEXT,
    "showInput" TEXT,
    "language" TEXT,
    "indent" INT,
    "defaultOpen" BOOLEAN,
    "autoCollapse" BOOLEAN,
    FOREIGN KEY ("threadId") REFERENCES threads("id") ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS elements (
    "id" TEXT PRIMARY KEY,
    "threadId" TEXT,
    "type" TEXT,
    "url" TEXT,
    "chainlitKey" TEXT,
    "name" TEXT NOT NULL,
    "display" TEXT,
    "objectKey" TEXT,
    "size" TEXT,
    "page" INT,
    "language" TEXT,
    "forId" TEXT,
    "mime" TEXT,
    "props" TEXT,
    FOREIGN KEY ("threadId") REFERENCES threads("id") ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS feedbacks (
    "id" TEXT PRIMARY KEY,
    "forId" TEXT NOT NULL,
    "threadId" TEXT NOT NULL,
    "value" INT NOT NULL,
    "comment" TEXT,
    FOREIGN KEY ("threadId") REFERENCES threads("id") ON DELETE CASCADE
);
"""


def own_read_write_only(path: Path) -> None:
    """0600 for `path` and its SQLite siblings (-wal, -shm, -journal).

    The chat db holds every question, answer and passage of every session, but
    SQLite creates it with the process umask (0644 on a default account) while
    the auth secret next to it is 0600. The mode is set after the schema is
    written, and again on every start, so a db from an older version is
    narrowed too — and once more in on_chat_start, because the siblings only
    appear when the data layer opens the db, i.e. after the startup pass."""
    for candidate in (path, *sorted(path.parent.glob(f"{path.name}-*"))):
        if candidate.is_file():
            candidate.chmod(stat.S_IRUSR | stat.S_IWUSR)


with contextlib.closing(sqlite3.connect(CHAT_DB_PATH)) as _connection:
    # `closing`: a `with` on a sqlite3 connection commits but does not close it
    with _connection:
        _connection.executescript(CHAT_DB_SCHEMA)
    # `CREATE TABLE IF NOT EXISTS` does nothing to a table that already exists,
    # so a chat db written by an older release keeps its old columns and fails
    # on the first insert naming a new one — in the middle of a question, as an
    # SQLite error in a log. Checked here instead, against the columns THIS
    # schema declares, and warned about rather than refused: the remedy throws
    # away the reader's history and has to be their decision (#27).
    # Check first, then stamp, and stamp only when there was nothing to report:
    # marking a database that is missing columns as current would make the
    # stamp a claim about a shape the file does not have, and a version is
    # never lowered, so an older release cannot restamp what a newer one wrote.
    # The order lives in `chat_db.check_and_record`, not here.
    with _connection:
        for _problem in check_and_record(_connection, CHAT_DB_SCHEMA, str(CHAT_DB_PATH)):
            log.warning("%s", _problem)
own_read_write_only(CHAT_DB_PATH)


class ChatDataLayer(SQLAlchemyDataLayer):
    """Chainlit's data layer with its saves in a queue.

    Chainlit starts every save as a task of its own and waits for none of them,
    and the stock layer gives each statement its own connection. SQLite has one
    write lock and no queue for it, so a save could time out and be dropped with
    a warning, a step's empty "created" write could land after its finished one,
    and a reload or a stop could overtake saves still waiting.

    asyncio.Lock serves its waiters in arrival order, and that is the queue.
    Always taken in the order steps, threads, statement: `create_step` calls
    `update_thread`, and both run statements. They order one process only; a
    second server on the same file still meets SQLite's own lock."""

    # The undecorated methods: the decorator below has already done its work by
    # the time they run. Looked up here so that a Chainlit without them fails at
    # startup, not inside a task whose error nobody reads.
    _create_step = SQLAlchemyDataLayer.create_step.__wrapped__
    _delete_step = SQLAlchemyDataLayer.delete_step.__wrapped__

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._steps = asyncio.Lock()
        self._threads = asyncio.Lock()
        self._statement = asyncio.Lock()

    async def execute_sql(self, query, parameters):
        async with self._statement:
            return await super().execute_sql(query, parameters)

    @queue_until_user_message()
    async def create_step(self, step_dict):     # update_step ends here too
        async with self._steps:
            await self._create_step(step_dict)

    @queue_until_user_message()
    async def delete_step(self, step_id):
        async with self._steps:
            await self._delete_step(step_id)

    async def update_thread(self, *args, **kwargs):
        async with self._threads:
            await super().update_thread(*args, **kwargs)

    async def get_thread(self, thread_id):
        async with self._steps, self._threads:
            return await super().get_thread(thread_id)

    async def delete_thread(self, thread_id):   # a save landing later would bring it back
        async with self._steps:
            await super().delete_thread(thread_id)

    async def close(self):
        await asyncio.sleep(0)                  # saves created just now reach the queue
        async with self._steps, self._threads:  # Chainlit exits the process after this
            await super().close()


@cl.data_layer
def data_layer():
    # A URL object, not an f-string: SQLAlchemy 2.1 percent-decodes the database
    # part of a URL it parses, so a chat dir with `%XX` in its name (`100%25`)
    # would open a database at the DECODED path, next to the one the schema was
    # just written into — and the layer swallows SQL errors, so the history
    # would silently not be saved (a `?` in the name cut the path short on any
    # version). `URL.create` takes the path as it is, and the layer hands the
    # object to `create_async_engine` unchanged.
    return ChatDataLayer(conninfo=URL.create("sqlite+aiosqlite", database=str(CHAT_DB_PATH)))


@cl.password_auth_callback
def password_auth(username: str, password: str):
    """Login exists only because Chainlit hides the thread sidebar without
    an auth callback; there are no real user accounts."""
    expected_username = os.environ.get("CHAINLIT_USERNAME", "admin")
    expected_password = os.environ.get("CHAINLIT_PASSWORD", "change-me")
    # compare_digest on both fields: no timing side channel on the username either
    user_ok = hmac.compare_digest(username.encode(), expected_username.encode())
    pass_ok = hmac.compare_digest(password.encode(), expected_password.encode())
    if user_ok and pass_ok:
        return cl.User(identifier=username)
    return None


# --- agent steps ---
MARKDOWN_IMAGE_RE = re.compile(r"!\[[^\]]*\]\([^)]*\)")


def neutralize_markdown(text: str) -> str:
    """Model- and corpus-derived text is rendered as Markdown by Chainlit even
    after html.escape; an image would make the browser fetch a third-party URL
    on render (a zero-click exfiltration channel). Inline images are replaced;
    every other image construct (reference style, nested or escaped alt text)
    is demoted to a plain link by dropping the "!", so nothing renders as an
    image and links still need a click."""
    text = MARKDOWN_IMAGE_RE.sub("[image removed]", text)
    return text.replace("![", "[")


async def show_step(step_name: str, step_output: str, default_open: bool = False) -> None:
    """One agent step in the thread.

    The name is the whole label the reader sees: Chainlit prints
    `chat.messages.status.used` in front of it, and this project's en-US.json
    sets that to nothing, so "Used act #1" — a framework log line — reads
    "searched the library #1" instead (design critique 16.09 §1.6). The names
    come from i18n, like every other word the interface speaks.

    `default_open` is for the two steps that are the reader's own question, not
    the machinery: what the agent decided to look for, and why it stopped.

    Step text mixes our labels with corpus/model-derived strings (book titles,
    queries); with unsafe_allow_html enabled for our own badges, everything
    third-party must be neutralized. A step is plain markdown, so safe_markdown,
    not safe_html: its line breaks are the list it prints."""
    async with cl.Step(name=step_name, type="tool", default_open=default_open) as step:
        step.output = safe_markdown(step_output)


def verification_badge(update: dict) -> str:
    """Quote-provenance badge. The numbers come from update["provenance"];
    the verification text is only a fallback headline and tooltip when
    numbers are absent."""
    verification = update.get("verification", "")
    numbers = update.get("provenance") or {}
    # The verification text is built around the quotes that failed, i.e. around
    # corpus text. Escaping alone is not enough here: a blank line in it ends
    # the message's HTML block, and what follows is rendered as chat markdown:
    # an image reference there is fetched with no click. Images are neutralized
    # and every line break becomes a space — every form of one, because
    # CommonMark ends a block on a bare CR and on U+2028/U+0085 too, not only on
    # LF. A <br> inside a title attribute would be shown literally.
    tooltip = LINE_BREAK_RE.sub(" ", neutralize_markdown(html.escape(verification, quote=True)))
    title = t("ui_badge_title")
    # The headline counts quotes traced to the BOOK's own text and nothing else:
    # a quote whose only match is a book card is verbatim in a model's summary,
    # not in the book, and is reported under the count, never inside it
    # (provenance.validate). The fallback keeps a record written before 16.09 —
    # and any interface reading one — meaning what it meant then.
    card_only = numbers.get("card_only", 0)
    book_checked = numbers.get("checked_book_text", numbers.get("checked", 0))
    card_note = t("ui_badge_cards", n=card_only) if card_only else ""

    if numbers.get("catalog"):
        # The catalogue path (ADR-016): a list computed by code from the index
        # tables, nothing to trace; the badge says what it is instead of "0/0".
        listing = numbers["catalog"]
        color = GREEN
        title = t("ui_badge_catalog_title")
        headline = t("ui_badge_catalog", n=listing["count"], total=listing["total"])
        details = ""
    elif not numbers:
        # Event without numbers (shouldn't happen with the current runner):
        # neutral badge, no locale-bound text sniffing.
        color = GRAY
        headline = safe_html(verification)
        details = ""
    elif numbers.get("checked", 0) == 0:
        # no evidence: the answer is itself an honest refusal, nothing to verify
        color = GRAY
        headline = safe_html(verification)
        details = ""
    elif book_checked == 0:
        # Every quote matched a book card and nothing else. A card is a
        # model-written summary, so there is no quote from a book here at all —
        # amber, and it says which, rather than a green "0/0 traced".
        color = YELLOW
        headline = t("ui_badge_cards_only", n=card_only)
        card_note = ""          # the headline already IS the card sentence
        details = ""
    elif numbers.get("broken", 0) == 0 and numbers.get("unattributed", 0) == 0:
        color = GREEN
        headline = t("ui_badge_ok", ok=numbers["confirmed"], all=book_checked)
        details = ""
    elif numbers.get("broken", 0) == 0:
        # Text found, book not: honest amber, not green.
        color = YELLOW
        headline = t("ui_badge_unattributed", ok=numbers["confirmed"], all=book_checked,
                     n=numbers["unattributed"])
        details = ""
    else:
        color = YELLOW
        headline = t("ui_badge_warn", broken=numbers["broken"], all=book_checked)
        items_html = ""
        for item in numbers.get("broken_items", []):
            quote_preview = item.get("quote", "")[:160]
            items_html += (f"<li>{safe_html(item.get('book', '?'))} — "
                           f"{safe_html(item.get('section', '?'))}: "
                           f"\"{safe_html(quote_preview)}\"</li>")
        details = (f"<details><summary>{t('ui_badge_which')}</summary>"
                   f"<ul>{items_html}</ul></details>")

    unused = numbers.get("unused", 0)
    unused_note = t("ui_badge_unused", n=unused) if unused else ""
    # What the observe gate refused to let into the answer (#29). Its own line
    # rather than a parenthesis: it is not a qualifier on the count above, it is
    # a fact about quotes that are not in the count at all — and on a run where
    # everything was dropped there is no count above to qualify. Absent when
    # nothing was dropped, and absent from a record written before the gate.
    dropped = numbers.get("dropped_unverified", 0)
    dropped_note = t("ui_badge_dropped", n=dropped) if dropped else ""

    return (f'<div title="{tooltip}" style="border-left: 4px solid {color}; '
            f'background: {color}1a; padding: 8px 12px; border-radius: 4px;">'
            f'<b>{title}</b><br>{headline}{card_note}{unused_note}{dropped_note}{details}</div>')


class RunView:
    """What one question's rendering needs to remember across events: the
    passages of the run by hit_id (from the act events), so the evidence list
    after the badge can open each quote on the text it was checked against.
    One per question; render_event gets it through functools.partial."""

    def __init__(self):
        self.passages: dict[str, str] = {}


def safe_markdown(text: str) -> str:
    """Corpus- or model-derived text in a message we send as plain Markdown (the
    answer, the steps, the clarify question, the preflight and error lines):
    escaped and image-free, line breaks left as they are, so a "- item" list
    still renders as a list. For text going INSIDE one of our own HTML blocks
    use safe_html, which turns those breaks into <br>."""
    return neutralize_markdown(html.escape(text, quote=False))


def safe_html(text: str) -> str:
    """Corpus- or model-derived text inside our HTML: escaped, image-free, and
    without line breaks. The whole message is ONE CommonMark HTML block, and a
    blank line ends such a block: a card passage with paragraphs would spill
    out of its <details> and render as chat markdown. <br> keeps the layout.
    Every form of line break, not only LF: CommonMark ends a block on a bare CR
    and on U+2028/U+0085 as well (LINE_BREAK_RE, shared with data_block)."""
    return LINE_BREAK_RE.sub("<br>", safe_markdown(text))


def verdict_word(status: str) -> str:
    """The word the passage summary counts with.

    Three of the four are the reader's own verdict word, the same one the
    per-quote line uses. `card_only` gets a different one: its verdict sentence
    ("from a book card, not a quote from the book") is a judgement on ONE quote
    and reads as nonsense with a number after it, so the summary says what the
    count is a count of instead."""
    return t("ui_verdict_card_only") if status == "card_only" else status_word(status)


def marked_passage(passage: str, items: list[dict]) -> str:
    """The passage as HTML for our own block, with every quote that really is
    inside it wrapped in <mark>.

    The quote was printed above the passage and the reader was left to find it,
    so the proof was on screen and unproven to the eye (design critique 16.09
    §1.3). `provenance.match_span` says where each one sits, over the same
    normalization `validate` used, so nothing is marked that validate would not
    have confirmed against this passage.

    ESCAPING. The passage is cut into slices and every slice goes through
    safe_html, exactly as the whole of it used to: escaped, image-free, line
    breaks as <br>. A slice boundary can only fall at whitespace (match_span
    returns whole non-space chunks), so "![" — the construct neutralize_markdown
    demotes — is never split across two slices and cannot survive the cut. A
    markdown image whose alt text contains a space could have its full inline
    form split, and then the "!" of that half is still dropped: it renders as a
    link, never as a fetch. The <mark> tags are ours and are the only markup
    added; an inline style carries the highlight because the corpus text around
    it is styled the same way."""
    spans: list[tuple[int, int]] = []
    for item in items:
        span = match_span(passage, item.get("quote", ""))
        # Two quotes of one passage can overlap (one is inside the other, or
        # they share a sentence); the first one wins, and nothing is nested.
        if span and not any(start < span[1] and span[0] < end for start, end in spans):
            spans.append(span)
    rendered, cursor = [], 0
    for start, end in sorted(spans):
        rendered.append(safe_html(passage[cursor:start]))
        rendered.append(f'<mark style="background: #fde68a; color: #000;">'
                        f'{safe_html(passage[start:end])}</mark>')
        cursor = end
    rendered.append(safe_html(passage[cursor:]))
    return "".join(rendered)


def evidence_passages(items: list[dict], passages: dict[str, str]) -> str:
    """One <details> per PASSAGE (hit id), in evidence order: book, section, hit
    id, WHAT KIND OF SOURCE this passage is, and the verdict count in the
    summary; inside, every quote checked against that passage with its verdict,
    then the passage as observe saw it. Several items often share one hit, so
    the passage is rendered once, not per item.

    The source kind is not decoration: "book text" and "book card (a
    model-written summary)" are different claims about where a sentence came
    from, and a reader opening a bulleted distillate had no way to tell which
    they were reading (design critique 16.09 §1.1). It comes from the provenance
    record's `source_kind`, which is the corpus of the hit the quote is pinned
    to; an item from a record written before that field existed shows none."""
    by_hit: dict[str, list[dict]] = {}
    for item in items:
        by_hit.setdefault(item.get("hit_id", ""), []).append(item)
    blocks = []
    for hit_id, group in by_hit.items():
        first = group[0]
        passage = passages.get(hit_id)
        # A div, not a pre: Chainlit renders a <pre> with its code-snippet
        # component ("Raw code" plus a copy button) and the text inside it is
        # dropped, so the passage the badge points at was invisible in the
        # browser. The style keeps the monospaced, wrapped look a pre gave it;
        # safe_html already turns the line breaks into <br>.
        body = (f'<div style="white-space: pre-wrap; font-family: monospace; '
                f'font-size: 0.85em;">{marked_passage(passage, group)}</div>'
                if passage is not None else f"<i>{t('ui_passage_missing')}</i>")
        # All FOUR verdicts, in the order validate partitions them. Leaving
        # card_only out left a card-only passage with an empty count and a
        # dangling separator, and a mixed passage silently short of its card
        # item — the summary would say "confirmed 1" over a passage holding two
        # quotes, which is the exact arithmetic this change exists to stop.
        verdicts = " · ".join(f"{safe_html(verdict_word(s))} {sum(1 for i in group if i.get('status') == s)}"
                              for s in ("confirmed", "unattributed", "card_only", "broken")
                              if any(i.get("status") == s for i in group))
        quotes = "".join(f"<li><b>{safe_html(status_word(i.get('status', '')))}</b>: "
                         f"<q>{safe_html(i.get('quote', ''))}</q></li>" for i in group)
        kind = source_word(first.get("source_kind", ""))
        blocks.append(
            f"<details><summary>{safe_html(first.get('book', '?'))} — {safe_html(first.get('section', '?'))} · "
            f"<code>{safe_html(hit_id)}</code> · {kind + ' · ' if kind else ''}{verdicts}</summary>"
            f"<ul>{quotes}</ul>{body}</details>")
    return (f'<div style="font-size: 0.9em;"><b>{t("ui_evidence_title", n=len(items), p=len(by_hit))}</b>'
            f'{"".join(blocks)}</div>')


async def show_metrics(metrics: dict) -> None:
    # Session cost is accumulated here because the metrics event only ever
    # describes one question (see runner.run_question). A partial event (the
    # run paused at a clarify) is shown, not added: the final event covers it.
    partial = bool(metrics.get("partial"))
    session_cost = (cl.user_session.get("session_cost") or 0.0) + (0.0 if partial else metrics.get("cost_usd", 0.0))
    if not partial:
        cl.user_session.set("session_cost", session_cost)

    if partial:
        summary = t("ui_m_partial", model=metrics.get("model", "?"),
                    cost=metrics.get("cost_usd", 0), sec=metrics.get("seconds", "?"),
                    steps=metrics.get("steps_taken", 0))
    else:
        summary = t("ui_m_summary", model=metrics.get("model", "?"),
                    cost=metrics.get("cost_usd", 0), scost=session_cost,
                    sec=metrics.get("seconds", "?"), steps=metrics.get("steps_taken", 0),
                    stop=metrics.get("stop_reason") or "?")

    role_rows = ""
    for role, usage in (metrics.get("by_role") or {}).items():
        role_rows += (f"<tr><td>{safe_html(role)}</td><td>{usage['calls']}</td>"
                      f"<td>{usage['input_tokens']}</td><td>{usage['output_tokens']}</td>"
                      f"<td>${usage['cost_usd']:.4f}</td></tr>")

    details = (
        f"<details><summary>{t('ui_m_details')}</summary>"
        f"<table><tr>{t('ui_m_th')}</tr>"
        f"{role_rows}</table>"
        f"<div>{t('ui_m_tokens', calls=metrics.get('llm_calls', 0), tin=metrics.get('input_tokens', 0), tout=metrics.get('output_tokens', 0), cache=metrics.get('cache_read_tokens', 0))}</div>"
        f"<div>{t('ui_m_retrieval', hits=metrics.get('hits_seen', 0), ev=metrics.get('evidence_distilled', 0))}</div>"
        f"<div>{t('ui_m_injection', n=metrics.get('redacted_lines', 0))}</div>"
        "</details>")

    # safe_html, not html.escape: the summary interpolates the stop reason, which
    # reflect writes from the model's decision. The escape kept the HTML inert
    # but left a blank line able to end this HTML block, and a markdown image
    # after it would be fetched on render.
    await cl.Message(content=(f'<div style="color:{GRAY}; font-size:0.85em;">'
                              f'{safe_html(summary)}{details}</div>')).send()


def render_event(node_name: str, update: dict, view: RunView | None = None) -> None:
    """Called from a worker thread; cl.make_async copies the Chainlit
    context into it, which is why cl.run_sync works here. `view` is this
    question's memory (on_message makes one per question)."""
    view = view if view is not None else RunView()
    if node_name == "plan":
        if update["mode"] == "catalog":
            lines = [t("ui_plan_catalog", op=update["catalog_request"]["op"])]
        elif update["mode"] == "refusal":
            # The scope gate (#70): no queries were planned, so the step says
            # what happened instead of listing an empty query.
            lines = [t("ui_plan_refusal")]
        elif not update.get("current_query") and update.get("stop_reason"):
            # A re-plan with nothing left to search (#163): the reason, not an
            # empty query.
            lines = [t("ui_mode", mode=update["mode"]), t("ui_stopped", r=update["stop_reason"])]
        else:
            queries = [update["current_query"]] + update["queries"]
            lines = [t("ui_mode", mode=update["mode"]), t("ui_queries")]
            for query in queries:
                lines.append(f"- {query}")
        if update.get("catalog_fallback"):
            lines.append(t("ui_catalog_fallback_" + update["catalog_fallback"]))
        if update.get("book_filter"):
            lines.append(t("ui_book_filter", book=update["book_filter"]))
        if update.get("book_unresolved"):
            lines.append(t("ui_book_unresolved", q=update["book_unresolved"]))
        if update.get("clarify_unresolved"):
            lines.append(t("ui_clarify_unresolved"))
        if update.get("plan_fallback"):
            lines.append(t("ui_plan_fallback"))
        # plan opens by itself: what the agent decided to look for is the
        # reader's own question restated, not machinery.
        cl.run_sync(show_step(t("ui_step_plan"), "\n".join(lines), default_open=True))

    elif node_name == "act":
        lines = [t("ui_hits", n=len(update["hits"]))]
        for hit in update["hits"]:
            lines.append(f"- [{hit['corpus']}] {hit['book']} — {hit['section']}")
        for h in update.get("hits_log", []):
            view.passages[h["hit_id"]] = h["text"]
        cl.run_sync(show_step(t("ui_step_act", n=update["steps_taken"]), "\n".join(lines)))

    elif node_name == "observe":
        text = t("ui_evidence", n=len(update["evidence"]))
        if update["empty_streak"]:
            text += t("ui_streak", n=update["empty_streak"])
        cl.run_sync(show_step(t("ui_step_observe"), text))

    elif node_name == "reflect":
        # The read query a chapter marker may carry (ADR-025) is not part of
        # the step line: it comes off here, and the branches below see the
        # three-part marker they were written for.
        next_query, _ = split_read_query(update.get("current_query") or "")
        if next_query == "__clarify__":
            text = t("ui_clarify_step")
        elif next_query and next_query.startswith("__chapter__|"):
            _, book, section = (unescape_marker(part) for part in next_query.split("|", 2))
            text = t("ui_chapter", book=book, section=section)
        elif next_query and next_query.startswith("__book__|"):
            _, book, _ = next_query.split("|", 2)
            text = t("ui_probe", book=unescape_marker(book))
        elif next_query:
            text = t("ui_search_more", q=next_query)
        elif update.get("stop_reason"):
            # "enough evidence" and "step limit" are different outcomes; show the
            # real one instead of a generic "enough".
            text = t("ui_stopped", r=update["stop_reason"])
        else:
            text = t("ui_enough")
        if (update.get("query_replaced") or {}).get("from"):
            # A search the run already made, caught before it ran (#163).
            text = t("ui_search_repeat", q=update["query_replaced"]["from"]) + "\n" + text
        # The LAST reflect is the one that says why the search stopped, and
        # that is the sentence a reader judges the answer by; the ones that
        # only queue another query stay collapsed.
        cl.run_sync(show_step(t("ui_step_reflect"), text, default_open=not next_query))

    elif node_name == "clarify":
        cl.run_sync(show_step(t("ui_step_clarify"),
                              t("ui_user_clarified", a=update["clarification"])))

    elif node_name == "catalog":
        listing = update["catalog"]
        cl.run_sync(show_step(t("ui_step_catalog"), t("ui_catalog_step", op=listing["op"], n=listing["count"],
                                           total=listing["total"])))
        # Titles are index metadata, i.e. data: rendered as text like a model answer.
        # The shape of the result travels with the persisted message, so a resumed
        # chat rebuilds its memory without the list (on_chat_resume).
        shape = {key: listing[key] for key in ("op", "count", "total", "query", "resolved")}
        cl.run_sync(cl.Message(content=neutralize_markdown(html.escape(update["answer"], quote=False)),
                               metadata={"catalog": shape}).send())

    elif node_name == "synthesize":
        # The answer is model output over corpus text: poisoned corpus HTML
        # must render as text, not DOM (unsafe_allow_html is on for badges).
        cl.run_sync(cl.Message(content=safe_markdown(update["answer"])).send())

    elif node_name == "validate":
        cl.run_sync(cl.Message(content=verification_badge(update)).send())
        items = (update.get("provenance") or {}).get("items") or []
        if items:
            # The badge is a count; this is the openable evidence: each quote on
            # the passage it was checked against (the audits' first ask).
            cl.run_sync(cl.Message(content=evidence_passages(items, view.passages)).send())

    elif node_name == "metrics":
        cl.run_sync(show_metrics(update))


# --- clarify (HITL) ---
def ask_user_in_chat(question_to_user: str) -> str:
    """on_clarify for the web UI; called from a worker thread, hence
    cl.run_sync (see render_event)."""
    reply = cl.run_sync(
        cl.AskUserMessage(content=safe_markdown(question_to_user),
                          timeout=CLARIFY_TIMEOUT_SECONDS).send())
    if reply is None:
        # on timeout, the agent proceeds without the clarification
        return ""
    return reply["output"].strip()


# --- language / chat ---
@cl.set_chat_profiles
async def chat_profiles():
    """Chat profile doubles as the language switch: picking a profile
    starts a new chat, and existing threads keep the profile they were
    created with."""
    return [
        cl.ChatProfile(
            name=PROFILE_EN,
            markdown_description="Interface and agent answers in **English**."),
        cl.ChatProfile(
            name=PROFILE_UA,
            markdown_description="Інтерфейс і відповіді агента **українською**."),
    ]


# --- starters: the first screen ---------------------------------------------
def starter_language(interface_language: str | None) -> str:
    """The language the four starter questions are written in.

    `set_starters` is answered by an HTTP endpoint (`/project/settings`) before
    a chat session exists, so the chat profile that carries the session language
    has not been picked yet and `cl.user_session` is not this request's. Chainlit
    hands over the INTERFACE language instead ("en-US", "uk-UA"); anything this
    project does not speak falls back to the process default."""
    tag = (interface_language or "").lower()
    if tag.startswith("uk"):
        return "ua"
    if tag.startswith("en"):
        return "en"
    return LANG


def starter_questions(books: list) -> list[tuple[str, str]]:
    """(label, question) for the four behaviours the README claims — identify,
    the catalogue, the ask-back, and an honest refusal — written FROM THE INDEX
    that is actually loaded rather than from a hardcoded shelf, so a clone with
    its own books gets its own first screen (and so does the second index of
    #58). Three of the four name no book at all and are the same question on any
    shelf; the ask-back one is a template over two titles the catalogue holds.

    An empty index gets no starters: a first screen offering questions about
    books nobody has is worse than an empty one. A shelf of one gets three — the
    ask-back question needs two books to sit between."""
    if not books:
        return []
    rows = [(t("starter_identify_label"), t("starter_identify")),
            (t("starter_catalog_label"), t("starter_catalog"))]
    # Books with text first: a catalogue-only entry (a card and no transcript)
    # has no passage for the loop to quote, which is the wrong book to send a
    # reader's first question at.
    with_text = [book for book in books if getattr(book, "has_text", True)]
    pair = (with_text if len(with_text) >= 2 else books)[:2]
    if len(pair) == 2:
        first, second = pair
        # Two books of the same title are told apart by their index key, which
        # is what the ask-back would offer the reader anyway.
        names = ((first.key, second.key) if first.title == second.title
                 else (first.title, second.title))
        # Corpus text, like every other title this interface prints, and it
        # arrives from a file name: a book called "![x](http://evil/x.png)" or
        # "<img src=x onerror=...>" is one `ayl-add` away. A starter's message
        # becomes a user message and is rendered as Markdown — with
        # unsafe_allow_html on, which this app needs for its own badges — so
        # without this the FIRST screen carries a third-party fetch and a tag.
        # Same helper as the catalogue answer and the steps.
        #
        # The cost is real and narrow: the message is also the question that is
        # sent, so a title containing & < > reaches the planner escaped and the
        # catalogue resolver may not match it. A title that needs escaping is
        # already a title this starter cannot usefully ask about, and the demo
        # corpus has none; rendering it safely matters more than asking about it.
        rows.append((t("starter_clarify_label"),
                     t("starter_clarify", a=safe_markdown(names[0]), b=safe_markdown(names[1]))))
    rows.append((t("starter_refusal_label"), t("starter_refusal")))
    return rows


@cl.set_starters
async def chat_starters(user=None, language=None) -> list:
    """The four questions on the empty chat screen.

    The screen used to be one sentence naming four node names and then nothing:
    a reader arriving at it had no way of knowing which question exercises the
    loop (design critique 16.09 §1.2). Chainlit only draws it while the thread
    has no message at all, which is why `on_chat_start` no longer sends a
    welcome line. It does not draw `chainlit.md` there either — that is behind
    the header's "Readme" button — so these four labels are the only thing a
    first-time reader is shown, and each one has to say what it will do.

    Reading the index is blocking work (LanceDB) in an HTTP handler, so it runs
    in a thread. An index that cannot be read is not an error here: the reader
    gets the empty screen they would have got anyway, and the preflight in
    `on_chat_start` is what tells them what is wrong."""
    previous = get_lang()
    set_lang(starter_language(language))
    try:
        try:
            books = await asyncio.to_thread(nodes.list_books)
        except Exception as error:
            log.warning("no starters: the catalogue could not be read (%s: %s)",
                        type(error).__name__, error)
            books = []
        # Titles are index metadata, i.e. data. They are the label of a button
        # and the text of a message the reader sends, never HTML: Chainlit
        # renders both as text, and nothing here builds markup around them.
        return [cl.Starter(label=label, message=question)
                for label, question in starter_questions(books)]
    finally:
        # The questions are formatted before the language goes back: this
        # coroutine has its own context copy, but the restore keeps the process
        # default honest for anything sharing it.
        set_lang(previous)


def session_lang(chat_profile: str | None) -> str:
    """Session language from the chat profile name, falling back to the
    process default (ASK_LANG) when no profile is set."""
    if chat_profile == PROFILE_EN:
        return "en"
    if chat_profile == PROFILE_UA:
        return "ua"
    return LANG


@cl.on_chat_start
async def on_chat_start() -> None:
    lang = session_lang(cl.user_session.get("chat_profile"))
    cl.user_session.set("lang", lang)
    set_lang(lang)  # before the welcome message, so t() speaks the profile language
    cl.user_session.set("history", [])
    cl.user_session.set("session_cost", 0.0)
    # Again here, not only at import: the -wal and -journal siblings hold the
    # same questions and answers as the db, and SQLite creates them with the
    # process umask when the data layer opens a session — i.e. after the import
    # narrowed what existed then. Before the preflight, so the path that reports
    # problems and returns narrows them too.
    own_read_write_only(CHAT_DB_PATH)
    # Environment problems as a readable message instead of a traceback on the
    # first question (which would also bill an LLM call before failing).
    problems = await cl.make_async(check_environment)()
    cl.user_session.set("ready", not problems)
    if problems:
        text = t("pf_header") + "\n" + "\n".join(f"- {p}" for p in problems)
        await cl.Message(content=safe_markdown(text)).send()
        return
    # Non-fatal notices (a degraded index, e.g. no cards table): the session
    # works, but the user is told in the chat, not only in the server log.
    notices = getattr(problems, "notices", [])
    if notices:
        text = t("pf_notice_header") + "\n" + "\n".join(f"- {n}" for n in notices)
        await cl.Message(content=safe_markdown(text)).send()
    # No welcome MESSAGE any more. Chainlit draws its welcome screen — this
    # project's chainlit.md, and under it the four starters — only while the
    # thread holds no message at all, so the one sentence that used to be sent
    # here was the thing that stopped the first screen from teaching anything
    # (design critique 16.09 §1.2). A session whose preflight failed returns
    # above and keeps its message: a reader whose environment is broken should
    # read why, not be offered four questions it cannot answer.


@cl.on_chat_resume
async def on_chat_resume(thread) -> None:
    """Restore the resumed thread's language and rebuild the runner's
    history format from the thread's persisted steps."""
    # Chainlit puts the thread's chat_profile into the session before this
    # callback runs; fall back to thread metadata (SQLite returns it as a
    # JSON string).
    chat_profile = cl.user_session.get("chat_profile")
    if not chat_profile:
        metadata = thread.get("metadata") or {}
        if isinstance(metadata, str):
            try:
                metadata = json.loads(metadata)
            except ValueError:
                metadata = {}
        chat_profile = metadata.get("chat_profile")
    lang = session_lang(chat_profile)
    cl.user_session.set("lang", lang)
    set_lang(lang)

    history = []
    last_question = ""
    for step in thread.get("steps", []):
        step_output = (step.get("output") or "").strip()
        if not step_output:
            continue
        if step.get("type") == "user_message":
            last_question = step_output
        elif step.get("type") == "assistant_message":
            # badges/metrics (HTML) are not agent answers, and neither is the
            # welcome line threads created before 2026-09-16 still carry (it is
            # not sent any more: the welcome screen and its starters need an
            # empty thread to be drawn at all)
            if step_output.startswith("<div") or step_output.startswith("Ask Your Library —"):
                continue
            if last_question:
                # A catalogue answer is remembered by its shape only (never the
                # titles): the shape rides on the persisted message's metadata.
                meta = step.get("metadata") or {}
                if isinstance(meta, str):
                    try:
                        meta = json.loads(meta)
                    except ValueError:
                        meta = {}
                catalog_shape = meta.get("catalog") if isinstance(meta, dict) else None
                # The answer was escaped for rendering (html.escape at write
                # time); escaping is the browser's business, not the model's.
                # Without this the resumed conversation memory carries "&amp;"
                # and "&lt;" into the next planner and synthesize prompt.
                history.append(history_entry(last_question, html.unescape(step_output),
                                             catalog_shape))
                last_question = ""
    cl.user_session.set("history", history)
    cl.user_session.set("session_cost", 0.0)


@cl.on_message
async def on_message(message: cl.Message) -> None:
    # Language first: this ContextVar write travels with the context into
    # the worker thread via cl.make_async, so the agent's own generated
    # text follows it too.
    set_lang(cl.user_session.get("lang") or LANG)
    if not cl.user_session.get("ready"):
        # A failed preflight must not let a question reach the (billed) planner.
        problems = await cl.make_async(check_environment)()
        if problems:
            text = t("pf_header") + "\n" + "\n".join(f"- {p}" for p in problems)
            await cl.Message(content=safe_markdown(text)).send()
            return
        cl.user_session.set("ready", True)
    history = cl.user_session.get("history")
    view = RunView()
    try:
        result = await cl.make_async(run_question)(
            GRAPH, message.content, history, SCRATCH_DIR,
            on_event=functools.partial(render_event, view=view), on_clarify=ask_user_in_chat)
    except Exception as error:
        # A failure inside the run is reported ON the result (the runner keeps
        # the metrics of what it spent); anything raised around it — the
        # scratchpad, mostly — becomes one here, so the reader sees one shape.
        result = failed_result(message.content, error)
    if result.failure is not None:
        # Class + short message only: a raw exception can leak paths and
        # provider details into the chat (the runner has already replaced this
        # machine's paths and every URL's credential, path and query, and
        # withheld a provider's text while a configured URL carries a
        # credential: `dataflow.failure_text`; the 200-character cut is this
        # interface's own rule). The same text is stored in the chat database.
        short = f"{result.failure.type}: {result.failure.message[:200]}"
        # Same treatment as every other message: an exception message can carry
        # corpus text (a book title in a lookup error). Plain markdown, not an
        # HTML block, so the escape and the image neutralization are the whole
        # job and the line breaks stay line breaks.
        await cl.Message(content=safe_markdown(t("ui_error", e=short))).send()
        return
    answer = result.answer

    # Conversation memory: the question plus a truncated answer; a catalogue
    # answer only as its shape, never the list of titles.
    history.append(history_entry(message.content, answer, result.catalog or None))
