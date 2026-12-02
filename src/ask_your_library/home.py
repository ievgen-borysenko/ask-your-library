"""The reader's own folder, `AYL_HOME`, and the one rule that guards every
place this machine writes the reader's text.

`AYL_HOME` (default `~/AskYourLibrary`) is where everything this machine builds
for the reader has its default (ADR-026): the index (`$AYL_HOME/index`, decided
in `config.resolve_db_path`), the scratchpads (`scratch_dir` below), the web
chat's app root and chat database (`$AYL_HOME/ui`, `ui.launcher`), the demo
library and the local cards (`$AYL_HOME/cards/tech`).

Since 0.5.0 an index holds the reader's own purchased books by default, and
everything downstream of it carries their text: a scratchpad holds the
retrieved passages verbatim, the chat database holds answers that quote them, a
backup is a copy of the index. None of that goes in a folder inside a
repository: a line in `.gitignore` is a convention a `git add -f` walks
through, and a folder that is not in the tree cannot be committed by anyone.

So the rule is a check, and it follows the CONTENT, not the path setting
(ADR-032, amending ADR-026): `refuse_in_work_tree` refuses a path that resolves
inside a git work tree — this repository's or any other — before anything is
written to it, whatever decided the path: the default under `AYL_HOME`, a
variable the reader set (`LIBRARY_DB_PATH`, `ASK_SCRATCH_DIR`,
`AYL_CHAINLIT_DIR`) or a flag (`--db`, `--chat-db`, a backup destination).
Every sink calls this one function with its kind, and the refusal names two ways
out: the smaller one for that kind (the variable that puts that one file
elsewhere, `OVERRIDES`), and `AYL_ALLOW_WORK_TREE=1`, the one override for a
reader who keeps a work tree on purpose. With the override set the write goes
through, and one line on stderr per process and kind says where it went.
`private_file` and `write_private` apply the same check to the file itself, so a
symlink planted at the file's name cannot carry the write into a checkout; a
symlinked FILE is refused whatever the override says. One sink is stricter than
this rule: a local card of the engineer's shelf (`scripts/fetch_tech_shelf.py`,
`card_path`) is refused inside THIS repository — its tree, or any other work
tree of it (`in_repository`) — whatever the override says. That boundary is a
NoDerivatives licence's, not the reader's to waive.

What is detected is a `.git` directory or file in the path or above it. A
bare-repository setup whose work tree is elsewhere — dotfiles kept with
`git --git-dir=~/.dotfiles --work-tree=~` — leaves no `.git` in the home
directory and is NOT detected: with one, point AYL_HOME at a folder that setup
does not track.
"""
import os
import secrets
import shlex
import stat
import sys
from collections.abc import Iterable
from pathlib import Path

from ask_your_library import config, protected

# The one override, for every sink (ADR-032). Exactly `1`, the raw value as
# the process sees it, nothing stripped; anything else — ` 1`, `1 `, blank,
# `true`, `yes`, `0` — is unset, so a value nobody meant as consent, or one
# a typo or an interpolation produced, is never read as one. Read per call and
# never at import, through the usual precedence (exported, the project's
# `.env`, `$AYL_HOME/config.env`), which `config` has already applied to
# `os.environ` by the time anything here runs.
ALLOW_WORK_TREE = "AYL_ALLOW_WORK_TREE"


class WorkTreeRefusal(RuntimeError):
    """A path refused because it lies inside a git work tree. A RuntimeError,
    so every caller that already turned the refusal into one line keeps doing
    so; its own class, so a caller that has other RuntimeErrors to let through
    (the launcher's template check) can tell this one apart."""


def git_work_tree_of(path: Path) -> Path | None:
    """The git work tree `path` would be inside, or None.

    Resolved first, so a symlink that points into a checkout counts as inside
    it, and walked up from the nearest ancestor that exists, because the folder
    being checked is usually about to be created. A `.git` directory and a
    `.git` file (a linked worktree, a submodule) both mark a work tree.

    Judged as given: a leading `~` is NOT expanded here. `Path("~/x")` is
    `<cwd>/~/x` to every file operation, so expanding it would judge a folder
    the writer never opens; a caller whose writer expands (a CLI flag, a
    variable read with `expanduser`) expands before it asks.

    A folder on the way that cannot be searched counts as a work tree: what
    is under it cannot be told apart from one (`_work_tree_probe`)."""
    return _work_tree_probe(path)[0]


