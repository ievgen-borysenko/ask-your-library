"""The work-tree boundary (#200, ADR-032): every place the reader's text is kept
is refused inside a git work tree when a command starts to use it, whatever
chose the place, and `AYL_ALLOW_WORK_TREE=1` is the one override.

One table of data locations, each used the way a reader uses it, runs through
the same questions: refused in every shape of work tree with nothing changed
there, let through by the override, used in silence outside. The rest are the
cases one location has and the others do not. The web chat started without
`ayl ui`, and its starters, are in tests/test_ui.py.

Every folder name carries MARK, so a refusal that printed a path would show it.
"""
import errno
import os
import re
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path
from types import SimpleNamespace

import lancedb
import pytest

from ask_your_library import ayl, cli, config, home, init_cmd, preflight
from ask_your_library.hints import command
from ask_your_library.ingest import add_folder
from ask_your_library.ingest.backup import BackupError, backup, restore
from ask_your_library.runner import RunResult
from ask_your_library.ui import launcher
from conftest import REPO, SCRUBBED, run_fresh
from test_add_folder import PARA, FakeEmbedder, write
from test_ayl_init import STARTER, demo_library, init, machine  # noqa: F401
from test_backup import chat_db, chat_rows
from test_ingest_demo_ledger import demo
from test_tech_shelf import shelf

OVERRIDE = "AYL_ALLOW_WORK_TREE"
MARK = "m4rk"
INSIDE = "inside a git work tree"


@pytest.fixture(scope="module")
def library(tmp_path_factory):
    """A book folder, its index, a chat database and a backup of both, in no
    work tree. Copied by the tests that need one somewhere else."""
    root = tmp_path_factory.mktemp("library")
    write(root / "books", "The Green Ledger - A. Keeper.txt", PARA * 4)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(add_folder, "get_embedder", lambda backend: FakeEmbedder())
        add_folder.add_books(add_folder.read_folder(root / "books"), "ollama", root / "db",
                             root / "books")
    return SimpleNamespace(books=root / "books", db=root / "db",
                           copy=backup(root / "db", root / "backups", chat_db=chat_db(root)))


@pytest.fixture
def reader(tmp_path, monkeypatch, library):
    """One process of a reader's: its settings, and what a location needs."""
    monkeypatch.setattr(home, "_announced", set())
    monkeypatch.setattr(add_folder, "get_embedder", lambda backend: FakeEmbedder())
    monkeypatch.setattr(launcher, "REPO_ROOT", "")
    monkeypatch.setattr(launcher, "start", lambda *args: 0)

    def index(path, clause):
        """What config would have decided at import."""
        for module in (config, preflight, add_folder):
            monkeypatch.setattr(module, "DB_PATH", path)
        monkeypatch.setattr(config, "DB_CHOICE", config.DbPathChoice(path, clause, "chosen"))
        monkeypatch.setattr(config, "_db_confirmed", False)
    return SimpleNamespace(set=monkeypatch.setattr, env=monkeypatch.setenv,
                           unset=monkeypatch.delenv, index=index, lib=library,
                           out=tmp_path / "outside")


# --- the table: each location used at `at`; what a refusal says of it is in LOCATIONS ---

def index_named(r, at):
    r.index(at / "index", 1)
    return ayl.main(["add", str(r.lib.books)])


def index_at_the_old_default(r, at):
    r.index(at / "data" / "lancedb", 2)
    return ayl.main(["add", str(r.lib.books)])


def index_by_default(r, at):
    r.index(at / "index", 3)
    return ayl.main(["add", str(r.lib.books)])


def index_by_option(r, at):
    return ayl.main(["add", str(r.lib.books), "--db", str(at / "index")])


def scratchpads(r, at):
    r.env("ASK_SCRATCH_DIR", str(at / "pads"))
    r.set(cli, "SCRATCH_DIR", home.scratch_dir())
    r.set(cli, "check_environment", lambda: preflight.PreflightResult([]))
    r.set(cli, "build_graph", lambda: None)

    def run_question(graph, question, history, scratch_dir, **_):
        write(scratch_dir, "run.md", "a retrieved passage")
        return RunResult(question=question, answer="answered")
    r.set(cli, "run_question", run_question)
    return ayl.main(["ask", "a question"])


