"""A demo build started with --cache-dir — the one `ayl init --demo` starts —
treats the checkout as read-only input (F-demo-writes-checkout).

The script used to stage its downloads and prepared texts in the checkout's
data/ and regenerate the committed contents pages in corpus/toc/ on every
prepare: a first `ayl init --demo` wrote outside AYL_HOME, could fail in a
read-only clone after the earlier steps had succeeded, and could rewrite
repository files. Here the whole starter pipeline runs (prepare-text,
prepare-canaries, prepare-audio, ingest, cards) over a two-book manifest
with the network and the embedder faked, and every write this process
attempts is watched by an audit hook: nothing may be opened for writing,
created, renamed or removed under the repository. The sources are still
checked against the manifest's pins.
"""
import hashlib
import importlib.util
import os
import sys
import threading
from pathlib import Path

import lancedb
import pytest

from conftest import REPO

_spec = importlib.util.spec_from_file_location(
    "ingest_demo_corpus_cache", REPO / "scripts" / "ingest_demo_corpus.py")
demo = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(demo)

CHAPTER = ("The narrator wrote a long letter about the cold and the sea, and the ship, "
           "and what the captain said to the crew before the ice closed in. ") * 6
TEXT = ("Header lines of the mirror.\n*** START OF THE PROJECT GUTENBERG EBOOK X ***\n\n"
        + "".join(f"CHAPTER {n}\n\n{CHAPTER}\n\n" for n in ("I", "II", "III"))
        + "*** END OF THE PROJECT GUTENBERG EBOOK X ***\nFooter.\n")
PIN = hashlib.sha256(TEXT.encode("utf-8")).hexdigest()
REAL_MANIFEST = demo.load_manifest()
ALICE = next(e for e in REAL_MANIFEST["books"] if e["id"] == "alice-in-wonderland")
MANIFEST = {"books": [{"id": "frankenstein", "title": "Frankenstein", "author": "Mary Shelley",
                       "source": "gutenberg", "pg_id": 84, "sha256": PIN, "starter": True},
                      ALICE],
            "canaries": []}

# --- watching every write -----------------------------------------------------------
_armed = threading.Event()
_writes: list[tuple[str, str]] = []
_WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND


def _hook(event, args):
    if not _armed.is_set():
        return
    if event == "open":
        path, mode, flags = args
        writing = (any(c in str(mode or "") for c in "wax+")
                   or (mode is None and isinstance(flags, int) and flags & _WRITE_FLAGS))
        if writing and isinstance(path, (str, bytes, os.PathLike)):
            _writes.append((event, os.fsdecode(path)))
    elif event in ("os.mkdir", "os.rename", "os.replace", "os.remove", "os.rmdir",
                   "os.truncate", "shutil.rmtree", "shutil.copyfile"):
        for value, folder in _with_folders(event, args):
            _writes.append((event, _beside(os.fsdecode(value), folder)))


# Which argument of an event is the folder descriptor (`dir_fd`) a relative
# path in it is resolved against: a write through `home.write_private` names
# its file relative to a descriptor of the folder, not to the working folder.
_DIR_FDS = {"os.mkdir": {0: 2}, "os.remove": {0: 1}, "os.rmdir": {0: 1},
            "shutil.rmtree": {0: 1}, "os.rename": {0: 2, 1: 3}, "os.replace": {0: 2, 1: 3}}


def _with_folders(event, args):
    for at, value in enumerate(args):
        if isinstance(value, (str, bytes, os.PathLike)):
            where = _DIR_FDS.get(event, {}).get(at)
            yield value, args[where] if where is not None and where < len(args) else None


def _beside(path, folder):
    """`path` as the kernel resolves it: relative to the folder descriptor
    `folder` when there is one (`home._held_path`), else as given. An `open`
    event carries no descriptor, so the starter build's test runs from a
    working folder outside the repository: a name relative to a descriptor
    is then never mistaken for one in the checkout."""
    if isinstance(folder, int) and folder >= 0 and not os.path.isabs(path):
        from ask_your_library.home import _held_path
        held = _held_path(folder)
        if held is not None:
            return os.path.join(held, path)
    return path


sys.addaudithook(_hook)


