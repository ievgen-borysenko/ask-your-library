"""The private-data boundary follows the content to every write sink (#200,
ADR-032, amending ADR-026).

Since 0.5.0 an index holds the reader's own books by default, and everything
downstream of it carries their text. So every place this machine writes it is
refused inside a git work tree — whatever decided the path: a default under
AYL_HOME, a variable the reader set, a flag — and `AYL_ALLOW_WORK_TREE=1` is the
one override, the same for every sink. Each sink below is shown twice: refused
inside a work tree, and let through by the override, with the one line that
says so.

A work tree here is a folder with a `.git` directory (what
`home.git_work_tree_of` looks for), or a `.git` FILE (a linked worktree or a
submodule), or a real `git init`. Everything is under tmp_path, which is in no
work tree; nothing is written into this checkout.
"""
import os
import shlex
import subprocess
from pathlib import Path

import pytest

from ask_your_library import ayl, cli, config, home, init_cmd, preflight
from ask_your_library.hints import command
from ask_your_library.ingest import add_folder
from ask_your_library.ingest.backup import BackupError, backup, restore
from ask_your_library.ui import launcher
from conftest import run_fresh
from test_add_folder import PARA, fake_embedder, write  # noqa: F401
from test_backup import built, chat_db, chat_rows  # noqa: F401
from test_ayl_init import STARTER, demo_library, init as run_init, machine  # noqa: F401

OVERRIDE = "AYL_ALLOW_WORK_TREE"
NOTE = f"note: {OVERRIDE}=1, so "


def work_tree(where: Path, marker: str = "dir") -> Path:
    """A folder git would call a work tree: a `.git` directory, or the `.git`
    file a linked worktree or a submodule has."""
    where.mkdir(parents=True, exist_ok=True)
    if marker == "dir":
        (where / ".git").mkdir()
    else:
        (where / ".git").write_text("gitdir: /somewhere/else/.git/worktrees/x\n",
                                    encoding="utf-8")
    return where


@pytest.fixture(autouse=True)
def fresh_announcements(monkeypatch):
    """The override's line is said once per process and kind; each test is a
    process of its own as far as that goes."""
    monkeypatch.setattr(home, "_announced", set())


@pytest.fixture
def allow(monkeypatch):
    """The override, set the way a reader sets it."""
    monkeypatch.setenv(OVERRIDE, "1")


def use_choice(monkeypatch, choice):
    """What config would have decided at import, and a process that has not
    confirmed it yet. Preflight holds its own import-time copy of DB_PATH for
    the existence check; in a real process the two are the same path."""
    monkeypatch.setattr(config, "DB_CHOICE", choice)
    monkeypatch.setattr(config, "DB_PATH", choice.path)
    monkeypatch.setattr(preflight, "DB_PATH", choice.path)
    monkeypatch.setattr(config, "_db_notice_said", False)


# --- the one check and its one override -------------------------------------

@pytest.mark.parametrize("marker", ["dir", "file"])
def test_the_check_refuses_a_git_dir_and_a_linked_worktree_file_and_the_override_passes(
        tmp_path, monkeypatch, capsys, marker):
    repo = work_tree(tmp_path / "repo", marker)
    target = repo / "not" / "yet" / "there"
    with pytest.raises(home.WorkTreeRefusal, match=f"inside the git work tree {repo.resolve()}"):
        home.refuse_in_work_tree(target, "index")
    assert not target.exists()
    monkeypatch.setenv(OVERRIDE, "1")
    assert home.refuse_in_work_tree(target, "index") == target
    assert NOTE in capsys.readouterr().err


def test_a_real_git_repository_is_refused_and_the_override_passes(tmp_path, monkeypatch):
    repo = tmp_path / "real"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    with pytest.raises(home.WorkTreeRefusal):
        home.refuse_in_work_tree(repo / "index", "index")
    monkeypatch.setenv(OVERRIDE, "1")
    assert home.refuse_in_work_tree(repo / "index", "index") == repo / "index"


def test_a_symlink_outside_that_points_into_a_work_tree_is_refused(tmp_path, monkeypatch):
    """Resolved before it is checked: a link from outside that lands in a
    checkout is inside it, and the refusal says what it resolves to."""
    repo = work_tree(tmp_path / "repo")
    (repo / "inside").mkdir()
    link = tmp_path / "outside-looking"
    link.symlink_to(repo / "inside")
    with pytest.raises(home.WorkTreeRefusal) as refused:
        home.refuse_in_work_tree(link, "scratch")
    assert str(refused.value).startswith(
        f"{link} resolves to {(repo / 'inside').resolve()}, inside the git work tree "
        f"{repo.resolve()}")
    monkeypatch.setenv(OVERRIDE, "1")
    assert home.refuse_in_work_tree(link, "scratch") == link


@pytest.mark.parametrize("value", ["true", "yes", "0", "", "   ", "11", "1.0", "on",
                                   " 1", "1 ", "\t1\n", "1\n"])
def test_override_values_other_than_1_do_not_pass(tmp_path, monkeypatch, value):
    """Exactly `1`, the raw value: a value nobody meant as consent — padded
    ones included — is never read as one."""
    repo = work_tree(tmp_path / "repo")
    monkeypatch.setenv(OVERRIDE, value)
    assert not home.work_tree_allowed()
    with pytest.raises(home.WorkTreeRefusal):
        home.refuse_in_work_tree(repo / "index", "index")


def test_the_override_is_exactly_the_raw_value_1(tmp_path, monkeypatch):
    repo = work_tree(tmp_path / "repo")
    monkeypatch.setenv(OVERRIDE, "1")
    assert home.refuse_in_work_tree(repo / "index", "index") == repo / "index"


def test_a_padded_override_does_not_open_an_index_for_ayl_doctor(tmp_path, monkeypatch):
    """The value differs from `1`, so `ayl doctor --db` over an index inside a
    work tree is refused as without it."""
    repo = work_tree(tmp_path / "repo")
    monkeypatch.setenv(OVERRIDE, "1 ")
    problems = preflight.check_environment(index_only=True, db_path=repo / "index")
    assert problems.kinds == ["index_in_checkout"]


ENV_RESOLUTION = ("from ask_your_library import ayl\n"
                  "raise SystemExit(ayl.main(['init', '--print-env-resolution']))")


@pytest.mark.parametrize("line, shown", [
    ("AYL_ALLOW_WORK_TREE=${OPENROUTER_API_KEY}", "ignored: not 1"),
    ("AYL_ALLOW_WORK_TREE=1", "1 (set)")])
def test_the_env_resolution_prints_the_override_s_state_never_its_value(tmp_path, line, shown):
    """A project `.env` may interpolate the override from anything, a key
    included, and the key's own row is masked: the override's row says only
    the state the check reads. The canary is the key's value, and it is in
    neither stream."""
    import secrets
    canary = "cnry" + secrets.token_hex(8)
    (tmp_path / ".env").write_text(f"{line}\n", encoding="utf-8")
    child = run_fresh(ENV_RESOLUTION, cwd=tmp_path, check=False, OPENROUTER_API_KEY=canary)
    assert child.returncode == 0, child.stderr
    assert canary not in child.stdout and canary not in child.stderr
    assert f"  {OVERRIDE}={shown}  [" in child.stdout


def test_the_override_is_read_per_call_not_at_import(tmp_path, monkeypatch):
    repo = work_tree(tmp_path / "repo")
    monkeypatch.setenv(OVERRIDE, "1")
    home.refuse_in_work_tree(repo / "a", "index")
    monkeypatch.delenv(OVERRIDE)
    with pytest.raises(home.WorkTreeRefusal):
        home.refuse_in_work_tree(repo / "a", "index")


def test_every_refusal_names_the_override_and_the_smaller_way_out(tmp_path, monkeypatch):
    repo = work_tree(tmp_path / "repo")
    monkeypatch.setattr(config, "AYL_HOME", repo / "ayl")
    ways = {"index": "Set LIBRARY_DB_PATH to put the index somewhere else, or set AYL_HOME",
            "scratch": "Set ASK_SCRATCH_DIR to put the scratchpads somewhere else, or set "
                       "AYL_HOME",
            "chat": "Set AYL_CHAINLIT_DIR to put the web chat's database",
            "backup": "Name a backup directory outside any repository",
            "cards": "Set AYL_HOME to a folder outside any repository",
            "demo": "Set AYL_HOME to a folder outside any repository",
            None: "Set AYL_HOME to a folder outside any repository"}
    for kind, way in ways.items():
        with pytest.raises(home.WorkTreeRefusal) as refused:
            home.refuse_in_work_tree(repo / "ayl" / "x", kind)
        message = str(refused.value)
        assert way in message, (kind, message)
        assert f"Or set {OVERRIDE}=1" in message, kind
        assert "\n" not in message
    with pytest.raises(home.WorkTreeRefusal) as refused:
        home.refuse_in_work_tree(repo / "ayl" / "index", "index")
    assert "`--db` names another index for one command" in str(refused.value)


def test_the_override_line_is_printed_once_per_kind_and_names_path_tree_and_variable(
        tmp_path, monkeypatch, capsys, allow):
    repo = work_tree(tmp_path / "repo")
    for _ in range(3):
        home.refuse_in_work_tree(repo / "index", "index")
    home.refuse_in_work_tree(repo / "scratch", "scratch")
    home.refuse_in_work_tree(repo / "scratch", "scratch")
    err = capsys.readouterr().err
    assert err.count(NOTE) == 2
    assert err.count("the index at") == 1 and err.count("the scratchpads at") == 1
    assert f"{repo / 'index'}" in err and f"git work tree {repo.resolve()}" in err


def test_nothing_is_said_outside_a_work_tree_even_with_the_override(tmp_path, capsys, allow):
    home.refuse_in_work_tree(tmp_path / "clean" / "index", "index")
    assert capsys.readouterr().err == ""


def test_the_override_comes_through_config_env_like_every_other_setting(tmp_path):
    """The usual precedence (ADR-027): here from `$AYL_HOME/config.env`, read
    in a fresh process whose configured index is inside a work tree."""
    repo = work_tree(tmp_path / "repo")
    ayl_home = tmp_path / "ayl"
    ayl_home.mkdir()
    (ayl_home / "config.env").write_text(f"{OVERRIDE}=1\n", encoding="utf-8")
    child = run_fresh("from ask_your_library import config\nconfig.confirm_db_path()\n"
                      "print('confirmed')",
                      AYL_HOME=str(ayl_home), LIBRARY_DB_PATH=str(repo / "index"))
    assert child.stdout.strip() == "confirmed"
    assert child.stderr.count(NOTE) == 1


@pytest.mark.parametrize("argv", [["--help"], ["--version"], ["ask", "--help"],
                                  ["add", "--help"], ["doctor", "--help"], ["backup", "--help"],
                                  ["restore", "--help"], ["books", "--help"], ["ui", "--help"],
                                  ["init", "--help"]])
def test_the_override_line_is_never_said_at_help_or_import(tmp_path, argv):
    """Nothing is checked at import, so `--help` and `--version` stay silent
    even with every sink inside a work tree and the override set."""
    repo = work_tree(tmp_path / "repo")
    child = run_fresh(f"import sys\nfrom ask_your_library import ayl\nsys.exit(ayl.main({argv!r}))",
                      check=False, cwd=repo, AYL_HOME=str(repo / "ayl"),
                      LIBRARY_DB_PATH=str(repo / "index"), ASK_SCRATCH_DIR=str(repo / "pads"),
                      AYL_CHAINLIT_DIR=str(repo / "chat" / ".chainlit"), **{OVERRIDE: "1"})
    assert child.returncode == 0, child.stderr
    assert child.stdout.strip()
    assert NOTE not in child.stderr + child.stdout
    assert "work tree" not in child.stderr


# --- the index: clause 1 (LIBRARY_DB_PATH) ------------------------------------

def test_index_clause_1_library_db_path_inside_a_work_tree_is_refused(tmp_path, monkeypatch):
    repo = work_tree(tmp_path / "notes")
    use_choice(monkeypatch, config.resolve_db_path(str(repo / "idx"), cwd=tmp_path,
                                                   backend="ollama", home=tmp_path / "ayl"))
    assert config.DB_CHOICE.clause == 1
    with pytest.raises(home.WorkTreeRefusal) as refused:
        config.confirm_db_path()
    message = str(refused.value)
    assert message.startswith(f"{repo / 'idx'} is inside the git work tree {repo.resolve()}")
    assert "Set LIBRARY_DB_PATH to put the index somewhere else, outside any repository" in message
    assert f"Or set {OVERRIDE}=1" in message
    assert not (repo / "idx").exists()


def test_index_clause_1_relative_library_db_path_is_resolved_before_it_is_judged(
        tmp_path, monkeypatch):
    """A relative LIBRARY_DB_PATH is the working directory's, and the working
    directory a developer types in is usually a checkout."""
    repo = work_tree(tmp_path / "checkout")
    monkeypatch.chdir(repo)
    use_choice(monkeypatch, config.resolve_db_path("data/lancedb", cwd=repo, backend="ollama",
                                                   home=tmp_path / "ayl"))
    with pytest.raises(home.WorkTreeRefusal, match="inside the git work tree"):
        config.confirm_db_path()


def test_index_clause_1_passes_with_the_override(tmp_path, monkeypatch, capsys, allow):
    repo = work_tree(tmp_path / "notes")
    use_choice(monkeypatch, config.DbPathChoice(repo / "idx", 1, "named"))
    assert config.confirm_db_path() == repo / "idx"
    assert config.confirm_db_path() == repo / "idx"
    err = capsys.readouterr().err
    assert err.count(NOTE + "the index at") == 1


def test_confirm_db_path_checks_the_work_tree_again_on_every_call(tmp_path, monkeypatch):
    """Only the clause-2 notice is said once per process; the consent is read
    on every call, so an override removed between two calls refuses the
    second, as it does at every other sink."""
    repo = work_tree(tmp_path / "notes")
    use_choice(monkeypatch, config.DbPathChoice(repo / "idx", 1, "named"))
    monkeypatch.setenv(OVERRIDE, "1")
    assert config.confirm_db_path() == repo / "idx"
    monkeypatch.delenv(OVERRIDE)
    with pytest.raises(home.WorkTreeRefusal):
        config.confirm_db_path()


def test_index_clause_1_is_a_preflight_problem_for_a_read_command(tmp_path, monkeypatch):
    """`ayl ask`, `doctor` and `books` only READ the index, and are refused
    by the same rule: the index is already one `git add` from a commit."""
    repo = work_tree(tmp_path / "notes")
    use_choice(monkeypatch, config.DbPathChoice(repo / "idx", 1, "named"))
    problems = preflight.check_environment(index_only=True)
    assert problems.kinds == ["index_in_checkout"]
    assert preflight.exit_code(problems) == preflight.EXIT_NOT_READY
    monkeypatch.setenv(OVERRIDE, "1")
    monkeypatch.setattr(config, "_db_notice_said", False)
    assert preflight.check_environment(index_only=True).kinds == ["no_db"]