def web_chat(r, at):
    r.env("AYL_CHAINLIT_DIR", str(at / "ui" / ".chainlit"))
    r.set(launcher, "start", lambda *_: shutil.copy(r.lib.copy / "chat.db",
                                                    launcher.chainlit_dir() / "chat.db") and 0)
    return ayl.main(["ui"])


def web_chat_scratchpads(r, at):
    r.env("AYL_CHAINLIT_DIR", str(r.out / ".chainlit"))
    r.env("ASK_SCRATCH_DIR", str(at / "pads"))
    return ayl.main(["ui"]) or write(launcher.scratch_dir(), "run.md", "a passage") and 0


def backup_destination(r, at):
    return ayl.main(["backup", str(at / "copies"), "--db", str(r.lib.db)])


def restored_index(r, at):
    return ayl.main(["restore", str(r.lib.copy), "--db", str(at / "index"),
                     "--chat-db", str(r.out / "chat.db")])


def restored_chat_db(r, at):
    return ayl.main(["restore", str(r.lib.copy), "--db", str(r.out / "index"),
                     "--chat-db", str(at / "chat.db")])


LOCATIONS = {
    index_named: "LIBRARY_DB_PATH puts the index",
    index_at_the_old_default: "the old default data/lancedb puts the index",
    index_by_default: "AYL_HOME puts the index",
    index_by_option: "--db puts the index",
    scratchpads: "ASK_SCRATCH_DIR puts the scratchpads",
    web_chat: "AYL_CHAINLIT_DIR puts the chat database",
    web_chat_scratchpads: "ASK_SCRATCH_DIR puts the scratchpads",
    backup_destination: "the backup directory given puts the backup",
    restored_index: "--db puts the index",
    restored_chat_db: "--chat-db puts the chat database",
}
each_location = pytest.mark.parametrize("use", LOCATIONS, ids=lambda use: use.__name__)


def checkout(where: Path, shape: str = ".git directory") -> tuple[Path, Path]:
    """(the work tree, the folder a setting names to land in it)."""
    tree = where / f"{MARK}-tree"
    (tree / "sub").mkdir(parents=True)
    if shape == "git init":
        subprocess.run(["git", "init", "-q", str(tree)], check=True)
    elif shape == ".git file":
        (tree / ".git").write_text("gitdir: /somewhere/else\n", encoding="utf-8")
    else:
        (tree / ".git").mkdir()
    if shape != "a symlink into it":
        return tree, tree / "sub"
    link = where / f"{MARK}-link"
    link.symlink_to(tree / "sub")
    return tree, link


def files(tree: Path) -> list[str]:
    return sorted(str(p.relative_to(tree)) for p in tree.rglob("*") if ".git" not in p.parts)


def staged(tree: Path) -> list[str]:
    """What `git add -A` takes from the tree."""
    subprocess.run(["git", "-C", str(tree), "add", "-A"], check=True, capture_output=True)
    return subprocess.run(["git", "-C", str(tree), "diff", "--cached", "--name-only"], check=True,
                          capture_output=True, text=True).stdout.split("\n")[:-1]


def status_of(use, reader, at) -> int:
    try:
        return use(reader, at)
    except SystemExit as stopped:
        return stopped.code


def boundary_lines(text: str) -> list[str]:
    return [line for line in text.splitlines() if "git work tree" in line]


@each_location
@pytest.mark.parametrize("shape", [".git directory", ".git file", "a symlink into it"])
def test_a_location_inside_a_work_tree_is_refused(use, shape, reader, tmp_path, capsys):
    tree, at = checkout(tmp_path, shape)
    before = files(tree)
    assert status_of(use, reader, at) == 1
    [refusal] = boundary_lines(capsys.readouterr().err)
    assert f"{LOCATIONS[use]} {INSIDE}" in refusal and f"or set {OVERRIDE}=1" in refusal
    assert MARK not in refusal, "a refusal prints no path"
    assert files(tree) == before, "nothing is created there"