def _mode(path: Path) -> int | None:
    """The `st_mode` of what `path` names, links followed, or None when nothing
    is there (ENOENT, ENOTDIR). Every other error is raised — a folder on the
    way that cannot be searched above all.

    The work-tree and licence probes ask this instead of `Path.exists`,
    `is_dir` or `is_file`: from Python 3.14 those answer False to EVERY
    OSError (they became `os.path.exists` and its kin), so "could not look"
    would read as "nothing there", and a `.git` under a folder with mode 000
    would be no work tree at all."""
    try:
        return os.stat(path).st_mode
    except (FileNotFoundError, NotADirectoryError):
        return None


def _work_tree_probe(path: Path) -> tuple[Path | None, OSError | None]:
    """`(tree, unchecked)`: the work tree `git_work_tree_of` returns, and the
    error that stopped the walk when a `.git` could not be looked for.

    A folder that cannot be searched (mode 000, another user's) raises
    PermissionError on the probe, and what is under it cannot be told apart
    from a work tree. So the walk stops there and returns that path as the
    tree — fail closed, for every caller that asks "is this inside one?" —
    with the error, which `refuse_in_work_tree` reports as a folder that
    could not be checked rather than as a checkout."""
    here = Path(path).resolve()
    for folder in (here, *here.parents):
        try:
            if _mode(folder / ".git") is not None:
                return folder, None
        except OSError as error:
            return folder, error
    return None, None


def _git_path_file(path: Path) -> str:
    """What a git metadata file holds (`.git`'s `gitdir: <path>`, the path in
    `commondir`), read the way git reads it: the bytes as they are, with only
    the trailing line ends (`\n`, `\r`) taken off and nothing after a NUL —
    no other whitespace stripped, no line split, so a path that holds a space
    at either end or a Unicode line separator (U+2028) is the path git
    follows. Decoded as the file system's names are
    (`os.fsdecode`), so any byte a folder's name may hold comes back as it
    was."""
    return os.fsdecode(path.read_bytes().rstrip(b"\r\n").split(b"\0", 1)[0])


def git_common_dir(tree: Path, strict: bool = False) -> Path | None:
    """The git directory every work tree of `tree`'s repository shares, resolved,
    or None when `tree` holds no `.git` that names one.

    A main checkout's `.git` directory is it. A linked worktree's `.git` is a
    file, `gitdir: <path>` (relative to the work tree), naming a folder under
    the main `.git/worktrees/`, whose `commondir` file names the shared one
    (relative to that folder). A submodule's `gitdir` has no `commondir`: it
    is a repository of its own, and its own folder is the answer. Both files
    are parsed as git parses them (`_git_path_file`): a `.git` file that does
    not start with `gitdir: ` is no work tree to git, and none here.

    `strict` raises an error other than "not there" (a `.git` that cannot be
    read, a folder that cannot be searched) instead of answering None, for
    the caller that must fail closed (`in_repository`)."""
    marker = Path(tree) / ".git"
    try:
        kind = _mode(marker)
        if kind is not None and stat.S_ISDIR(kind):
            gitdir = marker
        elif kind is not None and stat.S_ISREG(kind):
            held = _git_path_file(marker)
            if not held.startswith("gitdir: ") or held == "gitdir: ":
                return None
            gitdir = Path(tree) / held[len("gitdir: "):]
        else:
            return None
        common = gitdir / "commondir"
        kind = _mode(common)
        if kind is not None and stat.S_ISREG(kind):
            return (gitdir / _git_path_file(common)).resolve()
        return gitdir.resolve()
    except OSError as error:
        if strict and not isinstance(error, (FileNotFoundError, NotADirectoryError)):
            raise
        return None


def _identity(path: Path) -> tuple[int, int] | None:
    """The device and inode `path` names, links followed, or None when nothing
    is there. Any other error (a folder on the way that cannot be searched)
    is raised: `in_repository` cannot tell such a path apart from its own."""
    try:
        found = os.stat(path)
    except (FileNotFoundError, NotADirectoryError, ValueError):
        return None
    return found.st_dev, found.st_ino