def test_index_clause_1_ayl_books_exits_1_with_the_refusal(tmp_path, monkeypatch, capsys):
    repo = work_tree(tmp_path / "notes")
    use_choice(monkeypatch, config.DbPathChoice(repo / "idx", 1, "named"))
    assert ayl.main(["books"]) == preflight.EXIT_NOT_READY
    assert "Set LIBRARY_DB_PATH" in capsys.readouterr().err


# --- the index: --db ----------------------------------------------------------

def test_index_named_with_db_on_ayl_add_is_refused(tmp_path, capsys, fake_embedder):  # noqa: F811
    repo = work_tree(tmp_path / "notes")
    books = tmp_path / "books"
    write(books, "The Green Ledger - A. Keeper.txt", PARA * 4)
    assert ayl.main(["add", str(books), "--db", str(repo / "idx")]) == 1
    err = capsys.readouterr().err
    assert f"{repo / 'idx'} is inside the git work tree" in err and OVERRIDE in err
    assert not (repo / "idx").exists()


def test_index_named_with_db_on_ayl_add_passes_with_the_override(
        tmp_path, capsys, allow, fake_embedder):  # noqa: F811
    repo = work_tree(tmp_path / "notes")
    books = tmp_path / "books"
    write(books, "The Green Ledger - A. Keeper.txt", PARA * 4)
    assert ayl.main(["add", str(books), "--db", str(repo / "idx")]) == 0
    assert (repo / "idx" / "transcripts_ollama.lance").is_dir()
    assert capsys.readouterr().err.count(NOTE + "the index at") == 1


@pytest.mark.parametrize("planted", ["a symlink", "a hard link"])
def test_a_lock_file_planted_as_a_second_name_of_a_checkout_file_is_refused(
        tmp_path, capsys, fake_embedder, planted):  # noqa: F811
    """Found by the merge gate: the index outside any work tree passed every
    check, and taking its lock opened the lock file beside it by name and
    truncated it, so a link planted there, or a hard link sharing a
    checkout file's inode, emptied that file before anything was embedded.
    The lock file is now opened without following a link at its name and
    refused when it has a second name, before it is locked or written: the
    command stops in one line, and the checkout's file is as it was."""
    from ask_your_library.ingest.lock import lock_path

    repo = work_tree(tmp_path / "notes")
    tracked = repo / "tracked.txt"
    tracked.write_text("as committed\n", encoding="utf-8")
    index = tmp_path / "index"
    if planted == "a symlink":
        lock_path(index).symlink_to(tracked)
    else:
        os.link(tracked, lock_path(index))
    books = tmp_path / "books"
    write(books, "The Green Ledger - A. Keeper.txt", PARA * 4)
    assert add_folder.main([str(books), "--db", str(index)]) == 1
    err = capsys.readouterr().err
    assert "its lock file" in err and "Nothing was written" in err and "Traceback" not in err
    assert tracked.read_text(encoding="utf-8") == "as committed\n"
    assert not (index / "transcripts_ollama.lance").exists()


def test_index_named_with_db_is_refused_for_every_verb_that_opens_it(built, tmp_path,  # noqa: F811
                                                                     capsys):
    """`doctor` reads it, `backup` reads and recovers it, `restore` writes it:
    the rule follows the index whatever command opens it."""
    repo = work_tree(tmp_path / "notes")
    for argv in (["--doctor"], ["--backup", str(tmp_path / "backups")],
                 ["--restore", str(tmp_path / "nowhere")]):
        assert add_folder.main([*argv, "--db", str(repo / "idx")]) == 1, argv
        assert "inside the git work tree" in capsys.readouterr().err
    assert not (tmp_path / "backups").exists()


def test_index_named_with_db_on_ayl_doctor_is_a_preflight_problem(tmp_path, monkeypatch, capsys):
    repo = work_tree(tmp_path / "notes")
    monkeypatch.setattr(ayl, "check_environment",
                        lambda index_only=False, db_path=None, backend=None:
                        preflight.check_environment(index_only=True, db_path=db_path,
                                                    backend=backend))
    ledger = []
    monkeypatch.setattr(add_folder, "main", lambda argv=None, prog=None: ledger.append(argv) or 0)
    assert ayl.main(["doctor", "--db", str(repo / "idx")]) == preflight.EXIT_NOT_READY
    captured = capsys.readouterr()
    assert (captured.out + captured.err).count("inside the git work tree") == 1
    assert ledger == [], "the index half is not run over a refused index"
    monkeypatch.setenv(OVERRIDE, "1")
    assert preflight.check_environment(index_only=True, db_path=repo / "idx").kinds == ["no_db"]


# --- the index: clause 2 (the old default in the working directory) ----------

def legacy_index(where: Path, backend: str = "ollama") -> Path:
    (where / "data" / "lancedb" / f"transcripts_{backend}.lance").mkdir(parents=True)
    return where / "data" / "lancedb"


def test_index_clause_2_legacy_index_inside_a_work_tree_is_refused_with_the_move(
        tmp_path, monkeypatch):
    """The old default was relative, so an index there sits in the checkout it
    was built in. Refused, and the refusal carries the move as commands — with
    the override on the one backup that has to read it out."""
    repo = work_tree(tmp_path / "checkout")
    old = legacy_index(repo)
    monkeypatch.setattr(config, "AYL_HOME", tmp_path / "ayl")
    choice = config.resolve_db_path("", cwd=repo, backend="ollama", home=tmp_path / "ayl")
    assert choice.clause == 2
    use_choice(monkeypatch, choice)
    with pytest.raises(home.WorkTreeRefusal) as refused:
        config.confirm_db_path()
    message = str(refused.value)
    index = shlex.quote(str((tmp_path / "ayl").resolve() / "index"))
    assert message.startswith(f"{old} is inside the git work tree {repo.resolve()}")
    assert f"`{OVERRIDE}=1 {command('ayl backup <dir>')}`" in message
    assert f"`{command('ayl restore <dir>/<timestamp>')} --db {index} --chat-db " in message
    assert "move data/lancedb out of this directory" in message
    assert f"Or set {OVERRIDE}=1" in message


def test_index_clause_2_passes_with_the_override_and_still_says_the_notice(
        tmp_path, monkeypatch, capsys, allow):
    repo = work_tree(tmp_path / "checkout")
    legacy_index(repo)
    monkeypatch.setattr(config, "AYL_HOME", tmp_path / "ayl")
    use_choice(monkeypatch, config.resolve_db_path("", cwd=repo, backend="ollama",
                                                   home=tmp_path / "ayl"))
    config.confirm_db_path()
    err = capsys.readouterr().err
    assert err.count(NOTE) == 1
    assert "note: reading the index at" in err
    # keeping it where it is names it, so it outlives clause 2's sunset, and
    # inside a work tree adds the override — a LIBRARY_DB_PATH naming a folder
    # there is refused just the same
    keep = f"LIBRARY_DB_PATH={shlex.quote(str(repo / 'data' / 'lancedb'))} {OVERRIDE}=1"
    assert f"or set {keep} to keep the index where it is" in err
    # and that line works: clause 1, the same folder, let through by the override
    kept = config.resolve_db_path(str(repo / "data" / "lancedb"))
    assert kept.clause == 1
    assert config.refuse_index_in_work_tree(kept.path, kept) == repo / "data" / "lancedb"


def test_index_clause_2_outside_a_work_tree_is_read_with_the_notice_as_before(
        tmp_path, monkeypatch, capsys):
    old = legacy_index(tmp_path / "plain")
    use_choice(monkeypatch, config.resolve_db_path("", cwd=tmp_path / "plain", backend="ollama",
                                                   home=tmp_path / "ayl"))
    config.confirm_db_path()
    err = capsys.readouterr().err
    assert "note: reading the index at" in err and f"LIBRARY_DB_PATH={old}" in err
    assert f"`{command('ayl backup <dir>')}`" in err and OVERRIDE not in err


# --- the index: clause 3 (the default under AYL_HOME) -------------------------

def test_index_clause_3_default_inside_a_work_tree_passes_with_the_override(
        tmp_path, monkeypatch, capsys, allow):
    repo = work_tree(tmp_path / "repo")
    monkeypatch.setattr(config, "AYL_HOME", repo / "ayl")
    use_choice(monkeypatch, config.resolve_db_path("", cwd=tmp_path, backend="ollama",
                                                   home=repo / "ayl"))
    assert config.confirm_db_path() == (repo / "ayl").resolve() / "index"
    assert capsys.readouterr().err.count(NOTE) == 1


# --- restore: the target index and the target chat database ------------------

def test_restore_target_index_inside_a_work_tree_is_refused_before_anything_moves(
        built, tmp_path, monkeypatch):  # noqa: F811
    taken = backup(tmp_path / "db", tmp_path / "backups")
    repo = work_tree(tmp_path / "notes")
    with pytest.raises(BackupError, match="inside the git work tree"):
        restore(taken, repo / "idx", chat_db=tmp_path / "chat" / "chat.db")
    assert not (repo / "idx").exists() and not (tmp_path / "chat").exists()
    assert sorted(path.name for path in repo.iterdir()) == [".git"]


def test_a_literal_tilde_in_library_db_path_is_judged_where_a_restore_writes_it(
        built, tmp_path, monkeypatch, capsys):  # noqa: F811
    """`LIBRARY_DB_PATH='~/restored'` is kept literal, and a restore's moves
    write `<cwd>/~/restored`. From inside a work tree, with HOME outside it,
    that is the folder judged: `ayl restore` and the restore itself refuse it,
    and nothing is written in the work tree."""
    taken = backup(tmp_path / "db", tmp_path / "backups")
    repo = work_tree(tmp_path / "notes")
    monkeypatch.setenv("HOME", str(tmp_path / "reader"))
    monkeypatch.chdir(repo)
    with pytest.raises(BackupError, match="taken literally as"):
        restore(taken, Path("~/restored"), chat_db=tmp_path / "chat" / "chat.db")
    use_choice(monkeypatch, config.DbPathChoice(Path("~/restored"), 1, "named"))
    assert ayl.main(["restore", str(taken)]) == 1
    assert "taken literally as" in capsys.readouterr().err
    assert sorted(path.name for path in repo.iterdir()) == [".git"]


def test_a_literal_tilde_in_library_db_path_is_judged_where_lancedb_opens_it(
        tmp_path, monkeypatch):
    """LanceDB expands the same `~` on every open: with HOME inside a work tree
    (a home folder kept in a dotfiles repository), the setting is refused
    from a working directory outside any, and passes with the override."""
    reader = work_tree(tmp_path / "reader")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.setenv("HOME", str(reader))
    monkeypatch.chdir(elsewhere)
    with pytest.raises(home.WorkTreeRefusal, match=f"{reader / 'restored'} is inside"):
        config.refuse_index_in_work_tree(Path("~/restored"))
    monkeypatch.setenv(OVERRIDE, "1")
    assert config.refuse_index_in_work_tree(Path("~/restored")) == Path("~/restored")


def test_a_tilde_in_db_is_expanded_by_its_command_and_judged_expanded(
        tmp_path, monkeypatch, capsys, fake_embedder):  # noqa: F811
    """`--db ~/idx` is expanded by the command, which writes `$HOME/idx`, so
    that is what is judged: from inside a work tree with HOME outside it the
    index is built at HOME and nothing lands in the work tree; with HOME
    inside one it is refused."""
    books = tmp_path / "books"
    write(books, "The Green Ledger - A. Keeper.txt", PARA * 4)
    repo = work_tree(tmp_path / "notes")
    reader = tmp_path / "reader"
    reader.mkdir()
    monkeypatch.setenv("HOME", str(reader))
    monkeypatch.chdir(repo)
    assert ayl.main(["add", str(books), "--db", "~/idx"]) == 0
    assert (reader / "idx").is_dir()
    assert sorted(path.name for path in repo.iterdir()) == [".git"]
    capsys.readouterr()
    monkeypatch.setenv("HOME", str(repo / "home"))
    assert ayl.main(["add", str(books), "--db", "~/idx"]) == 1
    assert f"{repo / 'home' / 'idx'} is inside the git work tree" in capsys.readouterr().err
    assert not (repo / "home").exists()


def test_a_restore_onto_a_dangling_index_link_in_a_work_tree_stages_nothing_there(
        built, tmp_path, monkeypatch, capsys):  # noqa: F811
    """`--db repo/idx`, a link to a folder that is not there (an unmounted
    disk): the index check follows the link out of the work tree, but the copy
    would be staged, locked and renamed beside the NAME, inside it. That
    folder is judged too, so without the override the restore is refused with
    nothing staged; with it, the dangling link is refused as such — a clean
    error, not a rename that fails half way — and still nothing is staged."""
    taken = backup(tmp_path / "db", tmp_path / "backups")
    repo = work_tree(tmp_path / "notes")
    (repo / "idx").symlink_to(tmp_path / "unmounted" / "index", target_is_directory=True)

    def untouched():
        assert sorted(path.name for path in repo.iterdir()) == [".git", "idx"]
        assert (repo / "idx").is_symlink() and not (tmp_path / "unmounted").exists()
    with pytest.raises(BackupError, match="inside the git work tree"):
        restore(taken, repo / "idx")
    untouched()
    assert ayl.main(["restore", str(taken), "--db", str(repo / "idx")]) == 1
    err = capsys.readouterr().err
    assert "inside the git work tree" in err and "Traceback" not in err
    untouched()
    monkeypatch.setenv(OVERRIDE, "1")
    with pytest.raises(BackupError, match="which does not exist"):
        restore(taken, repo / "idx")
    untouched()
    assert ayl.main(["restore", str(taken), "--db", str(repo / "idx")]) == 1
    err = capsys.readouterr().err
    assert "which does not exist" in err and "Traceback" not in err
    untouched()


def test_restore_target_index_passes_with_the_override(built, tmp_path, capsys,  # noqa: F811
                                                       allow):
    taken = backup(tmp_path / "db", tmp_path / "backups")
    repo = work_tree(tmp_path / "notes")
    restore(taken, repo / "idx")
    assert (repo / "idx" / "transcripts_ollama.lance").is_dir()
    assert capsys.readouterr().err.count(NOTE + "the index at") == 1


def test_restore_target_chat_db_named_with_chat_db_inside_a_work_tree_is_refused(
        built, tmp_path):  # noqa: F811
    taken = backup(tmp_path / "db", tmp_path / "backups", chat_db=chat_db(tmp_path))
    repo = work_tree(tmp_path / "notes")
    with pytest.raises(BackupError) as refused:
        restore(taken, tmp_path / "restored", chat_db=repo / ".chainlit" / "chat.db")
    assert "Set AYL_CHAINLIT_DIR" in str(refused.value)
    assert "`--chat-db` names another chat database" in str(refused.value)
    assert not (tmp_path / "restored").exists(), "refused before the index was written"
    assert not (repo / ".chainlit").exists()


def test_restore_target_chat_db_by_default_inside_a_work_tree_is_refused_through_the_cli(
        built, tmp_path, monkeypatch, capsys):  # noqa: F811
    taken = backup(tmp_path / "db", tmp_path / "backups", chat_db=chat_db(tmp_path))
    repo = work_tree(tmp_path / "notes")
    monkeypatch.setenv("AYL_CHAINLIT_DIR", str(repo / "ui" / ".chainlit"))
    assert ayl.main(["restore", str(taken), "--db", str(tmp_path / "restored")]) == 1
    assert "inside the git work tree" in capsys.readouterr().err
    assert not (tmp_path / "restored").exists()


