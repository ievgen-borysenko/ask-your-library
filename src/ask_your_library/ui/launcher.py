"""Ask Your Library — what `ayl ui` does before Chainlit starts.

Chainlit reads its settings from `<app root>/.chainlit/config.toml`, and the
app root is `CHAINLIT_APP_ROOT` or the working directory
(`chainlit/config.py`). Where it finds no config it WRITES ITS OWN DEFAULT
(`chainlit.config.init_config`) and where it finds no `chainlit.md` it writes a
placeholder (`chainlit.markdown.init_markdown`) — silently, and then serves
from it. Chainlit's default is not this app's configuration. Its
`allow_origins` is `["*"]`, where ours names the two loopback origins at the
serving port; its `unsafe_allow_html` is false, where the provenance badge and
the metrics footer are HTML; its `auto_tag_thread` is true, and with it on
SQLite refuses the tag list and the insert that carries a chat's title is lost.
Its `[features.mcp] enabled` happens to agree with ours in 2.12.0 — which is
Chainlit's decision to revisit at any release, not ours to lose track of, and
SECURITY.md names that line as what keeps MCP off.

That is why the web chat used to be startable only from the checkout: the
committed `.chainlit/config.toml` was the app root's only because the command
was run there. It is now this package's own file, and this module writes it
into the app root on EVERY start — so the configuration a server runs under is
the one shipped with the code that reads it, wherever the package is
installed, and a hand-edited copy in the app root cannot quietly put MCP back.

The chat database and the auth secret are `app.py`'s, but WHERE they live is
decided here (`chainlit_dir`), for the web chat and for `ayl backup` alike: under
`$AYL_HOME/ui/.chainlit/`, beside the config this module writes (ADR-026), with a
checkout's older `.chainlit/chat.db` still read where it is until the sunset.
Both it and the scratchpads are refused inside a git work tree before anything
of the web chat is written (`refuse_work_tree`, ADR-032).
"""
import errno
import hashlib
import ipaddress
import json
import os
import re
import secrets
import shlex
import shutil
import stat
import subprocess
import sys
from pathlib import Path

from .. import config, home
from ..paths import REPO_ROOT

PACKAGE = Path(__file__).resolve().parent
APP = PACKAGE / "app.py"
CONFIG_TEMPLATE = PACKAGE / "chainlit_config.toml"
TRANSLATION = PACKAGE / "translations" / "en-US.json"
WELCOME = PACKAGE / "welcome.md"

# SHA-256 of every earlier version of the two copied files that a release
# shipped since `prepare` started copying them (0.5.0). A copy byte-identical
# to one of these is ours, left over from that release, and is replaced on the
# next start; any other content is a reader's edit and stays theirs.
SHIPPED_EARLIER = {
    TRANSLATION.name: (
        # 0.5.0 and 0.5.1 (c5606e8): the login field still read "Email address".
        "a86d6996f51c9c9c637faffef5ea402a3ca40fa62fc3c5fa91faafa7808d6362",
    ),
    WELCOME.name: (
        # 0.5.0 (c5606e8): told the reader to type the username into "Email address".
        "193e8249a7ab8f810acdde39674767b75dbadab34009bc11f90ae6dc0b02df6d",
        # 0.5.1 (f11808c): the same sentence, under the reworded footer line.
        "66fa47b1c16d8d560163277dfa8a9da452723ad0e74cb7fd08145aedcb7a84ba",
    ),
}

# Chainlit's own (chainlit/config.py); repeated rather than imported, because
# `ayl ui --help` must answer on an installation without the `ui` extra.
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8000

# The one line of the template that is not shipped as written: the port a
# server was started on is not knowable when the template is packaged.
ALLOW_ORIGINS = re.compile(r"^allow_origins\s*=.*$", re.M)

# A bind address is not an origin: no browser sends `Origin: http://0.0.0.0:…`.
# `0` and `::0` are the same wildcard written shorter, and `inet_aton` accepts
# both where a server binds.
WILDCARD_HOSTS = {"", "0.0.0.0", "0", "::", "::0", "*"}