class Embedder:
    model, dims = "fake-embed", 4

    def embed_docs(self, texts):
        return [[float(len(text) % 7), 1.0, 0.5, 0.25] for text in texts]


@pytest.fixture
def isolated(monkeypatch, tmp_path):
    home = tmp_path / "AskYourLibrary"
    monkeypatch.setattr(demo, "load_manifest", lambda: MANIFEST)
    monkeypatch.setattr(demo, "fetch_text", lambda url, attempts=3: TEXT)
    monkeypatch.setattr(demo, "DOWNLOAD_PAUSE_S", 0)
    monkeypatch.setattr(demo, "get_embedder", lambda backend: Embedder())
    monkeypatch.setattr(demo, "DB_PATH", home / "demo" / "index")
    # main() rebinds these globals from --cache-dir; put the defaults back after
    for name in ("RAW_DIR", "PREPARED_DIR", "WRITE_TOC", "VERIFY_CHECKSUMS", "CACHE_NAMED"):
        monkeypatch.setattr(demo, name, getattr(demo, name))
    return home


def resolved(path: str) -> Path:
    return Path(os.path.abspath(path)).resolve()


def test_a_cache_dir_starter_build_writes_only_under_ayl_home(isolated, tmp_path, monkeypatch):
    home = isolated
    cache = home / "demo" / "cache"
    (tmp_path / "elsewhere").mkdir()
    monkeypatch.chdir(tmp_path / "elsewhere")     # see `_beside`
    _writes.clear()
    _armed.set()
    try:
        demo.main(["--starter", "--backend", "ollama", "--cache-dir", str(cache)])
    finally:
        _armed.clear()
    targets = [(event, resolved(path)) for event, path in _writes]
    assert targets, "the audit hook saw no write at all: it is not watching"
    in_repo = [(event, str(path)) for event, path in targets if path.is_relative_to(REPO)]
    assert in_repo == [], in_repo
    assert any(path.is_relative_to(home.resolve()) for _event, path in targets)
    assert (cache / "raw" / "pg84.txt").is_file()
    assert {p.name for p in (cache / "prepared").glob("*.json")} == {
        "frankenstein.json", "alice-in-wonderland.json"}
    table = lancedb.connect(home / "demo" / "index").open_table("transcripts_ollama")
    assert {row["book"] for row in table.to_arrow().to_pylist()} == {
        "Frankenstein — Mary Shelley", "Alice's Adventures in Wonderland — Lewis Carroll"}


def test_the_hook_sees_a_write_and_where_it_went(tmp_path):
    """The watcher itself: an armed write is recorded with its path, so an
    empty list of writes under the repository means none happened."""
    _writes.clear()
    _armed.set()
    try:
        (tmp_path / "probe.txt").write_text("x")
        (tmp_path / "dir").mkdir()
    finally:
        _armed.clear()
    seen = {(event, resolved(path)) for event, path in _writes}
    assert ("open", (tmp_path / "probe.txt").resolve()) in seen
    assert ("os.mkdir", (tmp_path / "dir").resolve()) in seen


def test_a_cache_dir_run_still_verifies_the_pins(isolated, monkeypatch):
    monkeypatch.setattr(demo, "fetch_text", lambda url, attempts=3: TEXT + "a re-release\n")
    with pytest.raises(SystemExit, match="checksum mismatch for frankenstein"):
        demo.main(["--starter", "--stage", "prepare-text", "--cache-dir",
                   str(isolated / "demo" / "cache")])


def test_a_cache_dir_run_does_not_rewrite_the_manifest(isolated, capsys):
    with pytest.raises(SystemExit) as refused:
        demo.main(["--stage", "checksums", "--cache-dir", str(isolated / "cache")])
    assert refused.value.code == 2
    assert "--cache-dir keeps the checkout read-only" in capsys.readouterr().err


def test_without_a_cache_dir_the_developer_s_run_keeps_its_layout():
    """The default the CI pin job and a developer's direct run rely on."""
    assert demo.RAW_DIR == REPO / "data" / "raw"
    assert demo.PREPARED_DIR == REPO / "data" / "prepared"
    assert demo.WRITE_TOC is True


# --- a named cache inside a git work tree (ADR-032) ---------------------------------