def test_restore_target_chat_db_passes_with_the_override(built, tmp_path, capsys,  # noqa: F811
                                                         allow):
    taken = backup(tmp_path / "db", tmp_path / "backups",
                   chat_db=chat_db(tmp_path, rows=("keep me",)))
    repo = work_tree(tmp_path / "notes")
    restore(taken, tmp_path / "restored", chat_db=repo / ".chainlit" / "chat.db")
    assert chat_rows(repo / ".chainlit" / "chat.db") == ["keep me"]
    assert capsys.readouterr().err.count(NOTE + "the web chat's database") == 1


def test_a_restore_onto_a_chat_link_in_a_work_tree_is_refused_and_touches_nothing(
        built, tmp_path, monkeypatch):  # noqa: F811
    """A restore stages the chat database beside the target's NAME and
    `os.replace`s it there, replacing a link rather than following it. A link
    inside a work tree that points outside is judged where the file would
    land — the folder holding the name — and refused before anything moves:
    the index and the link are left as they were."""
    taken = backup(tmp_path / "db", tmp_path / "backups",
                   chat_db=chat_db(tmp_path, rows=("from the backup",)))
    outside = tmp_path / "outside"
    outside.mkdir()
    live = chat_db(outside, rows=("the live history",))
    repo = work_tree(tmp_path / "notes")
    (repo / "chat.db").symlink_to(live)
    index_before = sorted(path.relative_to(tmp_path / "db") for path in
                          (tmp_path / "db").rglob("*"))
    with pytest.raises(BackupError, match="inside the git work tree"):
        restore(taken, tmp_path / "db", chat_db=repo / "chat.db", force=True)
    assert sorted(path.relative_to(tmp_path / "db") for path in
                  (tmp_path / "db").rglob("*")) == index_before
    assert (repo / "chat.db").is_symlink() and (repo / "chat.db").resolve() == live.resolve()
    assert chat_rows(live) == ["the live history"]
    assert sorted(path.name for path in repo.iterdir()) == [".git", "chat.db"]
    monkeypatch.setenv(OVERRIDE, "1")
    restore(taken, tmp_path / "db", chat_db=repo / "chat.db", force=True)
    assert not (repo / "chat.db").is_symlink()
    assert chat_rows(repo / "chat.db") == ["from the backup"]
    assert chat_rows(live) == ["the live history"]


def test_a_chat_folder_swapped_for_a_link_while_the_index_is_copied_is_refused(
        built, tmp_path, monkeypatch):  # noqa: F811
    """Found by the merge gate: a restore judged the chat database's folder
    before the index was copied, then staged and published the database
    through that folder's path, so a folder swapped meanwhile for a link into
    a work tree received it, without the override. The database is now
    published through `home.write_private`, which judges the folder it opens
    when it writes, and again right before the rename: the swap is refused,
    the index stays restored, and nothing lands in the work tree."""
    from ask_your_library.ingest import backup as backup_module

    taken = backup(tmp_path / "db", tmp_path / "backups",
                   chat_db=chat_db(tmp_path, rows=("from the backup",)))
    folder = tmp_path / "chat"
    folder.mkdir()
    repo = work_tree(tmp_path / "notes")
    copy_the_index = backup_module._copy_tree

    def and_swap_the_chat_folder(source, target, skip=frozenset()):
        copy_the_index(source, target, skip)
        folder.rmdir()
        folder.symlink_to(repo, target_is_directory=True)
    monkeypatch.setattr(backup_module, "_copy_tree", and_swap_the_chat_folder)
    with pytest.raises(BackupError, match="the chat database was not") as refused:
        restore(taken, tmp_path / "restored", chat_db=folder / "chat.db")
    assert "inside the git work tree" in str(refused.value)
    assert (tmp_path / "restored" / "transcripts_ollama.lance").is_dir()
    assert sorted(path.name for path in repo.iterdir()) == [".git"]


@pytest.mark.parametrize("through", ["restore", "ayl restore"])
def test_an_existing_chat_db_in_a_work_tree_left_alone_does_not_block_the_index(
        built, tmp_path, capsys, through):  # noqa: F811
    """Found by the merge gate: without --force a chat database already at the
    target is left alone and the index is restored — and the restore refused
    over that file before restoring the index, inside a work tree, though it
    would never write it. Whether the chat database will be written is now
    decided before anything is staged, and only a write is judged."""
    taken = backup(tmp_path / "db", tmp_path / "backups",
                   chat_db=chat_db(tmp_path, rows=("from the backup",)))
    repo = work_tree(tmp_path / "notes")
    live = chat_db(repo, rows=("the live history",))
    if through == "restore":
        report = restore(taken, tmp_path / "restored", chat_db=live)
        assert f"chat database NOT restored: {live} already exists (--force replaces it)" in report
    else:
        assert ayl.main(["restore", str(taken), "--db", str(tmp_path / "restored"),
                         "--chat-db", str(live)]) == 0
        assert "chat database NOT restored" in capsys.readouterr().out
    assert (tmp_path / "restored" / "transcripts_ollama.lance").is_dir()
    assert chat_rows(live) == ["the live history"]


def test_an_existing_chat_db_in_a_work_tree_is_still_refused_when_force_would_write_it(
        built, tmp_path):  # noqa: F811
    """The other half: with --force the restore would replace that chat
    database, so it is judged, and refused before the index is written."""
    taken = backup(tmp_path / "db", tmp_path / "backups",
                   chat_db=chat_db(tmp_path, rows=("from the backup",)))
    repo = work_tree(tmp_path / "notes")
    live = chat_db(repo, rows=("the live history",))
    with pytest.raises(BackupError, match="inside the git work tree"):
        restore(taken, tmp_path / "restored", chat_db=live, force=True)
    assert not (tmp_path / "restored").exists(), "refused before the index was written"
    assert chat_rows(live) == ["the live history"]


def test_a_backup_without_a_chat_db_does_not_judge_the_chat_target(built, tmp_path,  # noqa: F811
                                                                   monkeypatch):
    """Nothing is written to the chat database's place when the backup holds
    none, so a folder there inside a work tree is not this restore's concern."""
    monkeypatch.setenv("AYL_CHAINLIT_DIR", str(tmp_path / "no-chat-here"))
    taken = backup(tmp_path / "db", tmp_path / "backups")
    assert not (taken / "chat.db").exists()
    repo = work_tree(tmp_path / "notes")
    restore(taken, tmp_path / "restored", chat_db=repo / ".chainlit" / "chat.db")
    assert (tmp_path / "restored").is_dir() and not (repo / ".chainlit").exists()


# --- backup: the destination -------------------------------------------------

def test_backup_destination_inside_a_work_tree_is_refused_before_anything_is_written(
        built, tmp_path, capsys):  # noqa: F811
    repo = work_tree(tmp_path / "notes")
    with pytest.raises(BackupError) as refused:
        backup(tmp_path / "db", repo / "backups")
    assert "Name a backup directory outside any repository" in str(refused.value)
    assert not (repo / "backups").exists()
    assert ayl.main(["backup", str(repo / "backups"), "--db", str(tmp_path / "db")]) == 1
    assert "inside the git work tree" in capsys.readouterr().err
    assert not (repo / "backups").exists()


def test_backup_of_an_index_inside_a_work_tree_is_refused_through_the_api(
        built, tmp_path, monkeypatch):  # noqa: F811
    """Found in review: the command line refused an index inside a work tree
    in its preflight, and `backup()` itself did not, though it takes the
    lock beside the index and finishes its interrupted rebuilds, both writes
    there. It now judges the index as `restore()` does, before the lock: a
    direct call is refused with nothing written, and passes with the
    override."""
    import shutil

    from ask_your_library.ingest.lock import lock_path

    repo = work_tree(tmp_path / "notes")
    shutil.copytree(tmp_path / "db", repo / "idx")
    with pytest.raises(BackupError, match="inside the git work tree"):
        backup(repo / "idx", tmp_path / "backups")
    assert not (tmp_path / "backups").exists()
    assert not lock_path(repo / "idx").exists(), "no lock was taken beside it"
    monkeypatch.setenv(OVERRIDE, "1")
    assert (backup(repo / "idx", tmp_path / "backups") / "MANIFEST.json").is_file()


def test_backup_destination_passes_with_the_override(built, tmp_path, capsys,  # noqa: F811
                                                     allow):
    repo = work_tree(tmp_path / "notes")
    taken = backup(tmp_path / "db", repo / "backups")
    assert (taken / "MANIFEST.json").is_file()
    assert capsys.readouterr().err.count(NOTE + "a backup at") == 1


@pytest.mark.parametrize("journal", ["chat.db-wal", "chat.db-shm", "chat.db-journal"])
def test_backup_s_chat_source_with_a_journal_linked_into_a_work_tree_is_refused(
        built, tmp_path, journal):  # noqa: F811
    """Found in review: the backup judged the chat database and not the
    journal files SQLite opens read-write beside it, so a `-wal`, `-shm` or
    `-journal` linked into a work tree could be written there when the copy
    closed its connection. Each is judged, before anything is opened."""
    repo = work_tree(tmp_path / "notes")
    outside = tmp_path / "outside"
    outside.mkdir()
    source = chat_db(outside, rows=("kept",))
    source.with_name(journal).symlink_to(repo / journal)
    with pytest.raises(BackupError, match="the web chat's database"):
        backup(tmp_path / "db", tmp_path / "backups", chat_db=source)
    assert not (tmp_path / "backups").exists()
    assert sorted(path.name for path in repo.iterdir()) == [".git"]


@pytest.mark.parametrize("link", [False, True], ids=["the file", "a link to it"])
def test_backup_s_chat_source_inside_a_work_tree_is_refused_and_passes_with_the_override(
        built, tmp_path, monkeypatch, capsys, link):  # noqa: F811
    """The chat database is the backup's SOURCE, and still judged: it is
    opened read-write, and closing a connection over a database in WAL mode
    can checkpoint it, which writes into the work tree. A link to it from
    outside counts where it points."""
    repo = work_tree(tmp_path / "notes")
    source = chat_db(repo, rows=("kept",), wal=True)
    if link:
        (tmp_path / "outside").mkdir()
        (tmp_path / "outside" / "chat.db").symlink_to(source)
        source = tmp_path / "outside" / "chat.db"
    with pytest.raises(BackupError, match="the web chat's database"):
        backup(tmp_path / "db", tmp_path / "backups", chat_db=source)
    assert not (tmp_path / "backups").exists()
    monkeypatch.setenv(OVERRIDE, "1")
    taken = backup(tmp_path / "db", tmp_path / "backups", chat_db=source)
    assert chat_rows(taken / "chat.db") == ["kept"]
    assert capsys.readouterr().err.count(NOTE + "the web chat's database") == 1


def test_the_legacy_move_carries_the_override_when_the_chat_database_it_reads_is_in_a_tree(
        tmp_path, monkeypatch):
    """`ayl backup` copies the chat database too, and is refused over one
    inside a work tree: the move of an old index outside any carries the
    override all the same when that is where the chat database is."""
    old = legacy_index(tmp_path / "plain")
    repo = work_tree(tmp_path / "checkout")
    chat_db(repo)
    monkeypatch.setenv("AYL_CHAINLIT_DIR", str(repo / "chainlit"))
    move = config.legacy_db_move(config.DbPathChoice(old, 2, "clause two"),
                                 home=tmp_path / "ayl")
    assert f"`{OVERRIDE}=1 {command('ayl backup <dir>')}`" in move
    monkeypatch.setenv("AYL_CHAINLIT_DIR", str(tmp_path / "no-chat"))
    move = config.legacy_db_move(config.DbPathChoice(old, 2, "clause two"),
                                 home=tmp_path / "ayl")
    assert f"`{command('ayl backup <dir>')}`" in move and OVERRIDE not in move


def test_the_way_out_of_a_work_tree_is_one_backup_with_the_override_then_a_restore(
        built, tmp_path, monkeypatch, capsys):  # noqa: F811
    """The move the upgrade page gives a 0.5.x index inside a work tree: the
    override on the backup that reads it out, then a restore outside, which
    needs none."""
    repo = work_tree(tmp_path / "notes")
    (tmp_path / "db").rename(repo / "idx")
    monkeypatch.setenv(OVERRIDE, "1")
    assert ayl.main(["backup", str(tmp_path / "backups"), "--db", str(repo / "idx")]) == 0
    monkeypatch.delenv(OVERRIDE)
    taken = next((tmp_path / "backups").iterdir())
    assert ayl.main(["restore", str(taken), "--db", str(tmp_path / "home" / "index")]) == 0
    assert (tmp_path / "home" / "index" / "transcripts_ollama.lance").is_dir()


# --- the scratchpads ----------------------------------------------------------

@pytest.fixture
def a_cli_that_would_run(monkeypatch):
    """A preflight that passes and a graph that records being built: the
    scratchpad check is what stands between them."""
    built_graphs = []
    monkeypatch.setattr(cli, "check_environment", lambda: preflight.PreflightResult([]))
    monkeypatch.setattr(cli, "build_graph", lambda: built_graphs.append("graph") or "graph")
    monkeypatch.setattr(cli, "_run", lambda *a, **k: pytest.fail("no question runs here"))
    monkeypatch.setattr("builtins.input", lambda _prompt: (_ for _ in ()).throw(EOFError))
    return built_graphs


def test_scratch_named_with_ask_scratch_dir_inside_a_work_tree_is_refused_by_the_cli(
        tmp_path, monkeypatch, capsys, a_cli_that_would_run):
    repo = work_tree(tmp_path / "notes")
    monkeypatch.setenv("ASK_SCRATCH_DIR", str(repo / "pads"))
    monkeypatch.setattr(cli, "SCRATCH_DIR", home.scratch_dir())
    with pytest.raises(SystemExit) as stopped:
        cli.main([])
    assert stopped.value.code == preflight.EXIT_NOT_READY
    err = capsys.readouterr().err
    assert "Set ASK_SCRATCH_DIR to put the scratchpads somewhere else" in err
    assert a_cli_that_would_run == [], "refused before the graph was built"
    assert not (repo / "pads").exists()


def test_scratch_by_default_under_an_ayl_home_inside_a_work_tree_is_refused_by_the_cli(
        tmp_path, monkeypatch, capsys, a_cli_that_would_run):
    repo = work_tree(tmp_path / "repo")
    monkeypatch.delenv("ASK_SCRATCH_DIR", raising=False)
    monkeypatch.setattr(config, "AYL_HOME", repo / "ayl")
    monkeypatch.setattr(cli, "SCRATCH_DIR", home.scratch_dir())
    with pytest.raises(SystemExit):
        cli.main(["a question"])
    err = capsys.readouterr().err
    assert f"AYL_HOME resolves to {(repo / 'ayl').resolve()}" in err
    assert "Set ASK_SCRATCH_DIR to put the scratchpads somewhere else, or set AYL_HOME" in err


