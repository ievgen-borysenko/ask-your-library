"""The reader's own folder, `AYL_HOME`, and the one rule that guards every
place this machine keeps the reader's text.

`AYL_HOME` (default `~/AskYourLibrary`) is where everything this machine builds
for the reader has its default (ADR-026): the index (`$AYL_HOME/index`, decided
in `config.resolve_db_path`), the scratchpads (`scratch_dir` below), the web
chat's app root and chat database (`$AYL_HOME/ui`, `ui.launcher`) and the local
cards (`$AYL_HOME/cards/tech`).

Some of those files may be built on the reader's machine for the reader and
never shared: a model-written card of a work whose licence withholds sharing an
adaptation (CC BY-NC-ND 4.0 section 2(a)(1)(B)), and an index, which holds the
full text of the books it was built from — the reader's own among them, and
later the private shelf's. Those never go in a folder inside a repository: a
line in `.gitignore` is a convention a `git add -f` walks through, and a folder
that is not in the tree cannot be committed by anyone.

So the rule is a check, and it follows the content, not the setting (ADR-032):
`refuse_in_work_tree` refuses a place that resolves inside a git work tree, this
repository's or any other, whatever chose it: a default under `AYL_HOME`, a
variable, or an option. Each data location is judged once, when a command
starts to use it: the index, the scratchpads, the chat database, a backup and
what a restore writes. `AYL_ALLOW_WORK_TREE=1` lets a place through for a reader
who wants a work tree on purpose. It does not reach the local cards (a licensor's
terms, not the reader's to waive) or `config.env` (it can hold a key); those two
go through `private_dir`, and through `private_file` and `write_private` for the
file itself, so a symlink at its name cannot carry the write into a checkout.

The rule guards against an accident: a setting that lands in a checkout, then
`git add`. The same user swapping files between the check and the write is out
of its scope.

What is detected is a `.git` directory or file in the path or above it. A
bare-repository setup whose work tree is elsewhere — dotfiles kept with
`git --git-dir=~/.dotfiles --work-tree=~` — leaves no `.git` in the home
directory and is NOT detected: with one, point AYL_HOME at a folder that setup
does not track.
"""
import os
import secrets
import sys
from pathlib import Path

from ask_your_library import config

ALLOW_WORK_TREE = "AYL_ALLOW_WORK_TREE"

# Each kind of data, by the name its caller passes: what a refusal calls it, and
# the smallest change that moves it. Constants only: a refusal names settings
# and never prints a value.
_MOVE_HOME = "set AYL_HOME to a folder outside any repository"
KINDS = {
    "index": ("the index", "set LIBRARY_DB_PATH (or --db) to an absolute path outside any "
                           "repository (docs/upgrading.md says how to move an index)"),
    "scratch": ("the scratchpads", "set ASK_SCRATCH_DIR to a folder outside any repository"),
    "chat": ("the chat database", "set AYL_CHAINLIT_DIR to a folder (or --chat-db to a file) "
                                  "outside any repository (docs/upgrading.md says how to move "
                                  "the history)"),
    "backup": ("the backup", "name a backup directory outside any repository"),
    "demo": ("the demo library", _MOVE_HOME),
    "cards": ("the local cards", _MOVE_HOME),
    "config.env": ("config.env", _MOVE_HOME),
}
NO_OVERRIDE = ("cards", "config.env")

# Printed of data at its old default when the commands of its notice would be refused.
_OLD_DEFAULT = ("note: {} is at the old default, {}, and that place or the one it would move to is "
                "inside a git repository, or could not be checked for one. docs/upgrading.md says "
                "how to move it; AYL_ALLOW_WORK_TREE=1 allows a place inside a repository.")
OLD_DEFAULT = {"index": _OLD_DEFAULT.format("an index", "data/lancedb"),
               "chat": _OLD_DEFAULT.format("the web chat's history", ".chainlit/chat.db")}


class WorkTreeRefusal(RuntimeError):
    """A place refused because it is, or may be, inside a git work tree."""


def git_work_tree_of(path: Path) -> Path | None:
    """The git work tree `path` would be inside, or None.

    Resolved first, so a symlink that points into a checkout counts as inside
    it, and walked up from the nearest ancestor that exists, because the folder
    being checked is usually about to be created. A `.git` directory and a
    `.git` file (a linked worktree, a submodule) both mark a work tree.

    `os.stat` and not `Path.exists`, which from Python 3.14 answers False to
    every OSError: only "nothing there" (ENOENT, ENOTDIR) goes on up, and any
    other error, such as a folder that cannot be searched, is raised."""
    here = Path(path).expanduser().resolve()
    for folder in (here, *here.parents):
        try:
            os.stat(folder / ".git")
        except (FileNotFoundError, NotADirectoryError):
            continue
        return folder
    return None


def work_tree_allowed() -> bool:
    """Whether `AYL_ALLOW_WORK_TREE` is exactly `1`, nothing stripped. Read per
    call, after `config` has applied the `.env` files to the environment."""
    return os.environ.get(ALLOW_WORK_TREE) == "1"


def ayl_home() -> Path:
    """`AYL_HOME`, resolved: the reader's own folder for what is never shared."""
    return config.settled(config.AYL_HOME)


def private_dir(*parts: str) -> Path:
    """A folder under `AYL_HOME`, refused if it lies inside a git work tree:
    `config.env`'s with no parts, else the kind its first part names.

    Only the path is returned; the caller creates it when it writes."""
    return refuse_in_work_tree(ayl_home().joinpath(*parts), parts[0] if parts else "config.env")


_announced: set[str] = set()        # the kinds whose override line this process has printed