def _work_tree_and_cache(tmp_path, where):
    """A work tree, and a --cache-dir that is inside it (`root`) or outside it
    with its `raw` or `prepared` a link into it."""
    repo = tmp_path / "notes"
    (repo / ".git").mkdir(parents=True)
    if where == "root":
        return repo, repo / "cache"
    cache = tmp_path / "outside-cache"
    cache.mkdir()
    (repo / where).mkdir()
    (cache / where).symlink_to(repo / where, target_is_directory=True)
    return repo, cache


def _written_in(repo):
    return sorted(str(path.relative_to(repo)) for path in repo.rglob("*")
                  if ".git" not in path.relative_to(repo).parts and path.is_file())


@pytest.mark.parametrize("where", ["root", "raw", "prepared"])
def test_a_cache_dir_inside_a_work_tree_is_refused_before_the_first_write(
        isolated, tmp_path, monkeypatch, where):
    """A named cache is written to, so it is judged like every other place the
    reader's machine writes (kind "demo"): the folder and its `raw/` and
    `prepared/`, resolved, so a link at either into a checkout counts where it
    points. Refused through the script's own command line before anything is
    written; with the override the same run writes there."""
    repo, cache = _work_tree_and_cache(tmp_path, where)
    argv = ["--starter", "--stage", "prepare-text", "--cache-dir", str(cache)]
    with pytest.raises(SystemExit) as refused:
        demo.main(argv)
    message = str(refused.value.code)
    assert "inside the git work tree" in message and "AYL_ALLOW_WORK_TREE=1" in message
    assert f"--cache-dir {cache}: name a folder outside any repository" in message
    assert "Set AYL_HOME" not in message
    assert _written_in(repo) == []
    monkeypatch.setenv("AYL_ALLOW_WORK_TREE", "1")
    demo.main(argv)
    written = _written_in(repo)
    if where == "prepared":
        assert "prepared/frankenstein.json" in written
    elif where == "raw":
        assert "raw/pg84.txt" in written
    else:
        assert "cache/prepared/frankenstein.json" in written


def test_a_cache_dir_outside_any_work_tree_is_not_judged_by_where_the_checkout_is(isolated):
    """The check is about the cache: a run from a checkout (this one) with a
    cache outside any work tree goes ahead, as `ayl init --demo` runs it."""
    cache = isolated / "demo" / "cache"
    demo.main(["--starter", "--stage", "prepare-text", "--cache-dir", str(cache)])
    assert (cache / "prepared" / "frankenstein.json").is_file()


@pytest.mark.parametrize("name, target", [
    ("prepared/frankenstein.json", "existing"), ("prepared/frankenstein.json", "dangling"),
    ("raw/pg84.txt", "dangling")])
def test_a_cache_file_linked_into_a_work_tree_is_not_written_through(isolated, tmp_path,
                                                                     monkeypatch, name, target):
    """Found by the merge gate: the folders of a named cache were judged and
    the files in them were not, so a link an older cache left at a file's
    name — pointing into a checkout — carried the write there: `write_text`
    follows it, and creates the target when it is missing. Each file is now
    judged where it lands right before it is written: refused without the
    override, with the checkout's file as it was; written with it."""
    repo = tmp_path / "notes"
    (repo / ".git").mkdir(parents=True)
    tracked = repo / "tracked.txt"
    if target == "existing":
        tracked.write_text("as committed\n", encoding="utf-8")
    cache = tmp_path / "outside-cache"
    link = cache / name
    link.parent.mkdir(parents=True)
    link.symlink_to(tracked)
    argv = ["--starter", "--stage", "prepare-text", "--cache-dir", str(cache)]
    with pytest.raises(SystemExit) as refused:
        demo.main(argv)
    message = str(refused.value.code)
    assert f"{link}: a file of the demo cache is not written into a checkout" in message
    assert "inside the git work tree" in message and "AYL_ALLOW_WORK_TREE=1" in message
    # The way out of a named cache is another --cache-dir; AYL_HOME does not
    # move it (found in review).
    assert "Name another --cache-dir outside any repository" in message
    assert "Set AYL_HOME" not in message
    assert link.is_symlink()
    if target == "existing":
        assert tracked.read_text(encoding="utf-8") == "as committed\n"
    assert _written_in(repo) == (["tracked.txt"] if target == "existing" else [])
    monkeypatch.setenv("AYL_ALLOW_WORK_TREE", "1")
    demo.main(argv)
    assert tracked.read_text(encoding="utf-8") != "as committed\n"