@each_location
def test_git_add_finds_the_reader_s_text_only_with_the_override(use, reader, tmp_path, capsys):
    """Why the rule exists, asked of git itself."""
    tree, at = checkout(tmp_path, "git init")
    assert status_of(use, reader, at) == 1
    assert staged(tree) == []
    capsys.readouterr()
    reader.env(OVERRIDE, "1")
    assert not status_of(use, reader, at)
    assert [name for name in staged(tree) if Path(name).name == "chat.db" or use is not web_chat]
    [note] = boundary_lines(capsys.readouterr().err)
    assert note.startswith(f"note: {LOCATIONS[use]} {INSIDE}") and f"{OVERRIDE}=1 allows it" in note
    assert MARK not in note


@each_location
def test_a_location_outside_a_work_tree_is_used_in_silence(use, reader, tmp_path, capsys):
    assert not status_of(use, reader, tmp_path / MARK)
    assert files(tmp_path / MARK) != []
    assert boundary_lines("".join(capsys.readouterr())) == []


# --- the override, the probe -----------------------------------------------------

@pytest.mark.parametrize("value", ["", " ", " 1", "1 ", "1\n", "0", "01", "true", "yes"])
def test_an_override_other_than_the_raw_1_is_none(value, reader, tmp_path):
    reader.env(OVERRIDE, value)
    with pytest.raises(home.WorkTreeRefusal):
        home.refuse_in_work_tree(checkout(tmp_path)[1], "index")


def test_the_override_is_said_once_per_kind_and_never_at_help(reader, tmp_path, capsys):
    tree, at = checkout(tmp_path)
    reader.env(OVERRIDE, "1")
    for kind in ("index", "index", "scratch", "index", "scratch"):
        assert home.refuse_in_work_tree(at, kind) == at
    assert len(boundary_lines(capsys.readouterr().err)) == 2
    child = run_fresh("from ask_your_library import ayl\nfor verb in ('ask', 'add', 'backup'):\n"
                      "    try: ayl.main([verb, '--help'])\n    except SystemExit: pass\n",
                      AYL_HOME=str(at), AYL_ALLOW_WORK_TREE="1")
    assert "usage: ayl backup" in child.stdout and boundary_lines(child.stderr) == []


@pytest.mark.parametrize("error, verdict", [
    (errno.ENOENT, None), (errno.ENOTDIR, None), (errno.EACCES, "refused"),
    (errno.EPERM, "refused"), (errno.ELOOP, "refused"), (errno.EIO, "refused")])
def test_only_nothing_there_counts_as_no_work_tree(error, verdict, reader, tmp_path):
    """From Python 3.14 `Path.exists` answers False to every OSError, which is
    put in place here: the probe must not take "could not look" for "nothing"."""
    real = os.stat

    def stat(path, *args, **kwargs):
        if Path(os.fspath(path)).name == ".git":
            raise OSError(error, os.strerror(error), path)
        return real(path, *args, **kwargs)
    reader.set(os, "stat", stat)
    reader.set(Path, "exists", lambda self, **_: os.path.exists(self))
    place = tmp_path / MARK
    if verdict is None:
        assert home.refuse_in_work_tree(place, "index") == place
        return
    with pytest.raises(home.WorkTreeRefusal, match="could not be checked") as refused:
        home.refuse_in_work_tree(place, "index")
    assert MARK not in str(refused.value)


# --- outside the override: local cards, config.env ---------------------------------

def test_local_cards_and_config_env_are_refused_whatever_the_override_says(reader, tmp_path):
    tree, at = checkout(tmp_path)
    reader.set(config, "AYL_HOME", at)
    reader.env(OVERRIDE, "1")
    for judged in (shelf.local_cards_dir, home.private_dir):
        with pytest.raises(home.WorkTreeRefusal, match=f"{OVERRIDE} does not apply") as refused:
            judged()
        assert MARK not in str(refused.value)


def test_write_private_refuses_a_work_tree_with_the_override_set(reader, tmp_path):
    """Pinned: the one writer of the local cards and of `config.env` never
    learns of the override."""
    tree, at = checkout(tmp_path)
    reader.env(OVERRIDE, "1")
    with pytest.raises(RuntimeError, match="inside the git work tree"):
        home.write_private(at / "card.md", "a card")
    assert files(tree) == ["sub"]