def in_repository(path: Path, repository: Path) -> bool:
    """Whether `path` lands in `repository`: inside its tree, or inside ANY work
    tree of the same repository — one whose `.git` leads to the same common
    git directory (`git_common_dir`): a linked worktree of it (`git worktree
    add`), or the main checkout seen from a linked one. Each of those commits
    into, and publishes from, the one repository.

    Told by identity — device and inode — and never by spelling: on a
    case-insensitive file system (macOS's default) `.../Shelf` and
    `.../shelf` are one folder whose strings differ, and a symlinked alias is
    the folder it names. Every folder on the path that exists, from the
    deepest up, is compared with the repository's root, and each that holds a
    `.git` has its common git directory compared with the repository's; a
    folder not created yet is skipped. So a path nested in another repository
    inside such a work tree counts too, and a different repository — another
    clone included, whose common directory is its own — does not.

    It fails closed: a folder on the path that cannot be searched, or a
    `.git` that cannot be read, may hide this repository, so the answer is
    yes — the licence check it serves refuses what it cannot rule out."""
    try:
        real = Path(path).resolve()
        root = _identity(repository)
        tree = git_work_tree_of(Path(repository).resolve())
        common = git_common_dir(tree, strict=True) if tree is not None else None
        ours = _identity(common) if common is not None else None
        for folder in (real, *real.parents):
            here = _identity(folder)
            if here is None:
                continue
            if here == root:
                return True
            if ours is not None and _mode(folder / ".git") is not None:
                theirs = git_common_dir(folder, strict=True)
                if theirs is not None and _identity(theirs) == ours:
                    return True
    except OSError:
        return True
    return False


def work_tree_allowed() -> bool:
    """Whether `AYL_ALLOW_WORK_TREE` is exactly `1`: the raw value, with no
    whitespace stripped, so a padded value is a refusal, not consent."""
    return os.environ.get(ALLOW_WORK_TREE) == "1"


def ayl_home() -> Path:
    """`AYL_HOME`, resolved: the reader's own folder for what is never shared."""
    return Path(config.AYL_HOME).expanduser().resolve()


# Every kind of sink, by the name its caller passes: what is written there, and
# the variable (or flag) that puts that one kind of file somewhere else without
# moving AYL_HOME. A refusal names it first, because it is the smaller change:
# the reader who kept AYL_HOME inside a checkout on purpose usually wants THAT
# file elsewhere, not everything. A kind with no variable of its own is moved
# with AYL_HOME; a backup is moved by naming another destination. The key of a
# folder under AYL_HOME is the first part of its path (`private_dir`).
OVERRIDES = {
    "index": ("the index", "LIBRARY_DB_PATH",
              "; `--db` names another index for one command"),
    "scratch": ("the scratchpads", "ASK_SCRATCH_DIR", ""),
    "chat": ("the web chat's database and sign-in file", "AYL_CHAINLIT_DIR",
             "; `--chat-db` names another chat database for one restore"),
    "backup": ("a backup", None, ""),
    "cards": ("the local cards", None, ""),
    "demo": ("the demo library", None, ""),
    # The demo script's own `--cache-dir`: named on its command line, and moved
    # by naming another, not by AYL_HOME.
    "demo-cache": ("the demo build's cache", None, ""),
    None: ("files that may never be shared", None, ""),
}


# What a line says in place of a path it may not print (`screened`).
HIDDEN = "its path is not shown: it holds the value of a protected setting"


def screened(line: str, instead: str, *paths, kind: str | None = None) -> str:
    """`line`, unless one of the `paths` it prints, or the raw value of a
    setting such a path is made from, holds the value of a protected variable
    (`protected.holds_protected`: one whose name carries KEY, TOKEN, SECRET or
    PASS, found anywhere, at any length); then `instead`, a fixed line that
    names the kind of file and its setting and prints no path.

    The one screen every refusal and override notice of a write sink goes
    through (ADR-032), because a `.env` may interpolate a key into AYL_HOME or
    into the kind's own variable, and the refusal is printed before anything
    else could check it. The settings judged raw are the kind's own variable
    (`OVERRIDES`) and AYL_HOME: the printed path is normalised (`//` and `/./`
    collapsed, a link resolved), and the raw value still holds the whole
    protected value where the path may hold only part of it. Compare-only:
    nothing is returned but one of the caller's two lines. The accepted cost
    is `init_cmd.held_back`'s: a protected value of one to three characters
    hides many lines by chance, and never prints a value."""
    variable = OVERRIDES.get(kind, OVERRIDES[None])[1]
    raw = tuple(os.environ.get(name) or "" for name in (variable, "AYL_HOME") if name)
    return instead if protected.holds_protected((*map(str, paths), *raw)) else line