def test_scratch_passes_with_the_override(tmp_path, monkeypatch, capsys, a_cli_that_would_run,
                                          allow):
    repo = work_tree(tmp_path / "notes")
    monkeypatch.setattr(cli, "SCRATCH_DIR", repo / "pads")
    assert cli.main([]) is None
    assert a_cli_that_would_run == ["graph"]
    assert capsys.readouterr().err.count(NOTE + "the scratchpads at") == 1


class ScratchGraph:
    """A graph whose one node logs a passage to the question's scratchpad the
    way `observe` does (`nodes._log_observed`), after `before_write` — the
    moment a test swaps the folder — and once more after `between`."""
    checkpointer = None

    def __init__(self, before_write=None, between=None):
        self.before_write, self.between = before_write, between

    def log(self, run_input, words):
        from ask_your_library import nodes
        nodes._log_observed({"scratchpad_path": run_input["scratchpad_path"], "steps_taken": 1},
                            kept=[{"hit_id": "s1h1", "book": "B", "section": "S",
                                   "quote": words, "why": "w"}])

    def stream(self, run_input, config):
        if self.before_write:
            self.before_write()
        self.log(run_input, "the first passage")
        if self.between:
            self.between()
        self.log(run_input, "the second passage")
        yield {"synthesize": {"answer": "the answer"}}

    def get_state(self, config):
        return type("S", (), {"values": {"answer": "the answer", "steps_taken": 1,
                                         "stop_reason": "enough"}})()


def files_in(folder: Path) -> dict[str, str]:
    return {str(path.relative_to(folder)): path.read_text(encoding="utf-8")
            for path in sorted(folder.rglob("*")) if path.is_file() and ".git" not in path.parts}


@pytest.mark.parametrize("depth", ["a short path", "a very long path"])
def test_a_scratch_folder_swapped_for_a_link_between_two_questions_is_refused(
        tmp_path, monkeypatch, capsys, depth):
    """Found by the merge gate: `ayl ask` judged its scratch folder once,
    before the interactive loop. Swapped for a link into a checkout at the
    prompt, the next question's passages went there. Every question's
    scratchpad is now created through `home.create_scratchpad`, which judges
    the folder where it lands, so the second question is refused, and the
    web chat, which runs its questions through the same runner, with it.

    And the failure line keeps the refusal's reason and remedy under a long
    temp folder (found by the merge gate: the 500-character cut fell inside
    the reason when the paths were long): the paths are shortened first."""
    if depth == "a very long path":
        tmp_path = tmp_path.joinpath(*[f"a-folder-with-a-rather-long-name-{n}" for n in range(8)])
        tmp_path.mkdir(parents=True)
    repo = work_tree(tmp_path / "notes")
    (repo / "pads").mkdir()
    scratch = tmp_path / "scratch"
    monkeypatch.setattr(cli, "SCRATCH_DIR", scratch)
    monkeypatch.setattr(cli, "check_environment", lambda: preflight.PreflightResult([]))
    monkeypatch.setattr(cli, "build_graph", lambda: ScratchGraph())
    monkeypatch.setattr(cli, "print_event", lambda name, update: None)

    def swap():
        scratch.rename(tmp_path / "scratch-aside")
        scratch.symlink_to(repo / "pads", target_is_directory=True)
    answers = iter(["the first question", "the second question"])

    def ask(_prompt):
        try:
            question = next(answers)
        except StopIteration:
            raise EOFError from None
        if question == "the second question":
            swap()
        return question
    monkeypatch.setattr("builtins.input", ask)
    cli.main([])
    # The run's failure line, as the CLI prints any failed question.
    err = capsys.readouterr().err
    assert "the scratchpads would land in a checkout" in err
    assert "Set ASK_SCRATCH_DIR" in err and f"{OVERRIDE}=1" in err
    assert files_in(repo) == {}, "nothing of the second question reached the checkout"
    first = files_in(tmp_path / "scratch-aside")
    assert len(first) == 1 and "the second passage" in next(iter(first.values()))


@pytest.mark.parametrize("kind, remedy", [("scratch", "Set ASK_SCRATCH_DIR"),
                                          ("chat", "Set AYL_CHAINLIT_DIR"),
                                          ("index", "Set LIBRARY_DB_PATH")])
def test_a_failure_line_gives_up_long_paths_before_the_refusal_s_reason_and_remedy(
        tmp_path, kind, remedy):
    """The bounded failure line (`dataflow.failure_text`, 500 characters)
    shortens each long path to its last part, then drops the paths if that is
    not enough, and only then cuts: a refusal naming paths of any length
    keeps why it refused and the ways out. A URL in the same line is left as
    `redact_urls` reduced it, and a short line keeps its paths whole."""
    from ask_your_library import dataflow

    deep = tmp_path.joinpath(*[f"a-folder-with-a-rather-long-name-{n}" for n in range(12)])
    for path in (deep / "here" / "file", deep / ("x" * 200) / "file"):
        line = dataflow.failure_text(RuntimeError(
            "http://127.0.0.1:11434 answered; " + home.refusal(path, deep, kind)))
        assert len(line) <= dataflow.MAX_FAILURE_CHARS
        assert "would land in a checkout" in line and remedy in line
        assert f"{OVERRIDE}=1 to keep it in a work tree on purpose." in line
        assert line.startswith("http://127.0.0.1:11434 answered; ")
    short = "/srv/library/a-folder-with-a-rather-long-name/and/deeper/still is not readable"
    assert dataflow.failure_text(RuntimeError(short)) == short


@pytest.mark.parametrize("swap", ["a link to a checkout folder", "the folder moved into one"])
def test_a_scratch_folder_swapped_in_the_middle_of_a_question_gets_none_of_the_rest(
        tmp_path, caplog, swap):
    """Found by the merge gate, the other half: the nodes opened the
    scratchpad by its path at each append, so a folder swapped in the middle
    of a question carried the rest of its passages along. An append now
    writes to the file the question created or to nothing (`home.
    append_scratchpad`): a file of the same name behind a link is another
    file, and the same file moved into a checkout lands inside a work tree.
    The run goes on, with one warning; the checkout holds nothing new."""
    from ask_your_library import nodes, runner
    nodes._LOG_FAILED.clear()
    repo = work_tree(tmp_path / "notes")
    scratch = tmp_path / "scratch"
    created = []

    def remember():
        created.extend(scratch.iterdir())

    def move():
        name = created[0].name
        if swap == "a link to a checkout folder":
            (repo / "pads").mkdir()
            (repo / "pads" / name).write_text("as committed\n", encoding="utf-8")
            scratch.rename(tmp_path / "scratch-aside")
            scratch.symlink_to(repo / "pads", target_is_directory=True)
        else:
            scratch.rename(repo / "pads")
            scratch.symlink_to(repo / "pads", target_is_directory=True)
    with caplog.at_level("WARNING", logger=nodes.__name__):
        result = runner.run_question(ScratchGraph(before_write=remember, between=move), "q", [],
                                     scratch, lambda n, u: None, lambda question: "")
    assert result.ok and result.answer == "the answer"
    assert [r for r in caplog.records if "scratchpad log not written" in r.getMessage()]
    in_repo = files_in(repo)
    assert not any("the second passage" in text for text in in_repo.values())
    if swap == "a link to a checkout folder":
        assert in_repo == {f"pads/{created[0].name}": "as committed\n"}
        aside = files_in(tmp_path / "scratch-aside")
        assert "the first passage" in next(iter(aside.values()))


def test_the_eval_harness_s_scratchpads_stay_unjudged_until_its_own_issue(
        tmp_path):
    """The eval harness's output is out of ADR-032's scope until #209, and
    its scratchpads stay where they were before the per-question check:
    with `scratch_is_a_sink=False`, the hook #209 removes, the harness's
    runs write there as on main, while the same folder as a reader's
    scratch folder is refused."""
    from ask_your_library import runner
    repo = work_tree(tmp_path / "checkout")
    results = repo / "eval" / "results"
    result = runner.run_question(ScratchGraph(), "q", [], results, lambda n, u: None,
                                 lambda question: "", scratchpad_name="scratch-q.md",
                                 scratch_is_a_sink=False)
    assert result.ok
    assert "the second passage" in (results / "scratch-q.md").read_text(encoding="utf-8")
    with pytest.raises(home.WorkTreeRefusal, match="ASK_SCRATCH_DIR"):
        runner.run_question(ScratchGraph(), "q", [], repo / "pads", lambda n, u: None,
                            lambda question: "")
    assert not (repo / "pads").exists()


@pytest.mark.parametrize("write", ["created with truncate", "appended to unpinned"])
def test_a_hard_link_at_a_scratchpad_s_name_is_not_written_through(tmp_path, write):
    """Found in review: `create_scratchpad(truncate=True)` opened an existing
    name with O_TRUNC, and an append to a scratchpad no question created
    opened it with O_APPEND, so a hard link planted at the name emptied, or
    grew, the checkout's file that shares its inode. A reused name is now
    removed and made anew; an append refuses a judged scratchpad that has
    another name too."""
    repo = work_tree(tmp_path / "notes")
    tracked = repo / "tracked.md"
    tracked.write_text("as committed\n", encoding="utf-8")
    folder = tmp_path / "scratch"
    folder.mkdir()
    os.link(tracked, folder / "q1.md")
    if write == "created with truncate":
        path = home.create_scratchpad(folder, "q1.md", truncate=True)
        home.append_scratchpad(path, "a passage\n")
        home.forget_scratchpad(path)
        assert (folder / "q1.md").read_text(encoding="utf-8") == "a passage\n"
    else:
        with pytest.raises(OSError, match="has another name too"):
            home.append_scratchpad(folder / "q1.md", "a passage\n")
    assert tracked.read_text(encoding="utf-8") == "as committed\n"


@pytest.mark.parametrize("name", ["hop/../../repo/pad.md", "../repo/pad.md", "..", ".", "",
                                  "a\0b.md", "sub/pad.md"])
def test_a_scratchpad_name_that_is_not_one_file_name_is_refused_before_anything_is_opened(
        tmp_path, name):
    """Found by the merge gate: a scratchpad is opened by name through a
    descriptor of its checked folder, and O_NOFOLLOW guards only the last
    component, so a name built from a golden id like `hop/../../repo/pad`
    walked out of the folder and truncated a tracked file beside it. A name
    must be one file name: anything else is a ValueError before a folder is
    created or a file opened, through the runner as well."""
    from ask_your_library import runner
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "pad.md").write_text("as committed\n", encoding="utf-8")
    out = tmp_path / "out"
    (out / "hop").mkdir(parents=True)
    for judged in (True, False):
        with pytest.raises(ValueError, match="one file name"):
            home.create_scratchpad(out, name, truncate=True, judged=judged)
    if name:        # the runner generates a name when given none
        with pytest.raises(ValueError, match="one file name"):
            runner.run_question(ScratchGraph(), "q", [], out, lambda n, u: None,
                                lambda question: "", scratchpad_name=name,
                                scratch_is_a_sink=False)
    assert (repo / "pad.md").read_text(encoding="utf-8") == "as committed\n"
    assert sorted(p.name for p in out.iterdir()) == ["hop"]
    fresh = tmp_path / "never-made"
    with pytest.raises(ValueError):
        home.create_scratchpad(fresh, name)
    assert not fresh.exists()
    with pytest.raises(ValueError):
        home.append_scratchpad(out / "hop" / "..", "text")


def test_every_shipped_golden_id_makes_a_scratchpad_name():
    """The eval harness names a scratchpad `scratch-<golden id>[-aN].md`:
    every id the checkout ships is one file name under the rule above."""
    import yaml
    ids = [item["id"] for golden in sorted((Path(__file__).resolve().parents[1] / "eval"
                                            / "golden").glob("*.yaml"))
           for item in yaml.safe_load(golden.read_text(encoding="utf-8"))["questions"]]
    assert len(ids) > 40
    for item_id in ids:
        for suffix in ("", "-a2"):
            assert home._scratchpad_name(f"scratch-{item_id}{suffix}.md")


def test_scratch_of_the_web_chat_inside_a_work_tree_is_refused_before_anything_is_written(
        tmp_path, monkeypatch):
    repo = work_tree(tmp_path / "notes")
    monkeypatch.setenv("AYL_CHAINLIT_DIR", str(tmp_path / "chat" / ".chainlit"))
    monkeypatch.setenv("ASK_SCRATCH_DIR", str(repo / "pads"))
    with pytest.raises(home.WorkTreeRefusal, match="ASK_SCRATCH_DIR"):
        launcher.prepare("127.0.0.1", 8000)
    assert not (tmp_path / "chat").exists()
    monkeypatch.setenv(OVERRIDE, "1")
    assert launcher.prepare("127.0.0.1", 8000) == (tmp_path / "chat").resolve()


# --- the web chat's database and auth secret ---------------------------------

def test_chat_db_named_with_ayl_chainlit_dir_inside_a_work_tree_is_refused(tmp_path,
                                                                           monkeypatch):
    repo = work_tree(tmp_path / "notes")
    monkeypatch.setenv("AYL_CHAINLIT_DIR", str(repo / "ui" / ".chainlit"))
    with pytest.raises(home.WorkTreeRefusal) as refused:
        launcher.prepare("127.0.0.1", 8000)
    assert "Set AYL_CHAINLIT_DIR to put the web chat's database and sign-in file somewhere " \
           "else" in str(refused.value)
    assert not (repo / "ui").exists(), "no config, no translation, nothing written"


def test_chat_db_by_default_under_an_ayl_home_inside_a_work_tree_is_refused(tmp_path,
                                                                           monkeypatch):
    repo = work_tree(tmp_path / "repo")
    monkeypatch.delenv("AYL_CHAINLIT_DIR", raising=False)
    monkeypatch.setattr(launcher, "REPO_ROOT", "")
    monkeypatch.setattr(config, "AYL_HOME", repo / "ayl")
    with pytest.raises(home.WorkTreeRefusal) as refused:
        launcher.prepare("127.0.0.1", 8000)
    assert str(refused.value).startswith(f"AYL_HOME resolves to {(repo / 'ayl').resolve()}")
    assert not (repo / "ayl").exists()


def test_chat_db_left_in_a_checkout_by_an_older_version_is_refused_with_its_move(
        tmp_path, monkeypatch):
    checkout = work_tree(tmp_path / "clone")
    (checkout / ".chainlit").mkdir()
    (checkout / ".chainlit" / "chat.db").write_bytes(b"")
    monkeypatch.delenv("AYL_CHAINLIT_DIR", raising=False)
    monkeypatch.setattr(launcher, "REPO_ROOT", str(checkout))
    monkeypatch.setattr(config, "AYL_HOME", tmp_path / "ayl")
    with pytest.raises(home.WorkTreeRefusal) as refused:
        launcher.prepare("127.0.0.1", 8000)
    message = str(refused.value)
    new = (tmp_path / "ayl").resolve() / "ui" / ".chainlit"
    assert message.startswith(f"{(checkout / '.chainlit').resolve()} is inside the git work tree")
    assert "the checkout's .chainlit/chat.db" in message
    assert f"into {shlex.quote(str(new))}" in message
    assert not (tmp_path / "ayl").exists()