# --- the index: never opened when refused, a `~`, `ayl init`, the demo script -------

@pytest.fixture
def no_index_opened(monkeypatch):
    monkeypatch.setattr(lancedb, "connect", lambda uri, *a, **k: pytest.fail("index opened"))


@pytest.mark.parametrize("argv", [["books"], ["doctor"], ["doctor", "--db"], ["backup"]])
def test_a_command_that_reads_never_opens_a_refused_index(argv, reader, tmp_path, capsys,
                                                          no_index_opened):
    tree, at = checkout(tmp_path)
    shutil.copytree(reader.lib.db, at / "index")
    reader.index(at / "index", 1)
    reader.set(preflight, "ollama_tags",
               lambda *a: preflight.OllamaTags("no_ollama", frozenset(), None))
    before = files(tree)
    extra = {"doctor": [str(at / "index")] if "--db" in argv else [],
             "backup": [str(reader.out)]}.get(argv[0], [])
    # no Ollama goes before the refusal in a status, as before every other problem
    assert ayl.main([*argv, *extra]) == {"doctor": preflight.EXIT_NO_LOCAL_RUNTIME}.get(argv[0], 1)
    assert preflight.exit_code(preflight.check_environment(index_only=True)) == 1
    captured = capsys.readouterr()
    assert len(boundary_lines(captured.err)) == 1 and MARK not in captured.out + captured.err
    assert files(tree) == before


def test_backup_judges_the_index_it_is_given(reader, tmp_path, no_index_opened):
    """Called without the command line: the lock and an interrupted rebuild
    are writes there."""
    tree, at = checkout(tmp_path)
    shutil.copytree(reader.lib.db, at / "index")
    with pytest.raises(home.WorkTreeRefusal, match="the index path given puts the index"):
        backup(at / "index", reader.out)
    assert not reader.out.exists() and list(at.iterdir()) == [at / "index"]


def test_backup_judges_the_folder_it_writes_not_only_the_one_named(reader, tmp_path):
    tree, _ = checkout(tmp_path / "archive")
    with pytest.raises(home.WorkTreeRefusal, match="the backup directory given"):
        backup(reader.lib.db, tmp_path / "archive", now=tree.name)
    assert files(tree) == ["sub"]


@pytest.mark.parametrize("now", ["", ".", "..", "a/b", "../a", "a/"])
def test_a_backup_s_own_folder_is_one_name(now, reader, tmp_path):
    with pytest.raises(ValueError, match="one folder name"):
        backup(reader.lib.db, tmp_path / "copies", now=now)
    assert not (tmp_path / "copies").exists()


@pytest.mark.parametrize("inside", ["the working directory", "the home folder", "neither"])
def test_a_tilde_in_library_db_path_is_judged_in_both_places_it_names(inside, reader, tmp_path):
    """A `.env` keeps it: file operations take it literally, LanceDB expands it."""
    tree, at = checkout(tmp_path)
    reader.out.mkdir()
    reader.env("HOME", str(at if inside == "the home folder" else reader.out))
    cwd = at if inside == "the working directory" else reader.out
    previous = os.getcwd()
    os.chdir(cwd)
    try:
        reader.index(Path("~/index"), 1)
        if inside == "neither":
            assert config.confirm_db_path() == Path("~/index")
        else:
            with pytest.raises(home.WorkTreeRefusal):
                config.confirm_db_path()
    finally:
        os.chdir(previous)


@pytest.mark.parametrize("dry", [["--dry-run"], []], ids=["dry run", "real run"])
def test_ayl_init_reports_a_refused_demo_cache_in_one_line(dry, reader, machine,  # noqa: F811
                                                           tmp_path, capsys):
    """Only the cache is a link into a checkout; the demo index beside it is not."""
    tree, at = checkout(tmp_path)
    (machine.home / "demo").mkdir(parents=True)
    (machine.home / "demo" / "cache").symlink_to(at)
    assert init("--demo", *dry) == preflight.EXIT_NOT_READY
    assert len(boundary_lines(capsys.readouterr().err)) == 1
    assert machine.builds == [] and files(tree) == ["sub"]