# What a report line prints in place of a path it may not print (`shown_path`):
# in parentheses, so a command it lands in is a shell syntax error and nothing
# runs, rather than a command over a folder named after this sentence.
NOT_SHOWN = "(path not shown: it holds the value of a protected setting)"


def shown_path(path, kind: str | None = "index") -> str:
    """`path` as a report line prints it — `ayl doctor`'s `index:`, the
    preflight's, `ayl init`'s — or `NOT_SHOWN` when the path, or the raw
    AYL_HOME or the kind's own variable, holds a protected value: the rule of
    `screened`, for a line that keeps the rest of its sentence and names only
    one path. Readable as before whenever no protected value is in it."""
    return screened(str(path), NOT_SHOWN, path, kind=kind)


def shown_quoted(path, kind: str | None = "index") -> str:
    """`shown_path`, shell-quoted for a command the reader copies; `NOT_SHOWN`
    is left unquoted, so the copied command fails to parse instead of running
    over a folder named after it."""
    shown = shown_path(path, kind)
    return NOT_SHOWN if shown == NOT_SHOWN else shlex.quote(shown)


def private_dir(*parts: str) -> Path:
    """A folder under `AYL_HOME`, refused if it lies inside a git work tree.

    Only the path is returned; the caller creates it when it writes."""
    return refuse_in_work_tree(ayl_home().joinpath(*parts), parts[0] if parts else None)


def refusal(path: Path, tree: Path, kind: str | None = None) -> str:
    """The sentence a refused `path` is reported with: which path is inside
    which work tree, why that is refused, and the ways out — the smaller one
    for this kind, AYL_HOME when the path is under it, and the override."""
    what, variable, flag = OVERRIDES.get(kind, OVERRIDES[None])
    given = Path(path)
    real = given.resolve()
    home = ayl_home()
    # Which path is inside the checkout: AYL_HOME itself, or only this path —
    # a symlink planted at `$AYL_HOME/index` pointing into a checkout leaves
    # AYL_HOME where it was, and saying otherwise would send the reader to fix
    # the wrong thing.
    if real.is_relative_to(home) and home.is_relative_to(tree):
        where = f"AYL_HOME resolves to {home}, inside the git work tree {tree}"
    elif given.parts and given.parts[0].startswith("~"):
        # Not the home folder: file operations take a `~` literally.
        where = f"{given}, taken literally as {real}, is inside the git work tree {tree}"
    elif real != given.absolute():
        where = f"{given} resolves to {real}, inside the git work tree {tree}"
    else:
        where = f"{given} is inside the git work tree {tree}"
    under_home = given.absolute().is_relative_to(home) or real.is_relative_to(home)
    if kind == "backup":
        escape = "Name a backup directory outside any repository"
    elif kind == "demo-cache":
        escape = "Name another --cache-dir outside any repository"
    elif variable and under_home:
        escape = (f"Set {variable} to put {what} somewhere else, or set AYL_HOME to a folder "
                  f"outside any repository (the default is ~/AskYourLibrary){flag}")
    elif variable:
        escape = f"Set {variable} to put {what} somewhere else, outside any repository{flag}"
    else:
        escape = ("Set AYL_HOME to a folder outside any repository (the default is "
                  "~/AskYourLibrary)")
    tail = (f"{what} would land in a checkout, where one `git add` commits it, and "
            f"nothing that may never be shared — your books' text, or anything built from it "
            f"— is written there. {escape}. Or set {ALLOW_WORK_TREE}=1 to keep it in a work "
            f"tree on purpose.")
    return screened(f"{where}: {tail}", f"A path inside a git work tree ({HIDDEN}): {tail}",
                    given, real, tree, home, kind=kind)