def test_chat_db_left_in_a_checkout_passes_with_the_override_and_says_how_to_keep_it(
        tmp_path, monkeypatch, capsys, allow):
    checkout = work_tree(tmp_path / "clone")
    (checkout / ".chainlit").mkdir()
    (checkout / ".chainlit" / "chat.db").write_bytes(b"")
    monkeypatch.delenv("AYL_CHAINLIT_DIR", raising=False)
    monkeypatch.setattr(launcher, "REPO_ROOT", str(checkout))
    monkeypatch.setattr(config, "AYL_HOME", tmp_path / "ayl")
    launcher.refuse_work_tree()
    assert capsys.readouterr().err.count(NOTE + "the web chat's database") == 1
    notice = launcher.legacy_chat_db_notice(checkout / ".chainlit" / "chat.db")
    keep = f"AYL_CHAINLIT_DIR={shlex.quote(str(checkout / '.chainlit'))} {OVERRIDE}=1"
    assert f"or set {keep} to keep it where it is" in notice


def test_chat_db_passes_with_the_override(tmp_path, monkeypatch, capsys, allow):
    repo = work_tree(tmp_path / "notes")
    monkeypatch.setenv("AYL_CHAINLIT_DIR", str(repo / "ui" / ".chainlit"))
    root = launcher.prepare("127.0.0.1", 8000)
    assert (root / ".chainlit" / "config.toml").is_file()
    assert capsys.readouterr().err.count(NOTE + "the web chat's database") == 1


def test_ayl_ui_refuses_in_one_line_before_the_server_starts(tmp_path, monkeypatch, capsys):
    repo = work_tree(tmp_path / "notes")
    monkeypatch.setenv("AYL_CHAINLIT_DIR", str(repo / "ui" / ".chainlit"))
    monkeypatch.setattr(launcher, "start", lambda *a, **k: pytest.fail("the server was started"))
    assert ayl.main(["ui"]) == 1
    err = capsys.readouterr().err
    assert "inside the git work tree" in err and "Traceback" not in err


@pytest.mark.parametrize("name", ["chat.db", "chat.db-wal", "auth-secret"])
def test_a_link_at_the_chat_database_that_points_into_a_work_tree_is_refused(
        tmp_path, monkeypatch, capsys, name):
    """SQLite follows a symlink at `chat.db` and writes its journal beside the
    file it resolves to: the folder outside a work tree is not enough, so the
    database file and its journal names are judged resolved — by `ayl ui`'s
    preparation and by the check `app.py` makes at its import alike."""
    repo = work_tree(tmp_path / "notes")
    (repo / "history.db").write_bytes(b"")
    chat = tmp_path / "outside" / ".chainlit"
    chat.mkdir(parents=True)
    (chat / name).symlink_to(repo / "history.db")
    monkeypatch.setenv("AYL_CHAINLIT_DIR", str(chat))
    monkeypatch.setenv("ASK_SCRATCH_DIR", str(tmp_path / "scratch"))
    monkeypatch.setattr(launcher, "start", lambda *a, **k: pytest.fail("the server was started"))
    with pytest.raises(home.WorkTreeRefusal, match=f"{chat / name} resolves to"):
        launcher.refuse_work_tree()
    assert ayl.main(["ui"]) == 1
    assert f"{chat / name} resolves to" in capsys.readouterr().err
    assert (repo / "history.db").read_bytes() == b""
    monkeypatch.setenv(OVERRIDE, "1")
    launcher.refuse_work_tree()
    assert capsys.readouterr().err.count(NOTE + "the web chat's database") == 1


@pytest.mark.parametrize("planted", ["a link into a checkout", "a dangling link",
                                     "a hard link to a checkout file"])
def test_the_auth_secret_is_never_read_or_chmodded_through_a_link_or_a_second_name(
        tmp_path, planted):
    """Found in review: the web chat minted its auth secret if the name did
    not exist, then chmodded it and read it as the key that signs every
    login token, both following a link at the name: a link into a checkout
    had that file's mode changed and its text taken as the key, and a
    dangling one failed with FileExistsError. A link or a second name at it
    is now refused, with the file it reaches left as it was."""
    repo = work_tree(tmp_path / "notes")
    tracked = repo / "key.txt"
    tracked.write_text("not a secret\n", encoding="utf-8")
    tracked.chmod(0o644)
    chat = tmp_path / "outside" / ".chainlit"
    chat.mkdir(parents=True)
    if planted == "a link into a checkout":
        (chat / "auth-secret").symlink_to(tracked)
    elif planted == "a dangling link":
        (chat / "auth-secret").symlink_to(repo / "missing")
    else:
        os.link(tracked, chat / "auth-secret")
    with pytest.raises(RuntimeError, match="a new one is made at the next start"):
        launcher.auth_secret(chat)
    assert tracked.read_text(encoding="utf-8") == "not a secret\n"
    assert tracked.stat().st_mode & 0o777 == 0o644
    assert not (repo / "missing").exists()


def test_the_auth_secret_is_minted_private_once_and_read_back(tmp_path):
    """The other half: a missing secret is minted at 0600 and the same key is
    read on every later start, its mode put back if it drifted."""
    chat = tmp_path / ".chainlit"
    chat.mkdir()
    first = launcher.auth_secret(chat)
    assert len(first) == 64 and (chat / "auth-secret").stat().st_mode & 0o777 == 0o600
    (chat / "auth-secret").chmod(0o644)
    assert launcher.auth_secret(chat) == first
    assert (chat / "auth-secret").stat().st_mode & 0o777 == 0o600


# --- the demo library and its cache --------------------------------------------

@pytest.fixture
def demo_run(monkeypatch):
    """The demo build's script, with the globals `main` sets for a --cache-dir
    run put back after the test."""
    from test_ingest_demo_ledger import demo

    for name in ("RAW_DIR", "PREPARED_DIR", "WRITE_TOC", "VERIFY_CHECKSUMS", "CACHE_NAMED"):
        monkeypatch.setattr(demo, name, getattr(demo, name))
    return demo


def test_a_prepare_stage_is_not_refused_over_an_index_it_never_opens(tmp_path, monkeypatch,
                                                                     demo_run):
    """Found by the merge gate: `--stage prepare-canaries --cache-dir <outside>`
    was refused because LIBRARY_DB_PATH named a folder inside a work tree,
    though the stage writes the cache and never opens the index. The index's
    guard now runs for the stages that open it, and the cache keeps its own
    check; a stage that does open the index is still refused."""
    index = work_tree(tmp_path / "repo") / "unused-index"
    use_choice(monkeypatch, config.DbPathChoice(index, 1, "LIBRARY_DB_PATH is set"))
    cache = tmp_path / "cache"
    demo_run.main(["--stage", "prepare-canaries", "--cache-dir", str(cache)])
    assert {path.name for path in (cache / "prepared").iterdir()} == {
        "canary-injection.json", "canary-authz.json"}
    assert not index.exists()
    with pytest.raises(SystemExit, match="inside the git work tree"):
        demo_run.main(["--stage", "stamp-meta", "--cache-dir", str(cache)])


@pytest.mark.parametrize("where", [init_cmd.demo_path, init_cmd.demo_cache])
def test_demo_index_and_cache_inside_a_work_tree_are_refused_and_pass_with_the_override(
        tmp_path, monkeypatch, capsys, where):
    repo = work_tree(tmp_path / "repo")
    monkeypatch.setattr(config, "AYL_HOME", repo / "ayl")
    with pytest.raises(home.WorkTreeRefusal, match="Set AYL_HOME to a folder outside"):
        where()
    monkeypatch.setenv(OVERRIDE, "1")
    assert where().parent == (repo / "ayl").resolve() / "demo"
    assert capsys.readouterr().err.count(NOTE + "the demo library at") == 1


# --- write_private: config.env, the local cards --------------------------------

def test_write_private_inside_a_work_tree_is_refused_and_passes_with_the_override(
        tmp_path, monkeypatch, capsys):
    repo = work_tree(tmp_path / "repo")
    folder = repo / "ayl"
    folder.mkdir()
    with pytest.raises(home.WorkTreeRefusal):
        home.write_private(folder / "config.env", "X=1\n")
    assert list(folder.iterdir()) == []
    monkeypatch.setenv(OVERRIDE, "1")
    home.write_private(folder / "config.env", "X=1\n")
    assert (folder / "config.env").read_text(encoding="utf-8") == "X=1\n"
    assert capsys.readouterr().err.count(NOTE) == 1


def test_write_private_judges_the_folder_it_opened_before_making_anything_there(
        tmp_path, monkeypatch):
    """Found in review: `write_private` judged the folder's resolved path,
    opened it, and made its temporary file there before judging again, so a
    folder on the path swapped for a link into a work tree between the check
    and the open had the file made inside the work tree, if only until the
    re-check removed it. The folder the descriptor holds is now judged right
    after the open, before anything is made in it."""
    repo = work_tree(tmp_path / "notes")
    (repo / "inner").mkdir()
    (tmp_path / "outer" / "inner").mkdir(parents=True)
    checked = (tmp_path / "outer" / "inner").resolve()
    real_open, made = os.open, []

    def opening(path, flags, *args, **kwargs):
        if flags & getattr(os, "O_DIRECTORY", 0) and Path(path) == checked:
            (tmp_path / "outer").rename(tmp_path / "outer-aside")
            (tmp_path / "outer").symlink_to(repo, target_is_directory=True)
        elif flags & os.O_CREAT:
            made.append(path)
        return real_open(path, flags, *args, **kwargs)
    monkeypatch.setattr(os, "open", opening)
    with pytest.raises(home.WorkTreeRefusal, match="inside the git work tree"):
        home.write_private(tmp_path / "outer" / "inner" / "config.env", "X=1\n")
    monkeypatch.undo()
    assert made == [], "nothing was made in the folder that was opened"
    assert list((repo / "inner").iterdir()) == []


def test_write_private_re_check_honours_the_override_the_same_way(tmp_path, monkeypatch):
    """The folder turns into a work tree between the write and the rename:
    refused without the override, let through with it."""
    folder = tmp_path / "ayl"
    folder.mkdir()

    def becomes_a_work_tree(path):
        (path.parent / ".git").mkdir(exist_ok=True)
    monkeypatch.setattr(home, "_before_replace", becomes_a_work_tree)
    with pytest.raises(RuntimeError, match="changed while"):
        home.write_private(folder / "card.md", "text\n")
    assert sorted(p.name for p in folder.iterdir()) == [".git"]
    (folder / ".git").rmdir()
    monkeypatch.setenv(OVERRIDE, "1")
    home.write_private(folder / "card.md", "text\n")
    assert (folder / "card.md").read_text(encoding="utf-8") == "text\n"


def test_write_private_never_lands_under_its_forbidden_root_whatever_the_override_says(
        tmp_path, monkeypatch):
    repo = work_tree(tmp_path / "repo")
    monkeypatch.setenv(OVERRIDE, "1")
    with pytest.raises(RuntimeError, match="where it is never written"):
        home.write_private(repo / "card.md", "text", "cards", forbid_under=repo)
    assert not (repo / "card.md").exists()
    (tmp_path / "out").mkdir()
    home.write_private(tmp_path / "out" / "card.md", "text", "cards", forbid_under=repo)
    assert (tmp_path / "out" / "card.md").read_text(encoding="utf-8") == "text"


def test_a_symlinked_file_is_refused_whatever_the_override_says(tmp_path, monkeypatch, allow):
    repo = work_tree(tmp_path / "repo")
    folder = tmp_path / "ayl"
    folder.mkdir()
    (folder / "card.md").symlink_to(repo / "card.md")
    with pytest.raises(RuntimeError, match="symlink"):
        home.private_file(folder / "card.md")
    with pytest.raises(RuntimeError, match="symlink"):
        home.write_private(folder / "card.md", "leak\n")
    assert not (repo / "card.md").exists()


def test_config_env_of_ayl_init_inside_a_work_tree_passes_with_the_override(
        tmp_path, monkeypatch, capsys):
    """`ayl init` step 4 writes `$AYL_HOME/config.env` through `write_private`."""
    repo = work_tree(tmp_path / "repo")
    monkeypatch.setattr(config, "AYL_HOME", repo / "ayl")
    with pytest.raises(home.WorkTreeRefusal):
        home.private_dir()
    monkeypatch.setenv(OVERRIDE, "1")
    home.private_dir().mkdir(parents=True)
    home.write_private(home.ayl_home() / "config.env", "LLM_BACKEND=ollama\n")
    assert (repo / "ayl" / "config.env").is_file()


def test_ayl_init_with_ayl_home_inside_a_work_tree_runs_end_to_end_with_the_override(
        machine, capsys, monkeypatch):
    """The override halves of config.env, the default index (step 5) and the
    demo library, through one whole `ayl init --demo` run, the way
    tests/test_ayl_init.py runs it: the model pulls, the demo build and the
    closing check are that file's stand-ins, so nothing reaches the network or
    a model. Without the override the same run is refused and writes nothing
    under AYL_HOME."""
    repo = work_tree(machine.tmp / "notes")
    ayl_home = repo / "ayl"
    machine.home = ayl_home                 # where the demo build stand-in expects its cache
    monkeypatch.setattr(config, "AYL_HOME", ayl_home)
    monkeypatch.setattr(config, "HOME_CONFIG", ayl_home / "config.env")
    use_choice(monkeypatch, config.DbPathChoice(ayl_home / "index", 3,
                                                "the default under AYL_HOME"))
    machine.check_status = 0
    assert run_init("--demo") != 0
    assert "would land in a checkout" in capsys.readouterr().err
    assert not ayl_home.exists()
    assert machine.builds == []
    monkeypatch.setenv(OVERRIDE, "1")
    assert run_init("--demo") == 0
    err = capsys.readouterr().err
    assert "would land in a checkout" not in err
    assert (ayl_home / "config.env").is_file()
    assert machine.builds == [(ayl_home / "demo" / "index", "ollama", False)]
    for what in ("the index at", "the demo library at", "files that may never be shared at"):
        assert err.count(NOTE + what) == 1, what


@pytest.mark.parametrize("found", ["configured", "the clone's own"])
def test_ayl_init_never_opens_an_old_index_it_refuses(machine, capsys, monkeypatch, found):
    """Step 5 refuses an old `data/lancedb` inside a work tree, and must not
    then open it to see whether it is a demo library: neither the configured
    one (clause 2) nor the clone's own, found separately. Both are populated
    — a finished demo library, which an opened one would be reported as —
    and every LanceDB connection into the work tree fails the test."""
    # the clone `ayl init` runs from (REPO_ROOT) is the work tree in the second case
    repo = work_tree(machine.tmp / "checkout" if found == "configured" else machine.clone)
    old = repo / "data" / "lancedb"
    demo_library(old, STARTER)
    if found == "configured":
        use_choice(monkeypatch, config.DbPathChoice(old, 2, "clause two"))
    real_connect = init_cmd.lancedb.connect

    def connect(uri, *args, **kwargs):
        assert not Path(uri).resolve().is_relative_to(repo.resolve()), f"connected to {uri}"
        return real_connect(uri, *args, **kwargs)
    monkeypatch.setattr(init_cmd.lancedb, "connect", connect)
    run_init("--dry-run", "--no-demo")
    out = capsys.readouterr().out
    assert "it holds only the demo corpus" not in out
    monkeypatch.setenv(OVERRIDE, "1")
    monkeypatch.setattr(init_cmd.lancedb, "connect", real_connect)
    run_init("--dry-run", "--no-demo")
    assert "it holds only the demo corpus" in capsys.readouterr().out