def test_a_cache_file_linked_outside_any_work_tree_is_written_as_before(isolated, tmp_path):
    """The other half: a link at a cache file's name to a place in no work
    tree is an ordinary cache file of the reader's, and is written."""
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    cache = tmp_path / "outside-cache"
    (cache / "prepared").mkdir(parents=True)
    (cache / "prepared" / "frankenstein.json").symlink_to(elsewhere / "frankenstein.json")
    demo.main(["--starter", "--stage", "prepare-text", "--cache-dir", str(cache)])
    assert '"note": "frankenstein"' in (elsewhere / "frankenstein.json").read_text(
        encoding="utf-8")


@pytest.mark.parametrize("write", ["a prepared text", "a download", "a chapter's audio"])
def test_a_hard_link_at_a_cache_file_s_name_is_replaced_not_written_through(
        audio_cache, tmp_path, monkeypatch, write):
    """Found by the merge gate: a cache file was written by opening its name,
    which writes into the inode already there, so a hard link at the name to
    a checkout's file overwrote that file while the name passed the check (a
    hard link is no symlink, and its name is outside the work tree). Every
    file the cache keeps is now a fresh file renamed over the name: the
    checkout's file stays as it was, and the cache holds a new file."""
    repo, tracked = _checkout_file(tmp_path)
    cache = tmp_path / "outside-cache"
    monkeypatch.setattr(demo, "PREPARED_AUDIO_DIR", tmp_path / "no-shipped-transcripts")
    if write == "a prepared text":
        name = cache / "prepared" / "frankenstein.json"
        name.parent.mkdir(parents=True)
        os.link(tracked, name)
        demo.main(["--starter", "--stage", "prepare-text", "--cache-dir", str(cache)])
        assert '"note": "frankenstein"' in name.read_text(encoding="utf-8")
    elif write == "a download":
        name = cache / "raw" / "pg84.txt"

        def planting(url, attempts=3):
            os.link(tracked, name)                              # meanwhile
            return TEXT
        monkeypatch.setattr(demo, "fetch_text", planting)
        demo.main(["--starter", "--stage", "prepare-text", "--cache-dir", str(cache)])
        assert name.read_text(encoding="utf-8") == TEXT
    else:
        name = audio_cache / "ch01.mp3"
        name.unlink()

        class Download:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def raise_for_status(self):
                pass

            def iter_content(self, size):
                yield b"the chapter's audio"

        def get(url, **kwargs):
            os.link(tracked, name)                              # meanwhile
            return Download()

        def whisper(argv, **kwargs):
            out_dir = Path(argv[argv.index("--output-dir") + 1])
            (out_dir / f"{argv[argv.index('--output-name') + 1]}.txt").write_text("words\n")
        monkeypatch.setattr(demo.requests, "get", get)
        monkeypatch.setattr(demo.subprocess, "run", whisper)
        demo.prepare_audio([AUDIO])
        assert name.read_bytes() == b"the chapter's audio"
    assert tracked.read_text(encoding="utf-8") == "as committed\n"
    assert os.stat(name).st_ino != os.stat(tracked).st_ino
    assert _everything_in(repo) == ["tracked.txt"]


# --- what a child process and a rename write (third gate round) -----------------------

def _checkout_file(tmp_path):
    """A work tree with one file in it, as committed."""
    repo = tmp_path / "notes"
    (repo / ".git").mkdir(parents=True)
    tracked = repo / "tracked.txt"
    tracked.write_text("as committed\n", encoding="utf-8")
    return repo, tracked