def unchecked(path: Path, kind: str | None, error: OSError) -> str:
    """The refusal of a path whose way could not be searched for a `.git`
    (`_work_tree_probe`): said as that, not as a checkout, with the kind's
    way out. Through `screened`, like every refusal."""
    what, variable, flag = OVERRIDES.get(kind, OVERRIDES[None])
    reason = error.strerror or type(error).__name__
    escape = (f"set {variable} to put {what} somewhere else{flag}" if variable
              else "name a place outside it")
    tail = (f"could not be checked for a git work tree: a folder on its way cannot be searched "
            f"({reason}): it may be inside a checkout, so {what} will not be written there. "
            f"Make that folder searchable, or {escape}.")
    return screened(f"{path} {tail}", f"A path ({HIDDEN}) {tail}", path, kind=kind)


# The kinds the override has already been announced for in this process.
_announced: set = set()


def _announce(path: Path, tree: Path, kind: str | None) -> None:
    """One line on stderr per process and kind when the override lets a path
    inside a work tree through: said where the write is about to happen, never
    at import, so `--help` and `--version` stay silent."""
    if kind in _announced:
        return
    _announced.add(kind)
    what = OVERRIDES.get(kind, OVERRIDES[None])[0]
    tail = "nothing but you stops a `git add` from committing it."
    print(screened(f"note: {ALLOW_WORK_TREE}=1, so {what} at {path} is used inside the git work "
                   f"tree {tree}: {tail}",
                   f"note: {ALLOW_WORK_TREE}=1, so {what} is used inside a git work tree "
                   f"({HIDDEN}): {tail}", path, tree, kind=kind), file=sys.stderr)


def refuse_in_work_tree(folder: Path, kind: str | None = None) -> Path:
    """`folder` itself, refused (WorkTreeRefusal) when it lies inside a git
    work tree and `AYL_ALLOW_WORK_TREE` is not `1`; `kind` is the key of
    OVERRIDES whose way out the refusal names.

    The one check every write sink calls (ADR-032). Takes the CONCRETE path
    rather than recomputing it from `AYL_HOME`, so a caller that decided its
    path earlier checks the very path it will open. `config.confirm_db_path`
    is that caller: `DB_PATH` was resolved at import, and an `AYL_HOME`
    symlink retargeted since then would otherwise have the check look at one
    folder while the index is written into another.

    A folder on the way that cannot be searched could not be checked, and
    is refused as such whatever the override says (`unchecked`): the
    override is consent to a work tree the reader knows of, and nothing
    under such a folder could be written anyway."""
    tree, error = _work_tree_probe(folder)
    if tree is None:
        return folder
    if error is not None:
        raise WorkTreeRefusal(unchecked(folder, kind, error))
    if not work_tree_allowed():
        raise WorkTreeRefusal(refusal(folder, tree, kind))
    _announce(folder, tree, kind)
    return folder


def scratch_dir() -> Path:
    """`ASK_SCRATCH_DIR` when set, else `$AYL_HOME/scratch` — absolute either
    way, and never `.scratch` in whatever directory the reader typed the
    command in.

    The CLI's default was the relative `.scratch`, right while every command
    was run from the checkout. From anywhere else the first answered question
    dropped a `.scratch/` with retrieved passages in it wherever the terminal
    happened to be. One function for the CLI and for the server `ayl ui`
    starts (`ui.launcher` hands its answer to the child), so the two cannot
    disagree. Read when called: nothing is created and nothing is checked
    here — a command checks it (`refuse_in_work_tree(..., "scratch")`) before
    its first question, and every scratchpad is judged where it lands, when
    it is created and at each append (`create_scratchpad`,
    `append_scratchpad`)."""
    named = os.environ.get("ASK_SCRATCH_DIR", "").strip()
    return Path(named).expanduser().resolve() if named else ayl_home() / "scratch"


# The scratchpads this process created (`create_scratchpad`), by path: the
# device and inode of each file, so an append lands on that file or nowhere,
# whether it is a sink the work-tree rule judges, and a descriptor of the file
# held open until `forget_scratchpad`. A device and inode name one file only
# while it exists: once the last name and descriptor of a file are gone, the
# file system may give its inode number to the next file made (ext4 does), so
# a scratchpad removed and made again at its name could pass for the one this
# process made. The held descriptor keeps the number taken.
_scratchpads: dict[str, tuple[int, int, bool, int]] = {}