# A DNS hostname, label by label: letters, digits and inner hyphens, 63 octets
# a label and 253 in total, with one optional trailing dot. Deliberately not a
# superset of what a resolver would take — what this admits is written into a
# TOML file and into a command line.
HOSTNAME = re.compile(r"(?!-)[A-Za-z0-9-]{1,63}(?<!-)(\.(?!-)[A-Za-z0-9-]{1,63}(?<!-))*\.?")


def default_host() -> str:
    """`CHAINLIT_HOST`, else loopback. Chainlit's CLI reads the same name when
    no `--host` is written; it is read here as well because `ayl ui` always
    passes the flag, and a variable a reader set that the command silently
    overrode would be worse than not supporting it."""
    return os.environ.get("CHAINLIT_HOST", "").strip() or DEFAULT_HOST


def checked_port(raw, named: str = "--port") -> int:
    """`raw` as a port number, or a refusal naming where it came from.

    Digits only, anything else refused rather than rounded — the rule `app.py`
    applies to its own numeric knob. One function for the variable and for the
    flag, because they end in the same two places: the command line of the
    server, and the `allow_origins` line of the file that decides its CORS
    list. `argparse`'s `type=int` would take `-1`, `+8000` and `0x1f90`."""
    text = str(raw).strip()
    if not re.fullmatch(r"[0-9]+", text) or not 0 < int(text) < 65536:
        raise SystemExit(f"{named} must be digits only, a port number between 1 and 65535")
    return int(text)


def default_port() -> int:
    """`CHAINLIT_PORT`, else 8000, on the same reasoning as `default_host`.
    Blank means unset, as blank does for every other knob here."""
    raw = os.environ.get("CHAINLIT_PORT", "").strip()
    return checked_port(raw, "CHAINLIT_PORT") if raw else DEFAULT_PORT


def app_root() -> Path:
    """The directory Chainlit is pointed at: `AYL_CHAINLIT_DIR`'s parent when
    that is set, else `$AYL_HOME/ui`.

    `AYL_CHAINLIT_DIR` names the `.chainlit/` directory itself — `app.py` reads
    it for the chat database and the auth secret — and Chainlit derives its own
    `.chainlit/` from the root above it, so taking the parent is what puts the
    config, the translations, the chat db and the secret in one directory
    rather than two.

    Unset, this is also where the chat database and the auth secret land
    (`chainlit_dir`): under `AYL_HOME` and never in the working directory,
    which is a place anyone can prepare in advance. The one exception is a
    checkout whose web chat already wrote a `.chainlit/chat.db` before the
    default moved: that history is read where it is until the sunset, and the
    app root stays here.

    The files this module writes into the root — a `config.toml` rendered
    from a template in this package, Chainlit's own `en-US.json` and a welcome
    page that is already in the repository — are not the reader's text. The
    chat database beside them is: every question, and answers that quote the
    reader's books. Since those are the reader's own purchased books by
    default (0.5.0), the web chat is refused inside a git work tree like the
    index (ADR-032, which reverses the "start it anyway" of ADR-026 and #94);
    `refuse_work_tree` checks the chat database's folder and the scratchpads
    before `prepare` writes anything here, and `AYL_CHAINLIT_DIR`,
    `ASK_SCRATCH_DIR` or `AYL_ALLOW_WORK_TREE=1` are the ways out."""
    named = os.environ.get("AYL_CHAINLIT_DIR")
    if named:
        return chainlit_dir().parent
    return home.ayl_home() / "ui"


def legacy_chat_db() -> Path | None:
    """The checkout's `.chainlit/chat.db`, when the web chat wrote one there
    before its default moved under `AYL_HOME` (ADR-026), else None.

    The same rule as the index's clause 2 (`config.resolve_db_path`): a
    reader's chat history is read where it is, with a notice, and never moved,
    copied or deleted by code. Only a FILE counts — a `.chainlit/` with no
    chat database in it is what any import of Chainlit in the checkout leaves
    behind, and it holds nothing to keep."""
    if REPO_ROOT:
        old = Path(REPO_ROOT) / ".chainlit" / "chat.db"
        if old.is_file():
            return old
    return None