def test_local_cards_inside_a_work_tree_are_refused_and_pass_with_the_override(
        tmp_path, monkeypatch, capsys):
    """The engineer's shelf's local cards (`scripts/fetch_tech_shelf.py`) go
    through the same check, and in a work tree other than this repository the
    same override lets them through."""
    shelf = _load_shelf()
    work = {"id": "demo-work", "cards": "local"}
    repo = work_tree(tmp_path / "repo")
    monkeypatch.setattr(config, "AYL_HOME", repo / "ayl")
    with pytest.raises(home.WorkTreeRefusal):
        shelf.local_cards_dir()
    with pytest.raises(home.WorkTreeRefusal):
        shelf.card_path(work)
    monkeypatch.setenv(OVERRIDE, "1")
    path = shelf.card_path(work)
    assert path == (repo / "ayl").resolve() / "cards" / "tech" / "demo-work.md"
    path.parent.mkdir(parents=True)
    shelf.write_card(work, path, "# card\n")
    assert path.read_text(encoding="utf-8") == "# card\n"
    assert capsys.readouterr().err.count(NOTE + "the local cards at") == 1


@pytest.mark.parametrize("override", ["", "1"], ids=["without the override", "with it"])
def test_a_local_card_inside_this_repository_is_refused_whatever_the_override_says(
        monkeypatch, override):
    """The licence boundary is the repository: no model-written card of a
    NoDerivatives work is ever written inside THIS repository's tree. The
    override is the reader's consent about their own text and does not reach
    it. The licence sentence comes first either way: without the override the
    shared check would otherwise advise setting it, which could only lead
    here. The path inside is only named; the refusal comes before anything
    exists there."""
    shelf = _load_shelf()
    work = {"id": "demo-work", "cards": "local"}
    inside = shelf.REPO / ".scratch-test-ayl"
    assert not inside.exists()
    monkeypatch.setattr(config, "AYL_HOME", inside)
    monkeypatch.setenv(OVERRIDE, override)
    with pytest.raises(RuntimeError, match="the licence boundary is the repository") as refused:
        shelf.card_path(work)
    # The licence check refused, not the shared one and its advice.
    assert not isinstance(refused.value, home.WorkTreeRefusal)
    assert f"{OVERRIDE}=1 does not apply" in str(refused.value)
    with pytest.raises(RuntimeError, match="the licence boundary is the repository"):
        shelf.write_card(work, inside / "cards" / "tech" / "demo-work.md", "# card\n")
    assert not inside.exists()


@pytest.mark.parametrize("when", ["before the writer", "before the rename"])
def test_a_card_folder_link_retargeted_into_this_repository_is_refused_by_the_writer(
        tmp_path, monkeypatch, when):
    """The licence check and the writer judge the same folder. The card
    folder is a link outside any work tree when `card_path` and the shelf's
    own check pass, and is retargeted into the shelf's repository afterwards —
    just before the writer opens it, or between the write and the rename. With
    the override set, the writer still refuses it, and nothing lands in the
    repository."""
    shelf = _load_shelf()
    repository = work_tree(tmp_path / "shelf-checkout")
    monkeypatch.setattr(shelf, "REPO", repository)
    inside = repository / "cards-here"
    inside.mkdir()
    outside = tmp_path / "outside-cards"
    outside.mkdir()
    ayl_home = tmp_path / "ayl"
    (ayl_home / "cards").mkdir(parents=True)
    link = ayl_home / "cards" / "tech"
    link.symlink_to(outside, target_is_directory=True)
    monkeypatch.setattr(config, "AYL_HOME", ayl_home)
    monkeypatch.setenv(OVERRIDE, "1")
    work = {"id": "demo-work", "cards": "local"}
    path = shelf.card_path(work)

    def retarget(*_):
        link.unlink()
        link.symlink_to(inside, target_is_directory=True)
    if when == "before the writer":
        real = home.write_private

        def swapped(*args, **kwargs):
            retarget()
            return real(*args, **kwargs)
        monkeypatch.setattr(home, "write_private", swapped)
    else:
        monkeypatch.setattr(home, "_before_replace", retarget)
    with pytest.raises(RuntimeError, match="Nothing was written"):
        shelf.write_card(work, path, "# card\n")
    assert list(inside.iterdir()) == [] and list(outside.iterdir()) == []


def git_repository_with_a_linked_worktree(tmp_path, main_name: str = "shelf-main"
                                          ) -> tuple[Path, Path]:
    """A real repository with one commit, and a linked worktree of it made by
    `git worktree add`: the main checkout's `.git` is a directory, the
    linked one's a file naming `.git/worktrees/<name>`, whose `commondir`
    leads back. The user's hooks and signing are switched off for the one
    commit, which a worktree needs."""
    main, linked = tmp_path / main_name, tmp_path / "shelf-linked"
    quiet = ["-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false",
             "-c", "user.name=test", "-c", "user.email=test@example.invalid"]
    subprocess.run(["git", "init", "-q", str(main)], check=True)
    subprocess.run(["git", *quiet, "-C", str(main), "commit", "-q", "--allow-empty", "-m", "x"],
                   check=True)
    subprocess.run(["git", *quiet, "-C", str(main), "worktree", "add", "-q", "--detach",
                    str(linked), "HEAD"], check=True)
    assert (linked / ".git").is_file()
    return main, linked


@pytest.mark.parametrize("runs_from", ["the main checkout", "the linked worktree"])
@pytest.mark.parametrize("override", ["", "1"], ids=["without the override", "with it"])
def test_a_local_card_in_another_work_tree_of_this_repository_is_refused(
        tmp_path, monkeypatch, runs_from, override):
    """Found by the merge gate: the licence check compared the card's path
    with the checkout the script runs from only, so `AYL_HOME` in a sibling
    made by `git worktree add` — or the main checkout, seen from a linked
    worktree — passed, with the override, and the card landed in a work tree
    that commits into and publishes from the same repository. Both checks,
    the shelf's and the writer's, now tell the repository by the git
    directory its work trees share."""
    shelf = _load_shelf()
    main, linked = git_repository_with_a_linked_worktree(tmp_path)
    here, there = (main, linked) if runs_from == "the main checkout" else (linked, main)
    monkeypatch.setattr(shelf, "REPO", here)
    monkeypatch.setattr(config, "AYL_HOME", there / "ayl")
    monkeypatch.setenv(OVERRIDE, override)
    work = {"id": "demo-work", "cards": "local"}
    with pytest.raises(RuntimeError, match="the licence boundary is the repository"):
        shelf.card_path(work)
    target = there / "ayl" / "cards" / "tech" / "demo-work.md"
    with pytest.raises(RuntimeError, match="the licence boundary is the repository"):
        shelf.write_card(work, target, "# card\n")
    # The writer's own check, without the shelf's in front of it.
    target.parent.mkdir(parents=True)
    monkeypatch.setenv(OVERRIDE, "1")
    with pytest.raises(RuntimeError, match="where it is never written"):
        home.write_private(target, "# card\n", "cards", forbid_under=here)
    assert not target.exists()


def _case_variant(path: Path) -> Path:
    """`path` with the case of its last component swapped."""
    return path.with_name(path.name.swapcase())


@pytest.mark.parametrize("spelled", ["the repository", "its linked worktree"])
def test_a_local_card_is_refused_in_this_repository_spelled_in_another_case(
        tmp_path, monkeypatch, spelled):
    """Found in review: `in_repository` compared path strings, so on a
    case-insensitive file system — macOS's default — the shelf run by a path
    in another case (`.../Shelf-Main` for `.../shelf-main`) did not see its
    own tree, and with the override set a local card of a NoDerivatives work
    landed in the repository. Folders are compared by identity now (device
    and inode), the repository root and the shared git directory alike, in
    the shelf's own check and in the writer's."""
    main, linked = git_repository_with_a_linked_worktree(tmp_path)
    variant = _case_variant(main)
    if not variant.exists():
        pytest.skip("the temp file system is case-sensitive: no other spelling reaches it")
    shelf = _load_shelf()
    monkeypatch.setattr(shelf, "REPO", variant)
    there = main if spelled == "the repository" else linked
    monkeypatch.setattr(config, "AYL_HOME", there / "ayl")
    monkeypatch.setenv(OVERRIDE, "1")
    work = {"id": "demo-work", "cards": "local"}
    with pytest.raises(RuntimeError, match="the licence boundary is the repository"):
        shelf.card_path(work)
    target = there / "ayl" / "cards" / "tech" / "demo-work.md"
    target.parent.mkdir(parents=True)
    with pytest.raises(RuntimeError, match="where it is never written"):
        home.write_private(target, "# card\n", "cards", forbid_under=variant)
    assert not target.exists()
    assert home.in_repository(main / "x" / "card.md", variant)
    assert home.in_repository(linked / "card.md", variant)
    assert home.in_repository(_case_variant(linked) / "card.md", main)


def test_the_repository_is_told_by_identity_not_by_its_spelling(tmp_path):
    """The same rule without a case-insensitive file system: a symlinked
    alias of the repository root, and a folder nested in a linked worktree,
    are this repository; another clone at a path that differs by nothing
    but a component is not."""
    main, linked = git_repository_with_a_linked_worktree(tmp_path)
    alias = tmp_path / "alias"
    alias.symlink_to(main, target_is_directory=True)
    assert home.in_repository(alias / "deep" / "card.md", main)
    assert home.in_repository(main / "deep" / "card.md", alias)
    assert home.in_repository(linked / "a" / "b" / "card.md", alias)
    other = tmp_path / "other"
    subprocess.run(["git", "init", "-q", str(other)], check=True)
    assert not home.in_repository(other / "card.md", main)
    assert not home.in_repository(tmp_path / "nowhere" / "card.md", main)


def test_a_local_card_in_an_unrelated_repository_passes_with_the_override(tmp_path, monkeypatch,
                                                                          capsys):
    """The other half: a work tree of another repository is the reader's own,
    and the override lets a local card through there, from either kind of
    checkout of the shelf's repository."""
    shelf = _load_shelf()
    main, linked = git_repository_with_a_linked_worktree(tmp_path)
    other = tmp_path / "notes"
    subprocess.run(["git", "init", "-q", str(other)], check=True)
    monkeypatch.setattr(config, "AYL_HOME", other / "ayl")
    monkeypatch.setenv(OVERRIDE, "1")
    work = {"id": "demo-work", "cards": "local"}
    for checkout in (main, linked):
        monkeypatch.setattr(shelf, "REPO", checkout)
        path = shelf.card_path(work)
        path.parent.mkdir(parents=True, exist_ok=True)
        shelf.write_card(work, path, f"# card from {checkout.name}\n")
        assert path.read_text(encoding="utf-8") == f"# card from {checkout.name}\n"
    assert capsys.readouterr().err.count(NOTE + "the local cards at") == 1


def _a_card(folder: Path, kind: str) -> Path:
    """A card the cards stage reads, with the `card_kind:` the shelf writes."""
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "demo-work.md"
    path.write_text(f"---\ncard_kind: {kind}\n---\n# A Work — Someone\n\n## Plot\n\n- a thing\n",
                    encoding="utf-8")
    return path


@pytest.fixture
def a_shelf_repository(tmp_path, monkeypatch):
    """The ingest script with its repository moved to a work tree under
    tmp_path and an embedder that fails the test if it is ever reached: a
    refusal comes before anything is embedded or opened."""
    from test_ingest_demo_ledger import demo

    repository = work_tree(tmp_path / "shelf-checkout")
    monkeypatch.setattr(demo, "REPO", repository)

    def no_embedder(backend):
        raise AssertionError("the cards were about to be embedded")
    monkeypatch.setattr(demo, "get_embedder", no_embedder)
    return demo, repository


@pytest.mark.parametrize("override", ["", "1"], ids=["without the override", "with it"])
@pytest.mark.parametrize("card", ["says card_kind local", "read from outside the repository"])
def test_a_local_card_is_never_ingested_into_an_index_in_this_repository(
        tmp_path, monkeypatch, a_shelf_repository, override, card):
    """Found by the first-pass review: the shelf refuses a local card FILE in
    this repository, but `ingest_demo_corpus.py --stage cards --cards-dir
    $AYL_HOME/cards/tech` with LIBRARY_DB_PATH inside it, and the override
    set, wrote the card's text into an index there. An index row is the
    card's text as much as the file is, so the licence rule is judged at the
    index too, whatever the override says; and the message names the setting,
    not the index's path or the cards'."""
    demo, repository = a_shelf_repository
    index = repository / "data" / "lancedb"
    monkeypatch.setattr(demo, "DB_PATH", index)
    monkeypatch.setenv(OVERRIDE, override)
    if card == "says card_kind local":
        cards = _a_card(repository / "corpus-tech" / "cards", "local").parent
    else:
        cards = _a_card(tmp_path / "ayl" / "cards" / "tech", "shared").parent
    with pytest.raises(SystemExit) as refused:
        demo.ingest_cards_table("ollama", [cards])
    message = str(refused.value.code)
    assert "the licence boundary is the repository" in message
    assert f"{OVERRIDE}=1 does not apply" in message and "LIBRARY_DB_PATH" in message
    assert str(tmp_path) not in message
    assert not index.exists()


@pytest.mark.parametrize("spelled", ["expanded", "literal"])
def test_a_tilde_index_is_judged_in_both_of_its_folders_for_local_cards(
        tmp_path, monkeypatch, a_shelf_repository, spelled):
    """LIBRARY_DB_PATH keeps a leading `~` literal: `lancedb.connect` opens it
    under $HOME, a file operation under the working directory. Either one in
    this repository refuses, as `config.refuse_index_in_work_tree` judges it."""
    demo, repository = a_shelf_repository
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.setenv("HOME", str(repository if spelled == "expanded" else elsewhere))
    monkeypatch.chdir(elsewhere if spelled == "expanded" else repository)
    monkeypatch.setattr(demo, "DB_PATH", Path("~") / "index")
    monkeypatch.setenv(OVERRIDE, "1")
    cards = _a_card(tmp_path / "ayl" / "cards" / "tech", "local").parent
    with pytest.raises(SystemExit, match="the licence boundary is the repository"):
        demo.ingest_cards_table("ollama", [cards])
    assert not (repository / "index").exists() and not (repository / "~").exists()