def _scratchpad_name(name: str) -> str:
    """`name`, when it is one file name: not empty, not `.` or `..`, with no
    `/`, no `os.sep` or `os.altsep`, and no NUL. A scratchpad is opened by
    its name through a descriptor of the folder that was checked, and
    O_NOFOLLOW guards only the last component: a name holding a separator or
    a `..` would walk out of that folder and truncate whatever it reached
    (`hop/../../repo/pad`). Anything else is a ValueError, raised before any
    folder is created or any file opened; the name is not repeated in it."""
    if (not name or name in (".", "..") or "\0" in name or "/" in name or os.sep in name
            or (os.altsep is not None and os.altsep in name)):
        raise ValueError("a scratchpad's name must be one file name, with no folder, no "
                         "separator and no `..` in it; nothing was created")
    return name


def create_scratchpad(folder: Path, name: str, truncate: bool = False,
                      judged: bool = True) -> Path:
    """The scratchpad of one question, created in `folder` and judged where it
    lands — on every call, because a command judges its scratch folder once,
    before its first question (`ayl ask`), or at its launch (the web chat),
    and the folder can be swapped for a link into a checkout between two
    questions, which every later question's passages would follow.

    The folder is refused inside a git work tree (`refuse_in_work_tree`, kind
    "scratch"), created, opened, and judged again on the path its descriptor
    holds; the file is created through that descriptor and never through a
    link at its name (O_NOFOLLOW), 0600 from the first byte, with O_EXCL. A
    caller that reuses a name it chose (`truncate`) gets the old entry
    removed through the descriptor first and a new file made the same way,
    never the old one truncated: a hard link at the name would truncate the
    file it shares an inode with, a checkout's say. `name`
    is one file name and nothing more (`_scratchpad_name`), refused before
    anything is created: a separator or a `..` in it would reach out of the
    checked folder. Its device and inode are kept, with a descriptor that
    keeps them this file's, so `append_scratchpad` writes to this file only.
    `forget_scratchpad` drops them, and closes it, when the question is over.

    `judged=False` is for the eval harness's results folder alone, whose
    output is out of ADR-032's scope until #209 (`EVAL_RESULTS_DIR`, inside
    the checkout by default): the work-tree check is left out, for the file
    and its appends, as it was before this check existed; everything else
    stays. #209 removes it."""
    name = _scratchpad_name(name)
    folder = Path(folder)
    if judged:
        refuse_in_work_tree(folder, "scratch")
    folder.mkdir(parents=True, exist_ok=True)
    directory = os.open(folder, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        if judged:
            refuse_in_work_tree(_held_path(directory) or folder, "scratch")
        if truncate:
            try:
                os.unlink(name, dir_fd=directory)
            except FileNotFoundError:
                pass
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
        handle = os.open(name, flags, 0o600, dir_fd=directory)
        try:
            made = os.fstat(handle)
        except BaseException:
            os.close(handle)
            raise
    finally:
        os.close(directory)
    path = folder / name
    forget_scratchpad(path)
    _scratchpads[str(path)] = (made.st_dev, made.st_ino, judged, handle)
    return path


def forget_scratchpad(path: Path) -> None:
    """Drop what `create_scratchpad` kept about `path`, and close the
    descriptor it held: its question is over."""
    known = _scratchpads.pop(str(path), None)
    if known is not None:
        try:
            os.close(known[3])
        except OSError:
            pass


def append_scratchpad(path: str | Path, text: str) -> None:
    """Append `text` to a scratchpad, judged at each write where it lands:
    opened through no link at its name (O_NOFOLLOW), never created in place of
    a file that went, written only when it is the very file
    `create_scratchpad` made (its device and inode), and refused when the
    path its descriptor holds is inside a git work tree (`refuse_in_work_tree`,
    override and all) — unless it was created as no sink (`judged=False`). A
    scratch folder swapped for a link into a checkout in the middle of a
    question leaves the rest of its passages nowhere rather than there; the
    caller (`nodes._best_effort`) says so once and the run goes on.

    A path no question of this process created — a node called on its own,
    as the unit tests call them — has no file to hold to: it is created on
    its first append, through no link, and judged. A judged scratchpad with
    another name too (`st_nlink > 1`, a hard link) is refused: appending
    would write into whatever file shares its inode."""
    path = Path(path)
    _scratchpad_name(path.name)
    known = _scratchpads.get(str(path))
    judged = known is None or known[2]
    if known is None:
        refuse_in_work_tree(path.parent, "scratch")
    flags = (os.O_WRONLY | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0)
             | (0 if known is not None else os.O_CREAT))
    handle = os.open(path, flags, 0o600)
    try:
        opened = os.fstat(handle)
        if known is not None and (opened.st_dev, opened.st_ino) != known[:2]:
            tail = "is no longer the scratchpad this question created; nothing was written"
            raise OSError(screened(f"{path} {tail}", f"A scratchpad ({HIDDEN}) {tail}", path,
                                   kind="scratch"))
        if judged and opened.st_nlink > 1:
            tail = "has another name too (a hard link to a file elsewhere); nothing was written"
            raise OSError(screened(f"{path} {tail}", f"A scratchpad ({HIDDEN}) {tail}", path,
                                   kind="scratch"))
        if judged:
            refuse_in_work_tree(_held_path(handle) or path, "scratch")
        with os.fdopen(handle, "a", encoding="utf-8", errors="replace") as out:
            handle = None
            out.write(text)
    finally:
        if handle is not None:
            os.close(handle)