def legacy_chat_db_move(old: Path) -> str:
    """The move of a checkout's old chat database, in words a terminal takes:
    the folder it moves into is shell-quoted, like the index's
    (`config.legacy_db_move`)."""
    new = app_root() / ".chainlit"
    move = "with the web chat stopped, move chat.db (and a chat.db-wal / chat.db-shm beside it)"
    return home.screened(
        f"{move} from {shlex.quote(str(old.parent))} into {shlex.quote(str(new))}",
        f"{move} from the checkout's .chainlit folder into the one AYL_CHAINLIT_DIR names, "
        f"$AYL_HOME/ui/.chainlit by default ({home.HIDDEN})", old, new, kind="chat")


def legacy_chat_db_notice(old: Path) -> str:
    """The one line the web chat prints at its start when `legacy_chat_db` is
    what it reads — which, the checkout being a git work tree, is only with
    `AYL_ALLOW_WORK_TREE=1` (`refuse_work_tree`) or from a source tree with no
    `.git`. The way to keep it where it is names the folder with
    `AYL_CHAINLIT_DIR`, so it outlives the old-place rule this same line says
    is going away, and inside a work tree adds the override, since that
    variable naming a folder there is refused too. Shell-quoted, like the
    index's notice: it is copied into a terminal."""
    new = app_root() / ".chainlit"
    keep = f"AYL_CHAINLIT_DIR={shlex.quote(str(old.parent.absolute()))}"
    if home.git_work_tree_of(old) is not None:
        keep += f" {home.ALLOW_WORK_TREE}=1"
    until = (f"the old place is read until {config.LEGACY_DB_SUNSET}, when it becomes an "
             f"error. Nothing is moved for you: with the web chat stopped, move chat.db (and a "
             f"chat.db-wal / chat.db-shm beside it)")
    return home.screened(
        f"note: the web chat's history is read from {old}, the old default. The default is now "
        f"{new}; {until} into {shlex.quote(str(new))}, or set {keep} to keep it where it is.",
        f"note: the web chat's history is read from the checkout's .chainlit/chat.db, the old "
        f"default ({home.HIDDEN}). The default is now the folder AYL_CHAINLIT_DIR names, "
        f"$AYL_HOME/ui/.chainlit by default; {until} into it, or set AYL_CHAINLIT_DIR to the "
        f"old folder to keep it where it is.", old, old.parent.absolute(), new, kind="chat")


def chainlit_dir() -> Path:
    """The directory the web chat keeps its chat database and its auth secret
    in, as an ABSOLUTE path: `AYL_CHAINLIT_DIR` when set, else the checkout's
    `.chainlit/` when it already holds a chat database (`legacy_chat_db`), else
    the app root's — `$AYL_HOME/ui/.chainlit/`.

    One function, imported by `app.py` (which reads it at its import) and by
    `ingest/backup.py` (which reads it per call, for `ayl backup` and for the
    file `ayl restore` writes). Written twice, the two spellings disagreed the
    moment one of them grew `expanduser`.

    `expanduser` and `resolve` are the point: `.env.example` recommends
    `AYL_CHAINLIT_DIR=~/AskYourLibrary/ui/.chainlit`, and a `~` no shell
    expanded is an ordinary directory name — `Path("~/x")` is `<cwd>/~/x`. The
    server would have minted its auth secret in one place and `ayl backup`
    looked for the chat database in another, both of them under a literal `~`
    folder in whatever directory each was started from. Resolving also settles
    `..` and symlinks before the path is compared or written to.

    The working directory is never a branch here; see `app.py`."""
    named = os.environ.get("AYL_CHAINLIT_DIR")
    if named:
        return Path(named).expanduser().resolve()
    legacy = legacy_chat_db()
    if legacy is not None:
        return legacy.parent
    return app_root() / ".chainlit"


def scratch_dir() -> Path:
    """`home.scratch_dir`: the one rule for where scratchpads go, which the CLI
    reads too. Kept under this name because `start` hands its answer to the
    server it starts, and callers and tests reach it here."""
    return home.scratch_dir()


# The chat database and the journal files SQLite keeps beside it.
CHAT_DB_FILES = ("chat.db", "chat.db-wal", "chat.db-shm", "chat.db-journal")
# The file that holds the key signing the server's login tokens, beside the
# chat database (its name on disk stays `auth-secret`).
SIGNER_FILE_NAME = "auth-secret"