@pytest.mark.parametrize("clause", [1, 2])
@pytest.mark.parametrize("dry", [["--dry-run"], []], ids=["dry run", "real run"])
def test_ayl_init_refuses_the_index_and_never_opens_it(clause, dry, reader, machine,  # noqa: F811
                                                       capsys, no_index_opened):
    """Step 5 says it once, in the status too, and does not open an old index
    to see whether it is a demo library: the configured one, or the clone's own
    found beside one that is outside."""
    old = machine.clone / "data" / "lancedb"
    (old / "transcripts_ollama.lance").mkdir(parents=True)
    (machine.clone / ".git").mkdir()
    reader.index(old if clause == 2 else machine.clone / "index", clause)
    assert init("--no-demo", *dry) == preflight.EXIT_NOT_READY
    captured = capsys.readouterr()
    assert len(boundary_lines(captured.err)) == 1
    # not said twice of one place, and the clone's own index is another one
    assert captured.out.count(home.OLD_DEFAULT["index"]) == (clause == 1)
    assert str(machine.clone) not in captured.out + captured.err
    if not dry:                                         # one fixed step, and no other command
        steps = captured.out.split("Next steps:")[1]
        assert steps.split() == ("resolve the refusal of your index printed in step 5 (it names the "
                                 f"setting and the way out), then run `{command('ayl init')}` "
                                 "again").split()


def test_ayl_init_reads_an_old_index_again_with_the_override(reader, machine,  # noqa: F811
                                                            capsys):
    demo_library(machine.clone / "data" / "lancedb", STARTER)
    (machine.clone / ".git").mkdir()
    init("--no-demo", "--dry-run")
    assert "it holds only the demo corpus" not in capsys.readouterr().out
    reader.env(OVERRIDE, "1")
    init("--no-demo", "--dry-run")
    assert "it holds only the demo corpus" in capsys.readouterr().out


# --- an old default: its notice with commands, or one fixed line -----------------------

@pytest.fixture
def old_defaults(machine, reader):  # noqa: F811
    """A clone with an index and a history at the old defaults, `ayl init` run
    elsewhere; the new defaults are the ones under AYL_HOME."""
    demo_library(machine.clone / "data" / "lancedb", ["meditations"])
    write(machine.clone / ".chainlit", "chat.db", "")
    reader.set(launcher, "REPO_ROOT", str(machine.clone))
    reader.unset("AYL_CHAINLIT_DIR")
    return machine


def refuse(place, old_defaults, tmp_path):
    """`place` inside a checkout, and only it."""
    if place == "the old place":
        (old_defaults.clone / ".git").mkdir()
        return
    tree, at = checkout(tmp_path)
    old_defaults.home.mkdir()
    for folder in ("index", "ui"):
        (old_defaults.home / folder).symlink_to(at)


def holds_no_move(text: str, old_defaults) -> bool:
    return not any(part in text for part in (
        "ayl backup", "ayl restore", "mv ", "LIBRARY_DB_PATH=", "AYL_CHAINLIT_DIR=", MARK,
        str(old_defaults.clone), str(old_defaults.home / "ui")))


@pytest.mark.parametrize("place", ["the old place", "the new default"])
def test_ayl_init_says_a_refused_old_default_in_one_fixed_line(place, old_defaults, tmp_path,
                                                               capsys):
    refuse(place, old_defaults, tmp_path)
    init("--demo")
    captured = capsys.readouterr()
    for kind in ("index", "chat"):
        assert captured.out.count(home.OLD_DEFAULT[kind]) == 1
    assert holds_no_move(captured.out + captured.err, old_defaults)
    assert "demo library: NOT built" in captured.out and old_defaults.builds == []


def typed_in(clone: Path, verb: str, **env) -> subprocess.CompletedProcess:
    """`ayl <verb>` in the clone, where the old default is what it reads, and no Ollama."""
    return run_fresh(f"import sys\nfrom ask_your_library import ayl\nsys.exit(ayl.main([{verb!r}]))",
                     cwd=clone, check=False, OLLAMA_URL="http://127.0.0.1:1", **env)