@pytest.fixture
def audio_cache(isolated, tmp_path, monkeypatch):
    """A named cache holding the first MP3 of a LibriVox item and no transcript
    for it, with no shipped one either: the run that transcribes."""
    cache = tmp_path / "outside-cache"
    item = cache / "raw" / "item"
    item.mkdir(parents=True)
    (item / "ch01.mp3").write_bytes(b"not really audio")
    monkeypatch.setattr(demo, "CACHE_NAMED", True)
    monkeypatch.setattr(demo, "RAW_DIR", cache / "raw")
    monkeypatch.setattr(demo, "PREPARED_DIR", cache / "prepared")
    monkeypatch.setattr(demo, "WRITE_TOC", False)
    monkeypatch.setattr(demo, "PREPARED_AUDIO_DIR", tmp_path / "no-shipped-transcripts")
    monkeypatch.setattr(demo.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(demo, "chapter_mp3s", lambda ia_item: [(1, "x_01_y_64kb.mp3")])
    return item


AUDIO = {"id": "time-machine", "title": "The Time Machine", "author": "H. G. Wells",
         "source": "librivox", "ia_item": "item"}


def _everything_in(repo):
    """Every entry under `repo` but its `.git`, files and folders alike."""
    return sorted(str(path.relative_to(repo)) for path in repo.rglob("*")
                  if ".git" not in path.relative_to(repo).parts)


def test_a_link_put_at_a_transcript_s_name_while_whisper_runs_is_not_written_through(
        audio_cache, tmp_path, monkeypatch):
    """Found by the merge gate: the transcript's name was judged before MLX
    Whisper started, and the child opened it by name minutes later, when it
    had transcribed — so a link put there meanwhile, pointing into a
    checkout, carried the child's write into the checkout's file without the
    override. The child now writes into a staging folder of its own in the
    system's temp folder, and its transcript is published to the name
    through a checked destination (`home.write_private`): a link there is
    refused, never written through, and the checkout's file stays as it
    was. The stub stands where the child is and writes its output by name,
    following links, as the real one does."""
    repo, tracked = _checkout_file(tmp_path)
    started = []

    def whisper(argv, **kwargs):
        out_dir = Path(argv[argv.index("--output-dir") + 1])
        name = argv[argv.index("--output-name") + 1]
        started.append(out_dir)
        (audio_cache / "ch01.txt").symlink_to(tracked)       # meanwhile
        with open(out_dir / f"{name}.txt", "w", encoding="utf-8") as out:
            out.write("the transcript\n")

    monkeypatch.setattr(demo.subprocess, "run", whisper)
    with pytest.raises(SystemExit) as refused:
        demo.prepare_audio([AUDIO], retranscribe=True)
    assert "is a symlink" in str(refused.value.code)
    assert tracked.read_text(encoding="utf-8") == "as committed\n"
    assert started and not started[0].is_relative_to(audio_cache.parent.parent)
    assert not started[0].exists() and not started[0].is_symlink(), "the staging is removed"
    assert (audio_cache / "ch01.txt").is_symlink()
    assert sorted(path.name for path in audio_cache.iterdir()) == ["ch01.mp3", "ch01.txt"]
    assert _everything_in(repo) == ["tracked.txt"]


def test_a_staging_folder_moved_into_a_checkout_leaves_nothing_there(audio_cache, tmp_path,
                                                                     monkeypatch):
    """Found by the merge gate: the staging folder sat inside the cache, and
    a Whisper that moved it into a checkout, left a link at its old name and
    then opened the output path it was given wrote into the checkout; the
    move was refused, but the cleanup could not follow the link and left the
    transcript there. The staging folder is now a private one in the
    system's temp folder, held by a descriptor from the start: the
    transcript is read through it and published to the cache, and the
    folder is emptied and removed where it went, the link at its old name
    with it. The checkout's file stays as it was, and nothing is left in the
    checkout."""
    repo, tracked = _checkout_file(tmp_path)
    started = []

    def whisper(argv, **kwargs):
        out_dir = Path(argv[argv.index("--output-dir") + 1])
        name = argv[argv.index("--output-name") + 1]
        started.append(out_dir)
        moved = repo / "moved-staging"
        os.rename(out_dir, moved)
        out_dir.symlink_to(moved, target_is_directory=True)
        with open(out_dir / f"{name}.txt", "w", encoding="utf-8") as out:
            out.write("the transcript\n")

    monkeypatch.setattr(demo.subprocess, "run", whisper)
    demo.prepare_audio([AUDIO], retranscribe=True)
    assert tracked.read_text(encoding="utf-8") == "as committed\n"
    assert _everything_in(repo) == ["tracked.txt"], "nothing is left in the checkout"
    assert not started[0].exists() and not started[0].is_symlink()
    transcript = audio_cache / "ch01.txt"
    assert not transcript.is_symlink()
    assert transcript.read_text(encoding="utf-8") == "the transcript\n"
    assert sorted(path.name for path in audio_cache.iterdir()) == ["ch01.mp3", "ch01.txt"]


def test_a_transcript_whose_folder_is_in_a_work_tree_is_refused_before_whisper_starts(
        audio_cache, tmp_path, monkeypatch):
    """The other half: where the transcript goes is still judged — the folder,
    before the child starts and again when it is published. In a work tree
    it is refused, with nothing started and nothing written there."""
    repo, _ = _checkout_file(tmp_path)
    (repo / "item").mkdir()
    (repo / "item" / "ch01.mp3").write_bytes(b"not really audio")
    monkeypatch.setattr(demo.subprocess, "run",
                        lambda *a, **k: pytest.fail("the transcriber was started"))
    with pytest.raises(SystemExit) as refused:
        demo.transcribe(repo / "item" / "ch01.mp3", repo / "item" / "ch01.txt")
    assert "a file of the demo cache is not written into a checkout" in str(refused.value.code)
    assert _written_in(repo) == ["item/ch01.mp3", "tracked.txt"]
    assert [path.name for path in (repo / "item").iterdir()] == ["ch01.mp3"]


def test_a_temp_folder_inside_a_work_tree_gets_no_staging_folder(audio_cache, tmp_path,
                                                                 monkeypatch):
    """Found in review: the staging folder was made with `mkdtemp` before it
    was judged, so with TMPDIR inside a work tree an empty `ayl-transcribe-*`
    folder was left there when the check refused it. The temp folder is now
    judged before anything is made in it: refused, with nothing made there
    and the transcriber never started."""
    repo, _ = _checkout_file(tmp_path)
    (repo / "tmp").mkdir()
    monkeypatch.setattr(demo.tempfile, "tempdir", str(repo / "tmp"))
    monkeypatch.setattr(demo.subprocess, "run",
                        lambda *a, **k: pytest.fail("the transcriber was started"))
    with pytest.raises(SystemExit) as refused:
        demo.transcribe(audio_cache / "ch01.mp3", audio_cache / "ch01.txt")
    assert "a file of the demo cache is not written into a checkout" in str(refused.value.code)
    assert list((repo / "tmp").iterdir()) == []


def test_refetch_moves_a_raw_file_linked_into_a_checkout_without_touching_its_target(
        isolated, tmp_path):
    """Found by the merge gate: `--refetch` judged where the raw file's link
    pointed and refused, though the rename moves the link itself and leaves
    its target as it was. A rename is judged by the folders that hold the two
    names; the download that follows writes a new file at the name, which is
    judged where it lands."""
    repo, tracked = _checkout_file(tmp_path)
    cache = tmp_path / "outside-cache"
    (cache / "raw").mkdir(parents=True)
    (cache / "raw" / "pg84.txt").symlink_to(tracked)
    demo.main(["--starter", "--stage", "prepare-text", "--refetch", "--no-verify",
               "--cache-dir", str(cache)])
    assert tracked.read_text(encoding="utf-8") == "as committed\n"
    previous = cache / "raw" / "pg84.txt.prev"
    assert previous.is_symlink() and previous.resolve() == tracked.resolve()
    fresh = cache / "raw" / "pg84.txt"
    assert not fresh.is_symlink() and fresh.read_text(encoding="utf-8") == TEXT
    assert _written_in(repo) == ["tracked.txt"]


@pytest.mark.parametrize("which", ["source", "target"])
def test_a_rename_whose_folder_is_in_a_work_tree_is_refused(isolated, tmp_path, monkeypatch,
                                                           which):
    """A rename is still judged: where either of its folders is in a work tree,
    resolved, it is refused and nothing moves."""
    repo, _ = _checkout_file(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    monkeypatch.setattr(demo, "CACHE_NAMED", True)
    source = (repo if which == "source" else outside) / "pg84.txt"
    source.write_text("raw\n", encoding="utf-8")
    target = (outside if which == "source" else repo) / "pg84.txt.prev"
    with pytest.raises(SystemExit) as refused:
        demo.move_in_cache(source, target)
    assert "a file of the demo cache is not written into a checkout" in str(refused.value.code)
    assert source.read_text(encoding="utf-8") == "raw\n" and not target.exists()