@pytest.mark.parametrize("swap", ["the alias is retargeted", "a folder on its path is replaced"])
def test_the_cards_stage_writes_the_index_it_checked_not_the_one_a_swap_names(
        tmp_path, monkeypatch, a_shelf_repository, swap):
    """Found by the merge gate: the cards stage judged LIBRARY_DB_PATH for the
    licence rule, embedded the cards, then opened the setting's path again,
    so an alias retargeted into this repository meanwhile received a local
    card's text. The stage now resolves the index once and locks, judges and
    writes that folder; a folder on its resolved path replaced meanwhile is
    refused, since the folder judged is not the one a write would reach."""
    demo, repository = a_shelf_repository
    monkeypatch.setenv(OVERRIDE, "1")
    if swap == "the alias is retargeted":
        outside = tmp_path / "external-index"
        outside.mkdir()
        named = tmp_path / "alias"
        named.symlink_to(outside)
    else:
        outside = tmp_path / "outer" / "index"
        outside.mkdir(parents=True)
        named = outside
    monkeypatch.setattr(demo, "DB_PATH", named)
    use_choice(monkeypatch, config.DbPathChoice(named, 1, "LIBRARY_DB_PATH is set"))
    monkeypatch.setattr(demo, "CARDS_DIR", repository / "corpus" / "cards")    # its --help
    cards = _a_card(tmp_path / "ayl" / "cards" / "tech", "local").parent

    import lancedb
    from test_ingest_demo_ledger import FakeEmbedder

    def retarget(backend):
        if swap == "the alias is retargeted":
            (repository / "index").mkdir()
            named.unlink()
            named.symlink_to(repository / "index")
        else:
            (tmp_path / "outer").rename(tmp_path / "outer-moved")
            (tmp_path / "outer").symlink_to(repository)
        return FakeEmbedder()
    monkeypatch.setattr(demo, "get_embedder", retarget)
    if swap == "the alias is retargeted":
        demo.main(["--stage", "cards", "--backend", "ollama", "--cards-dir", str(cards)])
        assert "cards_ollama" in lancedb.connect(outside).table_names()
    else:
        with pytest.raises(SystemExit, match="was replaced while they were embedded"):
            demo.main(["--stage", "cards", "--backend", "ollama", "--cards-dir", str(cards)])
    landed = [path for path in repository.rglob("*") if ".git" not in path.parts]
    assert landed in ([], [repository / "index"])


def test_the_cards_stage_says_the_licence_rule_before_the_shared_refusal(
        tmp_path, monkeypatch, a_shelf_repository):
    """Without the override, the index inside a work tree would first be
    refused by the shared check, which advises setting the override; for local
    cards that could only lead to the licence refusal. So `main` says the
    licence rule first, as the shelf's own check does."""
    demo, repository = a_shelf_repository
    monkeypatch.setattr(demo, "DB_PATH", repository / "data" / "lancedb")
    monkeypatch.setattr(demo, "CARDS_DIR", repository / "corpus" / "cards")    # its --help

    def shared_check():
        raise AssertionError("the shared check came first")
    monkeypatch.setattr(demo, "confirm_db_path", shared_check)
    cards = _a_card(tmp_path / "ayl" / "cards" / "tech", "local").parent
    with pytest.raises(SystemExit, match="the licence boundary is the repository"):
        demo.main(["--stage", "cards", "--cards-dir", str(cards)])


def test_committed_cards_into_this_repository_and_local_ones_elsewhere_pass(
        tmp_path, monkeypatch, a_shelf_repository):
    """The other half: a committed card read from inside the repository is no
    local card, and a local card into an index outside it is the reader's own
    business; neither is refused by the licence rule."""
    demo, repository = a_shelf_repository
    shared = _a_card(repository / "corpus-tech" / "cards", "shared")
    structure = _a_card(repository / "corpus" / "cards", "structure")
    local = _a_card(tmp_path / "ayl" / "cards" / "tech", "local")
    monkeypatch.setattr(demo, "DB_PATH", repository / "data" / "lancedb")
    assert demo.refuse_local_cards_in_this_repository([shared, structure]) is None
    monkeypatch.setattr(demo, "DB_PATH", tmp_path / "ayl-tech")
    assert demo.refuse_local_cards_in_this_repository([shared, structure, local]) is None


def test_the_repository_a_work_tree_belongs_to_is_its_shared_git_directory(tmp_path):
    """`home.git_common_dir` and `home.in_repository` on the layouts git
    makes: a main checkout, a linked worktree, a submodule-like `.git` file
    with no `commondir`, and a folder in no repository."""
    main, linked = git_repository_with_a_linked_worktree(tmp_path)
    assert home.git_common_dir(main) == home.git_common_dir(linked) == (main / ".git").resolve()
    alone = work_tree(tmp_path / "alone", "file")        # gitdir: /somewhere/else/...
    assert home.git_common_dir(alone) == Path("/somewhere/else/.git/worktrees/x").resolve()
    assert home.git_common_dir(tmp_path / "plain") is None
    assert home.in_repository(linked / "deep" / "card.md", main)
    assert home.in_repository(main / "card.md", linked)
    assert home.in_repository(main / ".git" / "worktrees" / "x", linked)
    assert not home.in_repository(alone / "card.md", main)
    assert not home.in_repository(tmp_path / "plain" / "card.md", main)


@pytest.mark.parametrize("main_name", ["shelf\u2028main", "shelf\u2029main", "shelf\x85main",
                                       "shelf\x0bmain", "shelf-main "],
                         ids=["line-separator", "paragraph-separator", "next-line",
                              "vertical-tab", "trailing-space"])
def test_a_linked_worktree_is_told_by_the_path_git_follows(tmp_path, monkeypatch, main_name):
    """Found by the merge gate: the `.git` file of a linked worktree was cut
    by `splitlines()`, which splits at U+2028 and other characters a
    folder's name may hold, and stripped of spaces git keeps — so with the
    main checkout in such a folder, a sibling made by `git worktree add`
    named a different git directory, counted as another repository, and the
    override let a local card into it. Git takes off only the trailing line
    end; so does `home.git_common_dir` now. A real worktree, made by git in
    a folder with that name: the check is refused and the card not
    written."""
    main, linked = git_repository_with_a_linked_worktree(tmp_path, main_name)
    assert main_name in (linked / ".git").read_text(encoding="utf-8")
    assert home.git_common_dir(linked) == home.git_common_dir(main) == (main / ".git").resolve()
    assert home.in_repository(linked / "ayl" / "cards" / "tech" / "card.md", main)
    assert home.in_repository(main / "card.md", linked)
    shelf = _load_shelf()
    monkeypatch.setattr(shelf, "REPO", main)
    monkeypatch.setattr(config, "AYL_HOME", linked / "ayl")
    monkeypatch.setenv(OVERRIDE, "1")
    with pytest.raises(RuntimeError, match="the licence boundary is the repository"):
        shelf.card_path({"id": "demo-work", "cards": "local"})


@pytest.mark.parametrize("held, parsed", [
    (b"gitdir: {d}\r\n", True), (b"gitdir: {d}", True), (b"gitdir: {d}\n\n\r", True),
    (b"gitdir: {d}\x00ignored\n", True), (b"gitdir:{d}\n", False), (b"gitdir: \n", False),
    (b"Gitdir: {d}\n", False), (b"\ngitdir: {d}\n", False)],
    ids=["crlf", "no-line-end", "several-line-ends", "nul", "no-space", "no-path",
         "capital", "blank-first-line"])
def test_a_git_file_is_parsed_the_way_git_parses_it(tmp_path, held, parsed):
    """`gitdir: ` with its one space, then the path to the end of the file,
    less the trailing `\r` and `\n` and anything after a NUL — git's
    `read_gitfile`. Anything else is no work tree to git, and none here.
    The `commondir` file is read the same way: here its path ends in a
    space and holds a U+2028, and it is absolute."""
    common = tmp_path / "common \u2028dir "
    common.mkdir()
    gitdir = tmp_path / "meta\u2028dir"
    gitdir.mkdir()
    (gitdir / "commondir").write_bytes(os.fsencode(str(common)) + b"\r\n")
    tree = tmp_path / "tree"
    tree.mkdir()
    (tree / ".git").write_bytes(held.replace(b"{d}", os.fsencode(str(gitdir))))
    assert home.git_common_dir(tree) == (common.resolve() if parsed else None)


# --- no refusal or notice prints a protected value ------------------------------

@pytest.fixture
def canary(monkeypatch):
    """A protected value, made at run time, held by a variable whose name
    carries TOKEN: what a `.env` interpolating `${...}` into AYL_HOME or a path
    variable would put into the paths these lines print. Compared, never
    printed: each test only asserts it is absent."""
    import secrets

    value = "cnry" + secrets.token_hex(6)
    monkeypatch.setenv("AYL_TEST_CANARY_TOKEN", value)
    return value


@pytest.mark.parametrize("kind", [*home.OVERRIDES])
def test_a_refusal_and_its_override_line_never_print_a_protected_value(
        tmp_path, monkeypatch, capsys, canary, kind):
    """Found by the first-pass review: the refusal and the override's line
    printed the configured path as it was, before anything else could judge
    it. Both now go through `home.screened`, and print a fixed line naming the
    kind of file and its setting when the path holds a protected value."""
    folder = work_tree(tmp_path / f"notes-{canary}") / "x"
    with pytest.raises(home.WorkTreeRefusal) as refused:
        home.refuse_in_work_tree(folder, kind)
    message = str(refused.value)
    assert canary not in message
    assert home.HIDDEN in message and f"Or set {OVERRIDE}=1" in message
    variable = home.OVERRIDES[kind][1]
    assert variable is None or f"Set {variable}" in message
    monkeypatch.setenv(OVERRIDE, "1")
    home.refuse_in_work_tree(folder, kind)
    err = capsys.readouterr().err
    assert canary not in err
    assert err.count(NOTE) == 1 and home.HIDDEN in err


def test_a_protected_value_in_the_raw_setting_hides_the_path_made_from_it(
        tmp_path, monkeypatch, canary):
    """The printed path is normalised; the raw setting is not. `..` drops the
    folder that held the value from the path, so the raw AYL_HOME is judged as
    well, as `init_cmd.held_back` judges a line by what it was made from."""
    tree = work_tree(tmp_path / "notes")
    raw = f"{tree}/{canary}/../ayl"
    monkeypatch.setenv("AYL_HOME", raw)
    resolved = Path(raw).resolve() / "scratch"
    assert canary not in str(resolved)
    with pytest.raises(home.WorkTreeRefusal) as refused:
        home.refuse_in_work_tree(resolved, "scratch")
    assert home.HIDDEN in str(refused.value) and "ASK_SCRATCH_DIR" in str(refused.value)


def test_a_pinned_scratchpad_keeps_its_inode_number_until_it_is_forgotten(tmp_path):
    """Found by CI on Linux: a scratchpad removed and made again at its name
    was taken for the one the question created, because ext4 gives a freed
    inode number to the next file made, and the pin was the device and inode
    alone (APFS never reuses one so soon, so macOS passed). A descriptor of
    the file is now held while it is pinned: removed, the file still exists,
    so no other file can be given its number, and an append to a new file
    at the name is refused. `forget_scratchpad` closes it."""
    pads = tmp_path / "pads"
    pads.mkdir()
    pad = home.create_scratchpad(pads, "question.md")
    held = home._scratchpads[str(pad)][3]
    pad.unlink()
    assert os.fstat(held).st_nlink == 0, "the removed file lives on through the descriptor"
    pad.write_text("another file\n", encoding="utf-8")
    assert os.stat(pad).st_ino != os.fstat(held).st_ino
    with pytest.raises(OSError, match="is no longer the scratchpad"):
        home.append_scratchpad(pad, "a passage\n")
    assert pad.read_text(encoding="utf-8") == "another file\n"
    home.forget_scratchpad(pad)
    with pytest.raises(OSError):
        os.fstat(held)


def test_the_file_level_refusals_never_print_a_protected_value(tmp_path, monkeypatch, canary):
    """`private_file`'s link refusal, `write_private`'s two refusals (the
    forbidden root, and the folder that changed before the rename), and a
    scratchpad replaced between two writes: each names its file through the
    same screen."""
    folder = tmp_path / f"ayl-{canary}"
    folder.mkdir()
    (folder / "linked.md").symlink_to(tmp_path / "elsewhere.md")
    with pytest.raises(RuntimeError, match="is a symlink") as refused:
        home.private_file(folder / "linked.md", "cards")
    assert canary not in str(refused.value)

    repo = work_tree(tmp_path / f"repo-{canary}")
    monkeypatch.setenv(OVERRIDE, "1")
    with pytest.raises(RuntimeError, match="where it is never written") as refused:
        home.write_private(repo / "card.md", "text", "cards", forbid_under=repo)
    assert canary not in str(refused.value)
    monkeypatch.setenv(OVERRIDE, "")

    def becomes_a_work_tree(path):
        (path.parent / ".git").mkdir(exist_ok=True)
    monkeypatch.setattr(home, "_before_replace", becomes_a_work_tree)
    with pytest.raises(RuntimeError, match="changed while") as refused:
        home.write_private(folder / "card.md", "text\n")
    assert canary not in str(refused.value)
    monkeypatch.setattr(home, "_before_replace", None)

    pads = tmp_path / f"pads-{canary}"
    pads.mkdir()
    pad = home.create_scratchpad(pads, "question.md")
    pad.unlink()
    pad.write_text("another file\n", encoding="utf-8")
    with pytest.raises(OSError, match="is no longer the scratchpad") as refused:
        home.append_scratchpad(pad, "passage\n")
    assert canary not in str(refused.value)


def test_a_restore_onto_a_dangling_link_never_prints_a_protected_value(
        built, tmp_path, monkeypatch, canary):  # noqa: F811
    taken = backup(tmp_path / "db", tmp_path / "backups")
    repo = work_tree(tmp_path / "notes")
    (repo / "idx").symlink_to(tmp_path / f"unmounted-{canary}" / "index",
                              target_is_directory=True)
    monkeypatch.setenv(OVERRIDE, "1")
    with pytest.raises(BackupError, match="which does not exist") as refused:
        restore(taken, repo / "idx")
    assert canary not in str(refused.value)


def test_the_old_default_s_move_and_notice_never_print_a_protected_value(tmp_path, canary):
    """The moves a clause-2 refusal and the old-default notices carry: the
    index's (`config.legacy_db_move`, `legacy_db_notice`) and the web chat's
    (`launcher.legacy_chat_db_move`, `legacy_chat_db_notice`), with the value
    in AYL_HOME's folder or in the old place's."""
    plain = config.DbPathChoice(tmp_path / "data" / "lancedb", 2, "the old default")
    held = config.DbPathChoice(tmp_path / f"old-{canary}" / "data" / "lancedb", 2, "the old")
    lines = [config.legacy_db_move(plain, tmp_path / f"ayl-{canary}"),
             config.legacy_db_notice(plain, tmp_path / f"ayl-{canary}"),
             config.legacy_db_notice(held, tmp_path / "ayl"),
             launcher.legacy_chat_db_move(tmp_path / f"checkout-{canary}" / ".chainlit" /
                                          "chat.db"),
             launcher.legacy_chat_db_notice(tmp_path / f"checkout-{canary}" / ".chainlit" /
                                            "chat.db")]
    for line in lines:
        assert canary not in line and home.HIDDEN in line