def test_a_command_over_a_refused_old_index_prints_its_refusal_alone(old_defaults, tmp_path):
    refuse("the old place", old_defaults, tmp_path)
    child = typed_in(old_defaults.clone, "doctor", AYL_HOME=str(old_defaults.home))
    [line] = boundary_lines(child.stderr)
    assert child.returncode and "the old default data/lancedb puts the index" in line
    assert holds_no_move(child.stdout + child.stderr, old_defaults)


def test_a_command_with_only_the_new_default_refused_prints_one_fixed_line(old_defaults, tmp_path):
    refuse("the new default", old_defaults, tmp_path)
    child = typed_in(old_defaults.clone, "books", AYL_HOME=str(old_defaults.home))
    assert child.returncode == 0 and "Meditations" in child.stdout
    assert child.stderr.splitlines() == [home.OLD_DEFAULT["index"]]
    assert holds_no_move(child.stdout, old_defaults)


@pytest.mark.parametrize("places", [["the old place", "the new default"], []],
                         ids=["with the override", "outside any repository"])
def test_an_allowed_old_default_gets_its_notice_whole(places, reader, old_defaults, tmp_path,
                                                      capsys):
    for place in places:
        refuse(place, old_defaults, tmp_path)
        reader.env(OVERRIDE, "1")
    old = old_defaults.clone / "data" / "lancedb"
    index = config.legacy_db_notice(config.DbPathChoice(old, 2, "old"))
    chat = launcher.legacy_chat_db_notice(old_defaults.clone / ".chainlit" / "chat.db")
    assert f"To move it: `{command('ayl backup <dir>')}`, then `" in index
    assert OVERRIDE not in index + chat
    init("--no-demo")
    out = capsys.readouterr().out
    assert index.removeprefix("note: ") in out and chat in out
    assert not any(line in out for line in home.OLD_DEFAULT.values())
    child = typed_in(old_defaults.clone, "books", AYL_HOME=str(old_defaults.home),
                     **{OVERRIDE: "1" if places else ""})
    assert child.returncode == 0 and index in child.stderr.splitlines()


def test_a_fixed_line_holds_no_path_and_no_command():
    for line in home.OLD_DEFAULT.values():
        assert "docs/upgrading.md" in line and f"{OVERRIDE}=1" in line
        assert not re.search(r"`|\buv run\b|\bayl \w|\bmv\b|(^|\s)[/~]", line)


def page_blocks(heading: str) -> list[str]:
    """The shell blocks under one heading of the upgrading page, as it gives them."""
    page = (REPO / "docs" / "upgrading.md").read_text(encoding="utf-8")
    section = re.split(r"(?m)^#{2,3} ", page.split(f"\n### {heading}\n", 1)[1])[0]
    return [textwrap.dedent(block)
            for block in re.findall(r"(?ms)^ *```bash\n(.*?)^ *```$", section)]