def refuse_work_tree() -> None:
    """The web chat's two places for the reader's text, refused inside a git
    work tree before anything of the chat is written (ADR-032): the folder of
    the chat database and auth secret (`chainlit_dir`), and the scratchpads.
    Raises `home.WorkTreeRefusal`; with `AYL_ALLOW_WORK_TREE=1` each passes
    with its one line on stderr.

    Called by `prepare`, for a server `ayl ui` starts, and by `app.py` at its
    import, for one started with `chainlit run` directly. A checkout's old
    chat database (`legacy_chat_db`) is inside that checkout, so the refusal
    then carries its move as well.

    The folder alone is not enough: SQLite follows a symlink at `chat.db`, and
    writes its journal beside the file it resolves to, so the database file
    and its journal names are judged too, each resolved — a link planted at
    any of them that points into a work tree is refused like the folder; and
    the auth secret, which is minted and chmodded there (`auth_secret`)."""
    chat = chainlit_dir()
    legacy = None if os.environ.get("AYL_CHAINLIT_DIR") else legacy_chat_db()
    try:
        home.refuse_in_work_tree(chat, "chat")
    except home.WorkTreeRefusal as error:
        if legacy is None or chat != legacy.parent:
            raise
        raise home.WorkTreeRefusal(f"{error} It is the old default, the checkout's "
                                   f".chainlit/chat.db: {legacy_chat_db_move(legacy)}.") from None
    for name in (*CHAT_DB_FILES, SIGNER_FILE_NAME):
        home.refuse_in_work_tree(chat / name, "chat")
    home.refuse_in_work_tree(scratch_dir(), "scratch")


def auth_secret(chat: Path) -> str:
    """The key that signs this server's login tokens, `chat/auth-secret`:
    minted on the first start (0600 from the first byte), read on every later
    one.

    Never through a link at its name and never from a file with another name
    too: either would make a file this program never wrote the signing key
    (a checkout's, or one somebody else can read), and setting its mode to
    0600 would change that file. So it is made with O_EXCL|O_NOFOLLOW, opened
    with O_NOFOLLOW, judged on its descriptor (a regular file with one name),
    and its mode set through the descriptor. A refusal is a RuntimeError with
    the sentence, naming no path that holds a protected value."""
    path = Path(chat) / SIGNER_FILE_NAME
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    try:
        made = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | nofollow, 0o600)
    except FileExistsError:
        pass                                  # one already there, or a link at its name
    else:
        with os.fdopen(made, "w") as out:
            out.write(secrets.token_hex(32))
    tail = ("so it is not read as the key that signs every login token, nor its mode changed. "
            "Remove it; a new one is made at the next start.")
    try:
        handle = os.open(path, os.O_RDONLY | nofollow)
    except OSError as error:
        if error.errno != errno.ELOOP:
            raise
        raise RuntimeError(home.screened(
            f"{path} is a link, {tail}",
            f"The web chat's auth secret ({home.HIDDEN}) is a link, {tail}",
            path, kind="chat")) from None
    with os.fdopen(handle, "r", encoding="utf-8") as secret:
        held = os.fstat(secret.fileno())
        if not stat.S_ISREG(held.st_mode) or held.st_nlink > 1:
            why = ("is not a regular file" if not stat.S_ISREG(held.st_mode)
                   else "has another name too (a hard link to a file elsewhere)")
            raise RuntimeError(home.screened(
                f"{path} {why}, {tail}",
                f"The web chat's auth secret ({home.HIDDEN}) {why}, {tail}",
                path, kind="chat"))
        os.fchmod(secret.fileno(), 0o600)
        return secret.read().strip()