def test_the_scripts_refusals_never_print_a_protected_value(tmp_path, monkeypatch, canary):
    """The shelf's licence refusal, and the demo build's three refusals of a
    cache inside a work tree: a file about to be written, a file about to be
    published, and the --cache-dir folder itself."""
    shelf = _load_shelf()
    monkeypatch.setattr(shelf, "REPO", work_tree(tmp_path / f"shelf-{canary}"))
    with pytest.raises(RuntimeError, match="the licence boundary is the repository") as refused:
        shelf.refuse_in_this_repository(shelf.REPO / "cards" / "demo-work.md")
    assert canary not in str(refused.value)

    from test_ingest_demo_ledger import demo
    cache = work_tree(tmp_path / f"cache-{canary}")
    for name in ("RAW_DIR", "PREPARED_DIR", "WRITE_TOC", "VERIFY_CHECKSUMS", "CACHE_NAMED"):
        monkeypatch.setattr(demo, name, getattr(demo, name))
    monkeypatch.setattr(demo, "CACHE_NAMED", True)
    for refused_by in (lambda: demo.cache_output(cache / "raw" / "book.txt"),
                       lambda: demo.publish_in_cache(cache / "raw" / "book.txt", "text"),
                       lambda: demo.main(["--stage", "prepare-text", "--cache-dir", str(cache)])):
        with pytest.raises(SystemExit) as refused:
            refused_by()
        assert canary not in str(refused.value.code)
        assert home.HIDDEN in str(refused.value.code)
    assert list(cache.iterdir()) == [cache / ".git"]


@pytest.mark.parametrize("call", [
    "from ask_your_library import ayl\nsys.exit(ayl.main(['add', '--help']))",
    "from ask_your_library.ingest import add_folder\nsys.exit(add_folder.ayl_add_main(['--help']))",
    "from ask_your_library import ayl\nsys.exit(ayl.main(['ui', '--help']))",
], ids=["ayl add --help", "ayl-add --help", "ayl ui --help"])
def test_every_help_that_names_a_setting_s_value_never_prints_a_protected_one(tmp_path, canary,
                                                                              call):
    """Found by the re-review: the ingest parser's `--db` help printed the
    configured index as it was, through `ayl add --help` and `ayl-add
    --help`, and `ayl ui --help` printed CHAINLIT_HOST as the reader set it.
    Each now goes through the same rule as the `--db` help of the other
    verbs. Run in a fresh process: the help is built from settings read at
    import."""
    child = run_fresh(f"import sys\n{call}", check=False,
                      LIBRARY_DB_PATH=str(tmp_path / f"lib-{canary}" / "index"),
                      CHAINLIT_HOST=f"{canary}.example", AYL_TEST_CANARY_TOKEN=canary)
    assert child.returncode == 0
    assert canary not in child.stdout + child.stderr
    assert "not shown: it holds the value of a protected setting" in " ".join(
        child.stdout.split())


def test_the_chat_database_s_schema_lines_never_print_a_protected_value(tmp_path, canary):
    """`chat_db.check_and_record`'s problems, which the web chat logs at its
    start: the database's path, and an error whose text names it."""
    import sqlite3

    from ask_your_library import chat_db

    path = tmp_path / f"chat-{canary}" / "chat.db"

    class NotSqlite:
        def execute(self, *args, **kwargs):
            raise sqlite3.DatabaseError(f"file is not a database: {path}")
    problems = chat_db.check_and_record(NotSqlite(), "", str(path))
    assert len(problems) == 1 and canary not in problems[0]
    assert problems[0].startswith(f"{home.NOT_SHOWN} could not be checked (DatabaseError, ")


def test_the_catalogue_s_errors_never_print_a_protected_value(tmp_path, monkeypatch, canary):
    """`library.list_books`'s two refusals: an index without its full-text
    table, and a table LanceDB could not read, whose error names its files."""
    import lancedb

    from ask_your_library import library

    index = tmp_path / f"lib-{canary}" / "index"
    monkeypatch.setattr(library, "DB_PATH", index)
    with pytest.raises(RuntimeError, match="without the full-text table") as refused:
        library.list_books()
    assert canary not in str(refused.value) and home.NOT_SHOWN in str(refused.value)

    class Unreadable:
        def open_table(self, name):
            raise OSError(f"no such file: {index / name}.lance")
    monkeypatch.setattr(lancedb, "connect", lambda path: Unreadable())
    monkeypatch.setattr(library, "has_table", lambda db, name: True)
    with pytest.raises(RuntimeError, match="could not read the table") as refused:
        library.list_books()
    assert canary not in str(refused.value) and home.NOT_SHOWN in str(refused.value)


def _moved_home(machine, monkeypatch, home_path: Path) -> None:
    """`machine`'s AYL_HOME, its config.env and its default index moved to
    `home_path`: a folder whose name holds the protected value, as a `.env`
    interpolating a key into AYL_HOME would make it."""
    machine.home = home_path
    monkeypatch.setattr(config, "AYL_HOME", home_path)
    monkeypatch.setattr(config, "HOME_CONFIG", home_path / "config.env")
    use_choice(monkeypatch, config.DbPathChoice(home_path / "index", 3, "the default"))


@pytest.mark.parametrize("dry", [True, False], ids=["--dry-run", "a real run"])
def test_ayl_init_never_prints_a_protected_value_in_a_path(machine, monkeypatch, capsys, canary,
                                                          dry):
    """Found by the re-review: `ayl init` printed `would write <config.env>`,
    `your index:`, the demo library's folder and the closing commands with
    the paths as they were. Each now goes through `home.shown_path` (or
    `shown_quoted` in a command), so a path that holds a protected value is
    named by a fixed phrase, and a command carrying it does not parse."""
    _moved_home(machine, monkeypatch, machine.tmp / f"home-{canary}")
    machine.check_status = 0
    assert run_init(*(("--dry-run",) if dry else ()), "--demo") == 0
    captured = capsys.readouterr()
    assert canary not in captured.out + captured.err
    assert home.NOT_SHOWN in captured.out
    assert f"={home.NOT_SHOWN}" in captured.out or dry, "the demo's ask line, unquoted"


def test_ayl_init_s_lines_are_as_before_without_a_protected_value(machine, monkeypatch, capsys):
    """The other half: with no protected value in them the paths read as
    they did."""
    assert run_init("--dry-run", "--demo") == 0
    out = capsys.readouterr().out
    assert f"write {machine.home / 'config.env'} (mode 0600)" in out
    assert f"your index: {machine.home / 'index'} — " in out
    assert home.NOT_SHOWN not in out


@pytest.mark.parametrize("clause", [1, 3], ids=["LIBRARY_DB_PATH", "the default under AYL_HOME"])
def test_ayl_doctor_and_ayl_books_never_print_a_protected_value_in_a_path(
        machine, monkeypatch, capsys, canary, clause):
    """`ayl doctor`'s `index:` line, its empty-index line, the preflight's
    `Database not found:` and the ledger half's `no index at`, and `ayl
    books`, which prints the same preflight: none prints the index's path
    when it holds a protected value."""
    if clause == 1:
        use_choice(monkeypatch, config.DbPathChoice(machine.tmp / f"lib-{canary}" / "index", 1,
                                                    "LIBRARY_DB_PATH is set"))
        monkeypatch.setattr(config, "setting_source", lambda name: "exported")
    else:
        _moved_home(machine, monkeypatch, machine.tmp / f"home-{canary}")
    monkeypatch.setattr(ayl, "DB_CHOICE", config.DB_CHOICE)    # its import-time copy
    assert ayl.main(["doctor"]) != 0
    assert ayl.main(["doctor", "--db", str(machine.tmp / f"other-{canary}")]) != 0
    assert ayl.main(["books"]) != 0
    captured = capsys.readouterr()
    assert canary not in captured.out + captured.err
    assert captured.out.count(f"index: {home.NOT_SHOWN}") == 2
    assert home.NOT_SHOWN in captured.err


def test_the_help_s_index_and_the_ask_line_never_print_a_protected_value(tmp_path, canary):
    """`--db`'s help names the configured index, decided at import; and `ayl
    add`'s closing `LIBRARY_DB_PATH=... ayl ask` line carries the path in a
    command."""
    child = run_fresh("import sys\nfrom ask_your_library import ayl\n"
                      "sys.exit(ayl.main(['doctor', '--help']))", check=False,
                      LIBRARY_DB_PATH=str(tmp_path / f"lib-{canary}" / "index"),
                      AYL_TEST_CANARY_TOKEN=canary)
    assert child.returncode == 0
    assert canary not in child.stdout + child.stderr
    assert home.NOT_SHOWN in " ".join(child.stdout.split())     # argparse wraps the help
    line = add_folder.ask_line(tmp_path / f"lib-{canary}" / "index", named=True)
    assert canary not in line and line.startswith(f"LIBRARY_DB_PATH={home.NOT_SHOWN} ")


# --- a folder that cannot be searched is not a clear one ------------------------

@pytest.fixture
def locked(tmp_path):
    """A folder with mode 000: nothing under it can be looked at, a `.git`
    included. Root searches any folder, so the test means nothing there."""
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        pytest.skip("root can search a folder with mode 000")
    folder = tmp_path / "locked"
    (folder / "sub").mkdir(parents=True)
    folder.chmod(0)
    try:
        yield folder
    finally:
        folder.chmod(0o700)


@pytest.mark.parametrize("override", ["", "1"], ids=["without the override", "with it"])
def test_a_folder_that_cannot_be_searched_is_refused_as_unchecked(locked, monkeypatch, capsys,
                                                                  override):
    """Found by the re-review: the `.git` probe raised PermissionError under a
    folder that cannot be searched, a traceback in place of a refusal. Such a
    folder cannot be told apart from a work tree, so it counts as one (fail
    closed), and the refusal says it could not be checked, whatever the
    override says: nothing under it can be written anyway."""
    monkeypatch.setenv(OVERRIDE, override)
    target = locked / "sub" / "scratch"
    assert home.git_work_tree_of(target) is not None
    with pytest.raises(home.WorkTreeRefusal, match="could not be checked") as refused:
        home.refuse_in_work_tree(target, "scratch")
    assert "ASK_SCRATCH_DIR" in str(refused.value)
    assert NOTE not in capsys.readouterr().err


def test_the_licence_check_counts_a_folder_it_cannot_search_as_this_repository(locked,
                                                                               tmp_path):
    """The licence check fails closed too: a card under a folder that cannot
    be searched may be inside this repository, so it is refused as if it
    were — for the repository and for a linked worktree's shared git
    directory alike."""
    main, linked = git_repository_with_a_linked_worktree(tmp_path)
    for repository in (main, linked, work_tree(tmp_path / "plain")):
        assert home.in_repository(locked / "sub" / "card.md", repository)
    assert not home.in_repository(tmp_path / "open" / "card.md", main)


def test_the_probes_fail_closed_where_pathlib_answers_false_to_every_error(locked, tmp_path,
                                                                         monkeypatch):
    """Found by CI on Python 3.14: from 3.14, `Path.exists`, `is_dir` and
    `is_file` answer False to every OSError, PermissionError included, and
    the work-tree and licence probes leaned on them raising it. Under a
    folder that cannot be searched, `git_work_tree_of` then found no work
    tree and `in_repository` said "not this repository": both failed open.
    They now look with `os.stat` (`home._mode`). Here pathlib's predicates
    answer as 3.14's do, so this holds on every version the suite runs on."""
    monkeypatch.setattr(Path, "exists", lambda self, *a, **k: os.path.exists(self))
    monkeypatch.setattr(Path, "is_dir", lambda self, *a, **k: os.path.isdir(self))
    monkeypatch.setattr(Path, "is_file", lambda self, *a, **k: os.path.isfile(self))
    assert not (locked / "sub" / ".git").exists(), "pathlib answers as 3.14's does"
    assert home.git_work_tree_of(locked / "sub" / "scratch") is not None
    main, linked = git_repository_with_a_linked_worktree(tmp_path)
    for repository in (main, linked, work_tree(tmp_path / "plain")):
        assert home.in_repository(locked, repository)
        assert home.in_repository(locked / "sub" / "card.md", repository)
    assert not home.in_repository(tmp_path / "open" / "card.md", main)


def test_ayl_backup_and_ayl_restore_never_print_a_protected_value_in_a_path(
        built, tmp_path, capsys, canary):  # noqa: F811
    """Found by the re-review: the backup's and the restore's report lines and
    refusals printed the index, the backup directory and the chat database
    as they were. Each now names them through `home.shown_path`: a backup and
    a restore that succeed, a restore over an index kept aside, a chat
    database left alone, and three refusals."""
    from ask_your_library.ingest import lock as lock_module

    chat = chat_db(tmp_path / f"c-{canary}")
    backups = tmp_path / f"backups-{canary}"
    index = tmp_path / f"lib-{canary}" / "index"
    restored_chat = tmp_path / f"r-{canary}" / "chat.db"
    assert ayl.main(["backup", str(backups), "--db", str(tmp_path / "db"),
                     "--chat-db", str(chat)]) == 0
    taken = next(backups.iterdir())
    restore_into = ["restore", str(taken), "--db", str(index), "--chat-db", str(restored_chat)]
    assert ayl.main(restore_into) == 0
    assert ayl.main([*restore_into, "--force"]) == 0
    assert ayl.main(["restore", str(taken), "--db", str(tmp_path / f"lib2-{canary}" / "index"),
                     "--chat-db", str(restored_chat)]) == 0
    assert ayl.main(restore_into) == 1
    assert ayl.main(["restore", str(tmp_path / f"nothing-{canary}"), "--db", str(index)]) == 1
    assert ayl.main(["backup", str(backups), "--db", str(tmp_path / f"none-{canary}")]) == 1
    busy = lock_module.busy_message(index, {"pid": 7, "host": "elsewhere",
                                            "command": f"ayl add {tmp_path / f'books-{canary}'}"},
                                    "back up")
    captured = capsys.readouterr()
    said = captured.out + captured.err
    assert canary not in said and canary not in busy and home.HIDDEN in busy
    for line in ("backup written to", "chat database from", "index restored to", "is kept at",
                 "chat database restored to", "chat database NOT restored:",
                 "refusing to restore over", "no index at"):
        assert f"{line} {home.NOT_SHOWN}" in said, line
    assert f"backup {home.NOT_SHOWN} verified" in said
    assert f"{home.NOT_SHOWN} is not there" in said


def test_ayl_backup_and_ayl_restore_name_their_paths_without_a_protected_value(
        built, tmp_path, capsys):  # noqa: F811
    """The other half: with no protected value in them the paths read as
    they did."""
    backups, index = tmp_path / "backups", tmp_path / "lib" / "index"
    assert ayl.main(["backup", str(backups), "--db", str(tmp_path / "db")]) == 0
    taken = next(backups.iterdir())
    assert ayl.main(["restore", str(taken), "--db", str(index)]) == 0
    assert ayl.main(["restore", str(taken), "--db", str(index)]) == 1
    said = "".join(capsys.readouterr())
    assert f"backup written to {taken}" in said and f"backup {taken} verified" in said
    assert f"index restored to {index}" in said and f"refusing to restore over {index}" in said
    assert home.NOT_SHOWN not in said


def _load_shelf():
    """The script, loaded the way tests/test_tech_shelf.py loads it."""
    import importlib.util

    script = Path(__file__).resolve().parents[1] / "scripts" / "fetch_tech_shelf.py"
    spec = importlib.util.spec_from_file_location("fetch_tech_shelf_boundary", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# --- nothing here may reach the developer's own setup --------------------------

def test_the_suite_runs_without_the_override():
    """conftest pins it blank, so a developer who exported it still sees every
    refusal above proven rather than overridden."""
    assert os.environ.get(OVERRIDE) == ""
    assert not home.work_tree_allowed()