def test_the_move_on_the_upgrading_page_works_as_written(tmp_path, library):
    """Its commands, typed in a clone whose settings name other places: the
    book and the history reach the new defaults and the clone gains nothing."""
    copy, restore_it, check, clear_away = blocks = page_blocks("Move an index and the chat history")
    assert "#" not in "".join(blocks), "an interactive zsh has no comments"
    assert [("TIMESTAMP" in block, OVERRIDE in block, "mv " in block) for block in blocks] == [
        (False, True, False), (True, False, False), (False, False, False), (False, False, True)]

    clone, reader_home, bin_dir = tmp_path / "clone", tmp_path / "reader", tmp_path / "bin"
    subprocess.run(["git", "init", "-q", str(clone)], check=True)
    shutil.copy(REPO / "pyproject.toml", clone)
    shutil.copytree(REPO / "src", clone / "src", ignore=shutil.ignore_patterns("__pycache__"))
    demo_library(clone / "data" / "lancedb", ["meditations"])
    write(clone / "data", ".ayl-ingest-lancedb.lock", "")       # what building it there left
    (clone / ".chainlit").mkdir()
    shutil.copy(library.copy / "chat.db", clone / ".chainlit")
    write(clone, ".env", f"LIBRARY_DB_PATH={tmp_path / 'other'}\nAYL_CHAINLIT_DIR={tmp_path}\n")
    reader_home.mkdir()
    # `uv run` is all the page needs of uv: what follows it, from this environment
    write(bin_dir, "uv", '#!/bin/sh\n[ "$1" = run ] || exit 64\nshift\nexec "$@"\n').chmod(0o755)
    write(bin_dir, "ayl", f'#!/bin/sh\nexec "{sys.executable}" -c "import sys; from '
                          'ask_your_library.ayl import main; sys.exit(main())" "$@"\n').chmod(0o755)
    env = {name: value for name, value in os.environ.items() if name not in SCRUBBED}
    env |= {"HOME": str(reader_home), "PYTHONPATH": str(clone / "src"),
            "PYTHONDONTWRITEBYTECODE": "1", "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"}

    def typed(block: str) -> str:
        done = subprocess.run(["bash", "-ec", block], cwd=clone, env=env, capture_output=True,
                              text=True)
        assert done.returncode == 0, done.stdout + done.stderr
        return done.stdout
    before = files(clone)
    folder = re.search(r"(?m)^backup written to (.+)$", typed(copy)).group(1)
    typed(restore_it.replace("TIMESTAMP", Path(folder).name))
    assert "Meditations" in (shown := typed(check)) and "chat.db" in shown
    assert files(clone) == before, "nothing is written in the clone"
    typed(clear_away)
    (clone / ".env").unlink()                                   # the page's last step
    assert "Meditations" in typed("uv run ayl books")
    assert set(files(clone)) < set(before)
    new = reader_home / "AskYourLibrary"
    assert chat_rows(new / "ui" / ".chainlit" / "chat.db") == chat_rows(library.copy / "chat.db")
    assert (new / "index").is_dir() and home.git_work_tree_of(new / "index") is None


def test_the_demo_library_under_ayl_home_follows_the_rule(reader, tmp_path):
    reader.set(config, "AYL_HOME", checkout(tmp_path)[1])
    for place in (init_cmd.demo_path, init_cmd.demo_cache):
        with pytest.raises(home.WorkTreeRefusal, match="AYL_HOME puts the demo library"):
            place()
    reader.env(OVERRIDE, "1")
    assert init_cmd.demo_path().name == "index" and init_cmd.demo_cache().name == "cache"


def test_a_demo_stage_is_refused_only_over_an_index_it_opens(reader, tmp_path):
    for name in ("RAW_DIR", "PREPARED_DIR", "WRITE_TOC", "VERIFY_CHECKSUMS"):
        reader.set(demo, name, getattr(demo, name))         # `main` rebinds them
    reader.index(checkout(tmp_path)[1] / "index", 1)
    demo.main(["--stage", "prepare-canaries", "--cache-dir", str(reader.out)])
    assert len(list((reader.out / "prepared").iterdir())) == 2
    for stage in ("all", "ingest", "cards", "stamp-meta"):
        with pytest.raises(SystemExit, match=INSIDE):
            demo.main(["--stage", stage, "--cache-dir", str(reader.out)])


def test_the_shelf_script_refuses_the_local_cards_in_one_line(tmp_path):
    """The folder, and one card in it that is a link; a stage that needs no
    configuration still reads none."""
    def run(*args, **env):
        return subprocess.run([sys.executable, shelf.__file__, *args], capture_output=True,
                              text=True, env={**os.environ, OVERRIDE: "1", **env})
    restamp = ("--stage", "restamp-cards", "--work", "sre-book")
    tree, at = checkout(tmp_path)
    done = run(*restamp, AYL_HOME=str(at))
    assert done.returncode == 1 and len(done.stderr.splitlines()) == 1
    assert f"AYL_HOME puts the local cards {INSIDE}" in done.stderr and MARK not in done.stderr
    cards = tmp_path / "home" / "cards" / "tech"
    cards.mkdir(parents=True)
    (cards / "sre-book.md").symlink_to(write(tree, "card.md", "---\nid: sre-book\n---\n"))
    done = run(*restamp, AYL_HOME=str(tmp_path / "home"))
    assert done.returncode == 1 and "Traceback" not in done.stderr
    assert "is a symlink" in done.stderr
    assert run("--help", LLM_BACKEND="bogus").returncode == 0