def checked_host(host: str) -> str:
    """`host` if it is an address a server could bind AND a browser could be
    pointed at — an IPv4 literal or a DNS hostname, lowercased — else a
    refusal.

    Validated because of where it goes: `render_config` writes it into a TOML
    file, and the value can arrive from a `.env` that Chainlit loads before
    anything here runs. `CHAINLIT_HOST=evil"]` would close the `allow_origins`
    array and let whatever follows it be read as further TOML — new keys, in
    the file that decides this server's CORS list, its HTML policy and whether
    MCP is on. Quoting alone (`json.dumps`, below) closes the injection; this
    refuses the value as well, because a host nobody can reach is not a thing
    to start a server on quietly.

    Lowercased because the `Host` check it feeds compares strings exactly
    (`starlette.middleware.trustedhost`) and a browser sends the name
    lowercased: `--host Books.local` was a server that answered 400 to the
    name it had just been told to serve. A DNS name is case-insensitive, so
    this loses nothing; an IPv4 literal has no case to lose.

    An IPv6 LITERAL is refused, and that is a real limit rather than an
    oversight. A browser asks for `[::1]:8000`, and the middleware reads the
    host as `headers["host"].split(":")[0]` — which is `[` for every bracketed
    address there is. Accepting `--host ::1` would therefore bind the address
    and then refuse every request that reached it, with 400 and no explanation.
    Refusing it says the same thing at the one moment it can still be acted on.
    Matching both sides would mean parsing the `Host` header ourselves in place
    of that middleware, which is a bigger decision than this flag. `::` and
    `::0` are unaffected: they are a wildcard BIND, not a name, and never reach
    here."""
    name = (host or "").strip()
    try:
        address = ipaddress.ip_address(name)
    except ValueError:
        address = None
    # Neither refusal prints the value: it is the reader's to set, a `.env` may
    # interpolate anything into it, and a refused one is by definition not a
    # host name this command chose. The setting is named instead.
    if address is not None and address.version == 6:
        raise SystemExit("the host named with --host / CHAINLIT_HOST is an IPv6 address, which "
                         "cannot be served: it reaches this server as a bracketed Host header, "
                         "which the host check cannot match, so every browser request would be "
                         "refused. Use a DNS name that resolves to it, or 127.0.0.1")
    if address is not None:
        return name
    if len(name) > 253 or not HOSTNAME.fullmatch(name):
        raise SystemExit("the host named with --host / CHAINLIT_HOST is not a host (its value is "
                         "not shown): it takes an IPv4 address or a DNS name")
    return name.lower()


def _origin(host: str, port: int) -> str:
    """`http://host:port`, with an IPv6 address in the brackets a URL needs.

    Nothing reaches the bracket branch today — `checked_host` refuses IPv6
    literals and the wildcards never get this far — and it stays because the
    day that refusal is lifted, an origin written without the brackets is a
    silently wrong CORS entry, not a syntax error anything would catch."""
    return f"http://[{host}]:{port}" if ":" in host else f"http://{host}:{port}"


def allow_origins(host: str, port: int) -> list[str]:
    """The CORS list the written config carries: the two loopback origins at
    the port this server is actually starting on, plus the host it was given
    when that is a name a browser could be pointed at.

    A page this server served is same-origin and needs no entry here at all;
    the list matters the other way round. A port is not part of an origin's
    site, so an entry naming a port the server is NOT on is a page on that port
    allowed to read the thread endpoints with the (SameSite) login cookie —
    which is what a `:8000` hard-coded into the shipped file became the moment
    anyone passed `--port`."""
    origins = [_origin("localhost", port), _origin("127.0.0.1", port)]
    name = (host or "").strip()
    if name in WILDCARD_HOSTS:
        return origins
    name = checked_host(name)
    if _origin(name, port) not in origins:
        origins.append(_origin(name, port))
    return origins


def render_config(host: str, port: int) -> str:
    """The packaged template with `allow_origins` rewritten for this start.

    The template is valid TOML as it ships — it is the file the tests read as
    the configuration this project makes — so the substitution is a line
    rewrite rather than a placeholder. Exactly one line must match: the day the
    template loses that key or grows a second one, this is a refusal to start
    and not a server running on origins nobody wrote.

    The list is built with `json.dumps` and the host is checked before it gets
    here: a TOML array of basic strings is JSON's array of strings, and the
    value being interpolated can come from a `.env` (`CHAINLIT_HOST=evil"]`
    would otherwise close the array and write keys of its own into this
    file)."""
    line = "allow_origins = " + json.dumps(allow_origins(host, port))
    rendered, replaced = ALLOW_ORIGINS.subn(lambda _: line,
                                            CONFIG_TEMPLATE.read_text(encoding="utf-8"))
    if replaced != 1:
        raise RuntimeError(f"{CONFIG_TEMPLATE} has {replaced} allow_origins lines, expected 1: "
                           f"the port this server serves on could not be written into the "
                           f"Chainlit configuration")
    return rendered