def refuse_in_work_tree(path: Path, kind: str, chosen_by: str = "AYL_HOME") -> Path:
    """`path` itself, refused (WorkTreeRefusal) when it lies inside a git work
    tree, or when that cannot be told. `kind` is a key of KINDS; `chosen_by`
    names the setting or option that chose the place.

    Takes the CONCRETE path the caller will open rather than recomputing it
    from the settings. A leading `~` names two places, because file operations
    take it literally and LanceDB expands it: both are judged.

    With `AYL_ALLOW_WORK_TREE=1` the place is let through, except for the kinds
    in NO_OVERRIDE, and stderr says so once per process and kind."""
    what, way_out = KINDS[kind]
    given = Path(path)
    try:
        if not any(git_work_tree_of(reading) for reading in (given.absolute(), given)):
            return path
        where = "inside a git work tree (links followed), one `git add` from a commit"
    except (OSError, RuntimeError):         # RuntimeError: a `~name` or a link loop
        where = "in a folder that could not be checked for a git work tree"
    placed = f"{chosen_by} puts {what} {where}"
    if kind in NO_OVERRIDE:
        raise WorkTreeRefusal(f"{placed}: {way_out} ({ALLOW_WORK_TREE} does not apply to {what}).")
    if not work_tree_allowed():
        raise WorkTreeRefusal(f"{placed}: {way_out}, or set {ALLOW_WORK_TREE}=1 to allow it.")
    if kind not in _announced:
        _announced.add(kind)
        print(f"note: {placed}. {ALLOW_WORK_TREE}=1 allows it; to move it, {way_out}.",
              file=sys.stderr)
    return path


def old_default_notice(kind: str, notice: str, *named: Path) -> str:
    """`notice`, whose commands move data out of an old default, when every place
    it names passes the check as it stands; else the fixed line of `kind`."""
    try:
        for place in () if work_tree_allowed() else named:
            refuse_in_work_tree(place, kind)
    except WorkTreeRefusal:
        return OLD_DEFAULT[kind]
    return notice


def scratch_dir() -> Path:
    """`ASK_SCRATCH_DIR` when set, else `$AYL_HOME/scratch` — absolute either
    way, and never `.scratch` in whatever directory the reader typed the
    command in.

    The CLI's default was the relative `.scratch`, right while every command
    was run from the checkout. From anywhere else the first answered question
    dropped a `.scratch/` with retrieved passages in it wherever the terminal
    happened to be. One function for the CLI and for the server `ayl ui`
    starts (`ui.launcher` hands its answer to the child), so the two cannot
    disagree. Read when called: nothing is created here."""
    named = os.environ.get("ASK_SCRATCH_DIR", "").strip()
    return config.settled(named) if named else ayl_home() / "scratch"


def refuse_scratch_dir(folder: Path) -> Path:
    """The scratchpads' `folder`, judged before the first question is run."""
    named = os.environ.get("ASK_SCRATCH_DIR", "").strip()
    return refuse_in_work_tree(folder, "scratch", "ASK_SCRATCH_DIR" if named else "AYL_HOME")


def private_file(path: Path) -> Path:
    """A file about to be written under `AYL_HOME`, refused when it is a symlink
    or when its resolved target lies inside a git work tree. `write_text`
    follows a symlink, so the folder's check alone does not cover the file."""
    path = Path(path).expanduser()
    if path.is_symlink():
        raise RuntimeError(f"{path} is a symlink: a file that may never be shared is not "
                           f"written through a link, which could point into a checkout")
    tree = git_work_tree_of(path)
    if tree is not None:
        raise RuntimeError(f"{path} resolves inside the git work tree {tree}: files that may "
                           f"never be shared are not written into a checkout")
    return path


# Called between the temporary file being written and the rename that puts it
# in place — the window a swapped directory would use. None in real runs; the
# tests set it to simulate the swap.
_before_replace = None


def write_private(path: Path, text: str) -> Path:
    """Write `text` to `path` under `AYL_HOME` without ever writing through
    what is already there.

    A fresh file is created in the validated folder (O_CREAT|O_EXCL|O_NOFOLLOW,
    through a descriptor of that folder), written, fsynced, and renamed over the
    name. A rename replaces the NAME and never modifies the old inode, so a
    hard link planted at `path` that shares its inode with a tracked file in a
    checkout is left pointing at an untouched file, and a symlink is replaced
    rather than followed. Right before the rename the folder is checked again:
    if its path no longer resolves to the folder that was validated, or that
    folder now lies inside a git work tree, the write is refused and the
    temporary file removed."""
    path = private_file(path)
    folder = path.parent.resolve()
    if git_work_tree_of(folder) is not None:
        raise RuntimeError(f"{folder} resolves inside a git work tree: nothing that may never "
                           f"be shared is written there")
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    directory = os.open(folder, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | nofollow)
    temporary = f".{path.name}.{secrets.token_hex(8)}.tmp"
    try:
        handle = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | nofollow, 0o600,
                         dir_fd=directory)
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as out:
                handle = None
                out.write(text)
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
        if moved or git_work_tree_of(folder) is not None:
            os.unlink(temporary, dir_fd=directory)
            raise RuntimeError(f"{path.parent} changed while {path.name} was being written: "
                               f"it no longer resolves to the folder that was checked, or that "
                               f"folder is now inside a git work tree. Nothing was written.")
        os.replace(temporary, path.name, src_dir_fd=directory, dst_dir_fd=directory)
    except BaseException:
        try:
            os.unlink(temporary, dir_fd=directory)
        except FileNotFoundError:
            pass
        raise
    finally:
        os.close(directory)
    return path