# --- the chat database, a restore ----------------------------------------------------

def test_a_chat_db_that_is_a_link_into_a_work_tree_is_refused(reader, tmp_path):
    """The folder is outside; SQLite would follow the file."""
    tree, at = checkout(tmp_path)
    write(reader.out, "placeholder", "")
    (reader.out / "chat.db").symlink_to(at / "history.db")
    reader.env("AYL_CHAINLIT_DIR", str(reader.out))
    with pytest.raises(home.WorkTreeRefusal, match="the chat database"):
        launcher.refuse_work_tree()


@pytest.mark.parametrize("setting", ["AYL_CHAINLIT_DIR", "ASK_SCRATCH_DIR"])
def test_a_link_loop_is_refused_without_its_path(setting, reader, tmp_path):
    loop = tmp_path / MARK
    loop.symlink_to(loop)
    reader.env("AYL_CHAINLIT_DIR", str(reader.out))
    reader.env(setting, str(loop))
    with pytest.raises(home.WorkTreeRefusal, match=f"{setting} .*could not be checked") as refused:
        launcher.refuse_work_tree()
    assert MARK not in str(refused.value)
    for use in (lambda: backup(reader.lib.db, loop), lambda: restore(reader.lib.copy, loop)):
        with pytest.raises(home.WorkTreeRefusal, match="could not be checked") as refused:
            use()
        assert MARK not in str(refused.value)
    child = run_fresh("from ask_your_library import config, home\ntry: config.confirm_db_path()\n"
                      "except home.WorkTreeRefusal as error: print(error)\n", AYL_HOME=str(loop))
    assert "AYL_HOME puts the index in a folder that could not be checked" in child.stdout
    assert MARK not in child.stdout + child.stderr
    child = run_fresh("import sys\nfrom ask_your_library import ayl\nsys.exit(ayl.main(['doctor']))",
                      check=False, AYL_HOME=str(loop), OLLAMA_URL="http://127.0.0.1:1")
    assert "AYL_HOME puts the index in a folder that could not be checked" in child.stderr
    assert child.returncode and MARK not in child.stdout + child.stderr


def test_the_old_chat_db_of_a_checkout_is_refused_by_its_name(reader, tmp_path):
    tree, at = checkout(tmp_path)
    write(tree / ".chainlit", "chat.db", "")
    reader.set(launcher, "REPO_ROOT", str(tree))
    reader.unset("AYL_CHAINLIT_DIR")
    with pytest.raises(home.WorkTreeRefusal, match="the old default .chainlit/chat.db puts"):
        launcher.refuse_work_tree()


def test_a_restore_onto_a_dangling_link_stages_nothing_beside_it(reader, tmp_path):
    """The link's target is outside (an unmounted disk); the copy would be
    staged beside the link, in the checkout."""
    tree, at = checkout(tmp_path)
    (at / "index").symlink_to(tmp_path / "unmounted" / "index")
    before = files(tree)
    with pytest.raises(home.WorkTreeRefusal):
        restore(reader.lib.copy, at / "index")
    reader.env(OVERRIDE, "1")
    with pytest.raises(BackupError, match="a link whose target does not exist") as refused:
        restore(reader.lib.copy, at / "index")
    assert MARK not in str(refused.value)
    assert files(tree) == before and not (tmp_path / "unmounted").exists()


def test_a_restore_judges_the_chat_db_only_when_it_writes_it(reader, tmp_path):
    """Without --force an existing chat database is left alone, and must not
    stop the index from coming back; with it, nothing moves."""
    tree, at = checkout(tmp_path)
    kept = shutil.copy(chat_db(tmp_path, rows=["kept"]), at / "chat.db")
    report = restore(reader.lib.copy, reader.out / "index", chat_db=Path(kept))
    assert any("chat database NOT restored" in line for line in report)
    before = files(reader.out)
    with pytest.raises(home.WorkTreeRefusal, match="--chat-db puts the chat database"):
        restore(reader.lib.copy, reader.out / "index", chat_db=Path(kept), force=True)
    assert chat_rows(kept) == ["kept"] and files(reader.out) == before