def prepare(host: str = DEFAULT_HOST, port: int = DEFAULT_PORT) -> Path:
    """Make the app root what Chainlit is about to read, and return it.

    The config is written on every start, overwriting whatever is there: it is
    generated output, the security-relevant half of it (`allow_origins`,
    `[features.mcp]`, `unsafe_allow_html`) has to match the code that ships
    with it, and a copy left behind by an older version — or edited by hand —
    is a server running on decisions nobody made in this release, MCP among
    them.

    `write_text`, not `home.write_private`: this file is generated from the
    package, not the reader's text, and what that writer also buys, an atomic
    rename, this does not need: a half-written `config.toml` is not valid TOML,
    and Chainlit refuses to start on it rather than serving half a policy. The
    next start rewrites it from the template either way.

    The translation and the welcome page are copied when they are absent, or
    when the copy there is byte for byte one an earlier release put there
    (`SHIPPED_EARLIER`), so an upgrade brings the new wording along; any other
    content is a reader's edit and is left alone. Neither file carries a
    decision the code depends on, and Chainlit itself would otherwise seed the
    directory with its own `en-US.json` (the copy step skips a file that
    already exists, which is the whole reason ours has to be there first).

    Nothing is written before `refuse_work_tree` has passed: a web chat that
    would keep the reader's history inside a checkout is not prepared at all."""
    refuse_work_tree()
    root = app_root()
    (root / ".chainlit" / "translations").mkdir(parents=True, exist_ok=True)
    (root / ".chainlit" / "config.toml").write_text(render_config(host, port), encoding="utf-8")
    for source, target in ((TRANSLATION, root / ".chainlit" / "translations" / "en-US.json"),
                           (WELCOME, root / "chainlit.md")):
        if not target.exists() or (hashlib.sha256(target.read_bytes()).hexdigest()
                                   in SHIPPED_EARLIER[source.name]):
            shutil.copyfile(source, target)
    return root


def chainlit_command() -> str:
    """The `chainlit` console script beside the interpreter that is running
    this, or the bare name for PATH to resolve.

    The installation this package was imported from is the one whose Chainlit
    matches it, and it is not always the one on PATH: a test, a cron line or an
    editor that calls the interpreter by its absolute path gets an environment
    where `chainlit` resolves to nothing at all. The bare name is kept as the
    fallback for an installation that put the script somewhere else; `ayl ui`
    turns the FileNotFoundError from it into the sentence naming the extra."""
    beside = Path(sys.executable).parent / "chainlit"
    return str(beside) if beside.exists() else "chainlit"


def start(root: Path, host: str = DEFAULT_HOST, port: int = DEFAULT_PORT,
          extra: list[str] | None = None) -> int:
    """`chainlit run` against the packaged app, in the app root `root`.

    `CHAINLIT_APP_ROOT` is set for the child rather than exported here or
    leaned on through a working directory: it is the one name that decides
    which `.chainlit/` Chainlit reads, and the child is the only process that
    should be affected by it.

    `ASK_SCRATCH_DIR` is resolved for the child too, and for the same reason:
    everything this server writes belongs somewhere it was told to write, not
    in the directory the command was typed in (`scratch_dir`). The host reaches
    the app as Chainlit's own `CHAINLIT_HOST` — `chainlit run --host` exports
    it before it loads the application module — which is what lets `app.py`
    trust that name in its `Host` check.

    Apart from `prepare` so that a caller can tell the two failures apart: the
    only FileNotFoundError this raises is the `chainlit` executable, which
    `ayl ui` answers by naming the extra."""
    environment = {**os.environ, "CHAINLIT_APP_ROOT": str(root),
                   "ASK_SCRATCH_DIR": str(scratch_dir())}
    return subprocess.call([chainlit_command(), "run", str(APP), "--host", host,
                            "--port", str(port), *(extra or [])], env=environment)


def run(host: str = DEFAULT_HOST, port: int = DEFAULT_PORT, extra: list[str] | None = None) -> int:
    """The whole of what `ayl ui` does: prepare the app root, then serve."""
    return start(prepare(host, port), host, port, extra)