def private_file(path: Path, kind: str | None = None) -> Path:
    """A file about to be written under `AYL_HOME`, refused when it is a symlink
    or when its resolved target lies inside a git work tree. `write_text`
    follows a symlink, so the folder's check alone does not cover the file.

    The symlink refusal stands whatever `AYL_ALLOW_WORK_TREE` says: the
    override is consent to a work tree the reader chose, not to a link that
    sends the write somewhere nobody named. The work-tree half is
    `refuse_in_work_tree`, override and all."""
    path = Path(path)
    if path.is_symlink():
        tail = ("is a symlink: a file that may never be shared is not written through a link, "
                "which could point into a checkout")
        raise RuntimeError(screened(f"{path} {tail}", f"A file of "
                                    f"{OVERRIDES.get(kind, OVERRIDES[None])[0]} ({HIDDEN}) {tail}",
                                    path, kind=kind))
    return refuse_in_work_tree(path, kind)


# Called between the temporary file being written and the rename that puts it
# in place — the window a swapped directory would use. None in real runs; the
# tests set it to simulate the swap.
_before_replace = None


def _held_path(directory: int) -> Path | None:
    """The path the folder descriptor `directory` holds now, as the kernel
    names it (`F_GETPATH` on macOS, `/proc/self/fd` on Linux), or None where
    neither exists. What `write_private` writes into is the descriptor, so a
    rule about WHERE the file may land is judged on this, not on a path
    string resolved a moment earlier."""
    try:
        import fcntl
        if hasattr(fcntl, "F_GETPATH"):
            raw = fcntl.fcntl(directory, fcntl.F_GETPATH, bytes(1024))
            return Path(os.fsdecode(raw.split(b"\0", 1)[0]))
    except OSError:
        return None
    proc = Path(f"/proc/self/fd/{directory}")
    try:
        return Path(os.readlink(proc))
    except OSError:
        return None


def _lands_under(root: Path, folder: Path, directory: int | None) -> bool:
    """Whether a file written into `folder` (and, once it is open, into the
    descriptor `directory`) lands in the repository `root`: under it, or in
    any other work tree of it (`in_repository`)."""
    held = _held_path(directory) if directory is not None else None
    return any(in_repository(where, root) for where in (folder, held) if where)


def write_private(path: Path, text: str | bytes | Iterable[bytes], kind: str | None = None,
                  forbid_under: Path | None = None, *, replace_link: bool = False,
                  also_remove: Iterable[str] = ()) -> Path:
    """Write `text` to `path` under `AYL_HOME` without ever writing through
    what is already there. `text` is a string (written as UTF-8), bytes, or
    an iterable of byte blocks (a download streamed to the file).

    A fresh file is created in the validated folder (O_CREAT|O_EXCL|O_NOFOLLOW,
    through a descriptor of that folder), written, fsynced, and renamed over the
    name. A rename replaces the NAME and never modifies the old inode, so a
    hard link planted at `path` that shares its inode with a tracked file in a
    checkout is left pointing at an untouched file, and a symlink is replaced
    rather than followed. Right before the rename the folder is checked again:
    if its path no longer resolves to the folder that was validated, or that
    folder now lies inside a git work tree (and the override is not set), the
    write is refused and the temporary file removed.

    `forbid_under` is a repository this file may never land in, whatever
    `AYL_ALLOW_WORK_TREE` says: its tree, and any other work tree of the same
    repository (`in_repository`) — the engineer's shelf passes its own
    checkout, the licence boundary of a NoDerivatives card. It is judged on
    the folder that is opened and on the path its descriptor holds, before the
    first byte and again right before the rename, so a link retargeted after a
    caller's own check cannot carry the file there.

    `replace_link` is for a file whose name may be a link the caller replaces
    on purpose (a restored chat database): the link is not refused, and the
    rename replaces it, never following it; where it points is still judged.
    `also_remove` names files of the same folder removed through its
    descriptor once the file is in place (a replaced database's journal).
    Neither changes where anything is written."""
    path = Path(path)
    path = refuse_in_work_tree(path, kind) if replace_link else private_file(path, kind)
    folder = refuse_in_work_tree(path.parent.resolve(), kind)

    def forbidden(directory: int | None) -> bool:
        return forbid_under is not None and _lands_under(forbid_under, folder, directory)

    what = OVERRIDES.get(kind, OVERRIDES[None])[0]
    tail = f"where it is never written, whatever {ALLOW_WORK_TREE} says. Nothing was written."
    refusal_text = screened(f"{path} would land inside {forbid_under}, {tail}",
                            f"A file of {what} would land inside a folder it may never be "
                            f"written in ({HIDDEN}), {tail}", path, forbid_under, kind=kind)
    if forbidden(None):
        raise RuntimeError(refusal_text)
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    directory = os.open(folder, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | nofollow)
    temporary = f".{path.name}.{secrets.token_hex(8)}.tmp"
    try:
        # The folder actually opened, judged before anything is made in it: a
        # folder on the path swapped for a link between the check above and
        # the open lands the descriptor elsewhere (`create_scratchpad` does
        # the same).
        refuse_in_work_tree(_held_path(directory) or folder, kind)
        if forbidden(directory):
            raise RuntimeError(refusal_text)
        handle = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | nofollow, 0o600,
                         dir_fd=directory)
        try:
            with os.fdopen(handle, "wb") as out:
                handle = None
                if isinstance(text, str):
                    out.write(text.encode("utf-8"))
                elif isinstance(text, (bytes, bytearray)):
                    out.write(text)
                else:
                    for block in text:
                        out.write(block)
                out.flush()
                os.fsync(out.fileno())
        finally:
            if handle is not None:
                os.close(handle)
        if _before_replace is not None:
            _before_replace(path)
        held, named = os.fstat(directory), None
        try:
            named = os.stat(path.parent)
        except OSError:
            pass
        moved = (named is None or (held.st_dev, held.st_ino) != (named.st_dev, named.st_ino)
                 or path.parent.resolve() != folder)
        # The same rule as the first check, override included: a folder that
        # moved is refused whatever the override says, a work tree only without it.
        if moved or (git_work_tree_of(folder) is not None and not work_tree_allowed()):
            os.unlink(temporary, dir_fd=directory)
            tail = ("it no longer resolves to the folder that was checked, or that folder is "
                    "now inside a git work tree. Nothing was written.")
            raise RuntimeError(screened(
                f"{path.parent} changed while {path.name} was being written: {tail}",
                f"The folder of a file of {what} changed while it was being written ({HIDDEN}): "
                f"{tail}", path, kind=kind))
        if forbidden(directory):
            os.unlink(temporary, dir_fd=directory)
            raise RuntimeError(refusal_text)
        os.replace(temporary, path.name, src_dir_fd=directory, dst_dir_fd=directory)
        for name in also_remove:
            try:
                os.unlink(name, dir_fd=directory)
            except FileNotFoundError:
                pass
    except BaseException:
        try:
            os.unlink(temporary, dir_fd=directory)
        except FileNotFoundError:
            pass
        raise
    finally:
        os.close(directory)
    return path
