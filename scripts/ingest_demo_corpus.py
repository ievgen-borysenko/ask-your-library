"""Build the open demo corpus: download -> prepare chapters -> embed -> LanceDB.

Sources come from corpus/manifest.yaml (public-domain books + 2 synthetic
canaries). Text books arrive as plain text; two books arrive as per-chapter
mp3s and go through local Whisper transcription, so the audio path of the
pipeline is exercised for real.

Chunking, embedding and the FTS index come from ask_your_library.ingest — the
same code that serves the agent, so every corpus is processed identically.

Stages (all cached in data/, or in --cache-dir, safe to re-run). Each command
below writes the index LIBRARY_DB_PATH names: for the demo library put
LIBRARY_DB_PATH=~/AskYourLibrary/demo/index in front, as `ayl init --demo`
does (see below):
  uv run scripts/ingest_demo_corpus.py                     # everything
  uv run scripts/ingest_demo_corpus.py --stage prepare-text
  uv run scripts/ingest_demo_corpus.py --stage prepare-audio   # slow: Whisper
  uv run scripts/ingest_demo_corpus.py --stage prepare-canaries
  uv run scripts/ingest_demo_corpus.py --stage ingest      # transcripts table
  uv run scripts/ingest_demo_corpus.py --stage cards       # cards table
  uv run scripts/ingest_demo_corpus.py --stage cards --cards-dir corpus-tech/cards
  uv run scripts/ingest_demo_corpus.py --stage cards --cards-dir corpus-tech/cards \
      --cards-dir ~/AskYourLibrary/cards/tech   # + cards built only here ($AYL_HOME)
  uv run scripts/ingest_demo_corpus.py --book alice        # filter by substring
  uv run scripts/ingest_demo_corpus.py --starter           # the starter subset only (what
                                                           # `ayl init --demo` builds)
  uv run scripts/ingest_demo_corpus.py --stage stamp-meta  # fingerprint pre-existing tables
  uv run scripts/ingest_demo_corpus.py --stage checksums   # pin source sha256 into the manifest

Rebuilds go through a staging table (old index stays queryable until the new
one is complete); --book re-ingests replace that book's rows instead of
appending. Sources are checksum-pinned in the manifest (--no-verify to skip;
an entry with no pin at all is a failure, not a skip). A cached download is
reused, so investigating a drifted pin needs --refetch, which downloads again
and keeps the old copy as pg<id>.txt.prev to diff against; a second --refetch
over the same book refuses rather than overwrite that backup.

The LanceDB is the one LIBRARY_DB_PATH names, the same variable the agent reads.
Name the demo library's own index, $AYL_HOME/demo/index (ADR-028), which is
what `ayl init --demo` does: unset, the variable means the READER's index,
$AYL_HOME/index (ADR-026), and this script refuses to write the classics into
one that holds books `ayl add` indexed. Table names:
cards_<backend> / transcripts_<backend>. The downloads and the prepared texts
go to the checkout's data/raw and data/prepared, and the contents pages are
regenerated into corpus/toc/ — unless --cache-dir names another folder, in
which case the run writes nothing under the checkout (`ayl init --demo` runs it
that way, into $AYL_HOME/demo/cache, ADR-028).
"""
import argparse
import hashlib
import json
import logging
import os
import platform
import re
import secrets
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterable
from pathlib import Path

import lancedb
import requests
import yaml

from ask_your_library.bookkey import author_of, book_key, chunk_id, title_of
from ask_your_library.config import DB_PATH, EMBED_BACKEND, confirm_db_path
from ask_your_library.home import (HIDDEN, _held_path, refuse_in_work_tree, screened,
                                   write_private)
from ask_your_library.embeddings import get_embedder
from ask_your_library.index_meta import (CARDS_PREFIX, META_TABLE, check_index, chunk_lengths,
                                         expected_chunker, length_mismatch, read_index_meta,
                                         refuse_version_mismatch, rows_by_book, write_index_meta)
from ask_your_library.ingest import (Chunk, build_fts_index, chunk_card, embedding_text,
                                     pack_sentences, rows_for, split_sentences)
# Chapter splitting lives in the package so every ingest path (this script and
# the generic `ayl-add`) cuts books into sections identically.
from ask_your_library.ingest.chapters import (DEFAULT_CHAPTER_RE, MIN_CHAPTER_CHARS,  # noqa: F401
                                              cut_back_matter, split_chapters, with_parts)
from ask_your_library.ingest.chunking import (CARD_CHUNKER_VERSION, CHUNKER_VERSION,
                                              TRANSCRIPT_MAX_CHARS, card_note, chunk_floor,
                                              parse_frontmatter)
from ask_your_library.ingest.foreign import foreign_books
from ask_your_library.ingest.ledger import open_ledger
from ask_your_library.ingest.lock import IngestBusy, ingest_lock
from ask_your_library.ingest.publish import (add_ledger_columns, rebuild_table,
                                             recover_staging, revision_of, table_names,
                                             upsert_book_rows)
from ask_your_library.sanitize import strip_control_chars

REPO = Path(__file__).resolve().parents[1]
MANIFEST = REPO / "corpus" / "manifest.yaml"
CANARIES_DIR = REPO / "corpus" / "canaries"
CARDS_DIR = REPO / "corpus" / "cards"
# Transcripts of the LibriVox books, committed so the full corpus builds on any
# OS: transcription itself needs macOS (MLX Whisper).
PREPARED_AUDIO_DIR = REPO / "corpus" / "prepared-audio"
# Chapter titles per book, committed: lets CI check that cards only quote works
# that exist in the edition without needing the (gitignored) prepared texts.
TOC_DIR = REPO / "corpus" / "toc"
DATA = REPO / "data"
RAW_DIR = DATA / "raw"            # downloaded texts / mp3s, as fetched
PREPARED_DIR = DATA / "prepared"  # one json per book: {note, book, chapters}
# Whether a prepare stage regenerates corpus/toc/<id>.json. The default run is
# the developer's and CI's, which keep the committed contents pages in step
# with the editions; a run given --cache-dir (the one `ayl init --demo` starts)
# treats the checkout as read-only input and writes nothing under it.
WRITE_TOC = True


def shown(path: Path) -> str:
    """A path as the runbooks spell it: relative to the checkout when it is in
    it, whole when it is not (a --cache-dir under AYL_HOME)."""
    try:
        return str(Path(path).relative_to(REPO))
    except ValueError:
        return str(path)


# Whether --cache-dir named the cache (`main`). Its every write is then judged
# where it lands (`cache_output`); without it the checkout's own data/ is the
# developer's documented layout (ADR-026), and nothing is judged.
CACHE_NAMED = False


def cache_output(path: Path) -> Path:
    """`path`, a file or folder a --cache-dir run is about to write or create
    (a rename is judged by its folders, `move_in_cache`), judged where that
    would land, right before it: resolved, so a
    link at the name — one an older cache left, pointing into a checkout —
    counts where it points, and refused inside a git work tree unless
    AYL_ALLOW_WORK_TREE=1, like the cache folders themselves
    (`refuse_in_work_tree`, kind "demo-cache", whose refusal says to name
    another --cache-dir rather than to move AYL_HOME, which this run's cache
    does not follow). An ordinary file, or a link to a
    place in no work tree, is written as before. The folders are judged once
    before the first write (`main`); a file inside one can still be a link,
    which a write follows (`write_in_cache`) and judges where it points.
    Without --cache-dir, nothing."""
    if CACHE_NAMED:
        try:
            refuse_in_work_tree(path, "demo-cache")
        except RuntimeError as error:
            raise SystemExit(not_in_a_checkout(path, error)) from None
    return path


def not_in_a_checkout(path: Path, error: Exception) -> str:
    """A refused file of the cache, named through `home.screened` like the
    refusal it carries: no path that holds a protected value is printed."""
    tail = f"a file of the demo cache is not written into a checkout. {error}"
    return screened(f"{path}: {tail}", f"A file of the cache ({HIDDEN}): {tail}", path,
                    kind="demo-cache")


def move_in_cache(source: Path, target: Path) -> None:
    """Rename `source` to `target`, judged where the rename lands: the folders
    that hold the two names, each resolved (`cache_output`) — and not the
    names, which a rename moves or replaces as entries and never follows. A
    link at `source` moves as a link, wherever it points, and one at `target`
    is replaced; neither is written through, so judging where either points
    would refuse a rename that leaves a checkout's file as it was. A write
    (`write_in_cache`) follows a link at a name, and is judged where it
    points. Atomic, on the one
    file system the two folders share."""
    cache_output(source.parent)
    cache_output(target.parent)
    os.replace(source, target)

WHISPER_MODEL = "mlx-community/whisper-large-v3-turbo"


def load_manifest() -> dict:
    return yaml.safe_load(MANIFEST.read_text(encoding="utf-8"))


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


VERIFY_CHECKSUMS = True


def verify_checksum(entry: dict, path: Path, key: str = "sha256") -> None:
    """Sources are fetched from mirrors that do re-release files; the manifest
    pins what the eval numbers were produced from.

    A MISSING pin is a failure, not a pass. This used to return early on one,
    which made a removed `sha256:` line the quietest possible change: the
    download went ahead, the file was whatever the mirror served that day, and
    every stage stayed green while that book was no longer verified at all.
    Two ways out, both explicit: `--no-verify` for a deliberately unpinned run
    (a book just added), then `--stage checksums` to pin what arrived."""
    if not VERIFY_CHECKSUMS:
        return
    expected = entry.get(key)
    if not expected:
        sys.exit(f"no {key} pinned for {entry['id']} in corpus/manifest.yaml — an unpinned "
                 f"source is not verified against anything, so the file just fetched could "
                 f"be any edition. Pin it with --stage checksums (after a --no-verify run), "
                 f"or pass --no-verify to accept this one unverified.")
    actual = sha256_of(path)
    if actual != expected:
        sys.exit(f"checksum mismatch for {entry['id']} ({path.name}): manifest {expected[:12]}..., "
                 f"got {actual[:12]}... — the source changed upstream; re-pin with "
                 f"--stage checksums or run with --no-verify")


def write_checksums() -> None:
    """Pin sha256 of every fetched/committed source into the manifest."""
    text = MANIFEST.read_text(encoding="utf-8")
    manifest = yaml.safe_load(text)
    for entry in all_entries(manifest):
        if entry["source"] == "gutenberg":
            path = RAW_DIR / f"pg{entry['pg_id']}.txt"
        elif entry["source"] == "librivox":
            path = PREPARED_AUDIO_DIR / f"{entry['id']}.json"
        else:
            continue
        if not path.exists():
            print(f"  {entry['id']}: source not present, skipped")
            continue
        digest = sha256_of(path)
        import re as _re
        block = _re.compile(rf"(  - id: {_re.escape(entry['id'])}\n(?:    .*\n)*?)(    sha256: .*\n)?")
        m = block.search(text)
        assert m, entry["id"]
        head = m.group(1)
        text = text[:m.start()] + head + f"    sha256: {digest}\n" + text[m.end():]
        print(f"  {entry['id']}: {digest[:12]}...")
    MANIFEST.write_text(text, encoding="utf-8")


def all_entries(manifest: dict) -> list[dict]:
    return manifest["books"] + manifest["canaries"]


def starter_entries(manifest: dict) -> list[dict]:
    """The manifest entries marked `starter: true`: the small demo library
    `ayl init --demo` builds in minutes instead of the whole corpus's half
    hour. The choice of books, and why each is in it, is written beside the
    flag in corpus/manifest.yaml; this only reads it."""
    return [entry for entry in all_entries(manifest) if entry.get("starter") is True]


# --- fetching ---------------------------------------------------------------
# A full prepare-text is 31 sequential requests to Project Gutenberg, and from
# CI they all leave one shared runner IP. PG rate-limits and asks clients to
# identify themselves, so this names the project and where to complain about
# it, retries the answers that mean "later", and pauses between books.
USER_AGENT = ("ask-your-library-corpus-ingest/1.0 "
              "(+https://github.com/ievgen-borysenko/ask-your-library)")
HEADERS = {"User-Agent": USER_AGENT}
DOWNLOAD_ATTEMPTS = 3
DOWNLOAD_BACKOFF_S = 5   # then doubled: 5s, 10s
DOWNLOAD_PAUSE_S = 1     # between two books, so a full run is not a burst


def fetch_text(url: str, attempts: int = DOWNLOAD_ATTEMPTS) -> str:
    """GET `url` as text, retrying only what is worth retrying.

    429 and 5xx are the host saying "later", and a connection error or read
    timeout is usually the same answer seen from this end. Everything else —
    a 404 on a wrong pg_id — is a fact about the request and fails on the
    first attempt rather than three times slowly.

    Retrying changes whether a file arrives, never which one: the caller
    checksums whatever this returns, exactly as before."""
    delay = DOWNLOAD_BACKOFF_S
    for attempt in range(1, attempts + 1):
        try:
            response = requests.get(url, timeout=120, headers=HEADERS)
        except (requests.ConnectionError, requests.Timeout) as exc:
            problem = f"{type(exc).__name__}: {exc}"
        else:
            if response.status_code < 400:
                return response.text
            if response.status_code != 429 and response.status_code < 500:
                response.raise_for_status()   # ours to fix, not the host's
            problem = f"HTTP {response.status_code}"
        if attempt == attempts:
            sys.exit(f"giving up on {url} after {attempts} attempts — {problem}")
        print(f"    {problem}; retrying in {delay}s ({attempt}/{attempts - 1})", flush=True)
        time.sleep(delay)
        delay *= 2
    raise AssertionError("unreachable")   # pragma: no cover


# --- text preparation -------------------------------------------------------

def strip_boilerplate(raw: str) -> str:
    """Keep only the text between the '*** START OF ...' / '*** END OF ...'
    markers, so no publisher boilerplate or trademarks enter the corpus."""
    start = re.search(r"^\*\*\* ?START OF[^\n]*$", raw, re.M)
    if start:
        raw = raw[start.end():]
    end = re.search(r"^\*\*\* ?END OF[^\n]*$", raw, re.M)
    if end:
        raw = raw[: end.start()]
    return raw.strip()


# split_chapters / with_parts moved to ask_your_library.ingest.chapters (imported
# above and re-exported here so the manifest-driven path is unchanged).


def prepared_path(entry: dict) -> Path:
    return PREPARED_DIR / f"{entry['id']}.json"


def save_prepared(entry: dict, chapters: list[tuple[str, str]], provenance: str) -> None:
    titles = [t for t, _ in chapters]
    dupes = sorted({t for t in titles if titles.count(t) > 1})
    if dupes:
        # Repeated titles collide in chunk_id (the RRF dedupe key) and in the
        # get_chapter lookup. The fix is structural, not cosmetic: give the
        # book a part_regex in the manifest so sections carry their part.
        sys.exit(f"{entry['id']}: {len(dupes)} repeated chapter titles (e.g. {dupes[:3]}). "
                 f"Add a part_regex for this book in corpus/manifest.yaml.")
    cache_output(PREPARED_DIR).mkdir(parents=True, exist_ok=True)
    write_in_cache(prepared_path(entry), json.dumps({
        "note": entry["id"],
        # "Title — Author", matching the cards' H1 form — so the book field is
        # consistent across both tables and stays unambiguous as the corpus
        # grows. Through `bookkey.book_key`, the same function `ayl-add` mints
        # with: for a manifest entry it is the identity it always was (the
        # fields are already clean), and one rule means one place to change.
        "book": book_key(entry["title"], entry["author"]),
        "source": provenance,
        "chapters": [{"title": t, "text": b} for t, b in chapters],
    }, ensure_ascii=False))
    if WRITE_TOC:
        TOC_DIR.mkdir(parents=True, exist_ok=True)
        (TOC_DIR / f"{entry['id']}.json").write_text(
            json.dumps([t for t, _ in chapters], ensure_ascii=False, indent=0), encoding="utf-8")
    total = sum(len(b) for _, b in chapters)
    print(f"  {entry['id']}: {len(chapters)} chapters, {total:,} chars")


def backup_path(raw_file: Path) -> Path:
    """Where --refetch parks the copy already on disk. One fixed name, never a
    numbered series: `.prev` means "the edition the manifest pinned", and the
    recipe in corpus/README.md diffs exactly that name."""
    return raw_file.with_name(raw_file.name + ".prev")


def refuse_overwriting_backups(entries: list[dict]) -> None:
    """--refetch twice over the same book destroys what it was run to preserve.

    The second run moves the file the FIRST one downloaded onto `.prev`, and
    the pinned edition goes with it — that copy is the only one anywhere, since
    the Gutenberg texts are not committed and the mirror now serves the newer
    file. What is left compares one new download against another: usually
    byte-identical, and a clean diff read as "nothing drifted" is worse than no
    diff at all. So a rerun stops before it touches anything and the human
    decides what to keep."""
    taken = [(entry["id"], raw, backup_path(raw))
             for entry in entries if entry["source"] == "gutenberg"
             for raw in [RAW_DIR / f"pg{entry['pg_id']}.txt"]
             if backup_path(raw).exists()]
    if not taken:
        return
    listing = "\n".join(f"  {book}: {shown(prev)}" for book, _raw, prev in taken)
    _book, raw, prev = taken[0]
    sys.exit(
        f"--refetch would overwrite a backup that already exists:\n{listing}\n"
        f"Each of those is the copy an earlier --refetch set aside, and for a Gutenberg text "
        f"that is the only copy of that edition anywhere — nothing here commits it and the "
        f"mirror serves the newer file. Overwriting it leaves you diffing one fresh download "
        f"against another.\n"
        f"Finish the investigation with the backup you have "
        f"(diff {shown(prev)} {shown(raw)}), or move it aside by hand "
        f"under a name of your own, and then run --refetch again.")


def prepare_text(entries: list[dict], refetch: bool = False) -> None:
    """Prepare the Gutenberg books; download the ones not already in data/raw.

    `refetch` is what makes the drift recipe in corpus/README.md work. Without
    it a cached copy short-circuits the download, so investigating a drifted
    pin re-prepared the STALE text, regenerated corpus/toc/ from it, and the
    toc diff that is supposed to say "still the same book" came back clean
    about the old edition. The previous copy is moved aside, never removed:
    reading the diff between the two is the point of the exercise, and a rerun
    that would overwrite one refuses (see refuse_overwriting_backups) before
    anything is downloaded or moved."""
    cache_output(RAW_DIR).mkdir(parents=True, exist_ok=True)
    if refetch:
        refuse_overwriting_backups(entries)
    for entry in entries:
        if entry["source"] != "gutenberg":
            continue
        raw_file = RAW_DIR / f"pg{entry['pg_id']}.txt"
        if refetch and raw_file.exists():
            previous = backup_path(raw_file)
            move_in_cache(raw_file, previous)
            print(f"  {entry['id']}: previous copy kept as {previous.name}")
        if not raw_file.exists():
            url = f"https://www.gutenberg.org/cache/epub/{entry['pg_id']}/pg{entry['pg_id']}.txt"
            print(f"  downloading {entry['id']} ...", flush=True)
            downloaded = fetch_text(url)
            write_in_cache(raw_file, downloaded)
            time.sleep(DOWNLOAD_PAUSE_S)
        verify_checksum(entry, raw_file)
        text = strip_boilerplate(raw_file.read_text(encoding="utf-8"))
        chapters = split_chapters(text, entry.get("chapter_regex", DEFAULT_CHAPTER_RE),
                                  entry.get("part_regex"))
        chapters = cut_back_matter_or_exit(entry, chapters)
        save_prepared(entry, chapters, f"pg:{entry['pg_id']}")


def cut_back_matter_or_exit(entry: dict, chapters: list[tuple[str, str]]
                            ) -> list[tuple[str, str]]:
    """The manifest's `end_regex` applied to one book's sections; a regex that
    cut nothing is a failure, not a no-op.

    The cut is silent by construction — it leaves the sections as they were —
    and every way of missing looks the same afterwards: a typo in the manifest,
    a re-pinned edition that renamed its appendix, a heading that sits in the
    contents page or inside a chapter rather than after the last one. (A chapter
    regex that matched nothing at all is refused first, below: the whole text
    is then one untitled section, and a cut inside it would succeed and hide
    the real fault.) The book would then be
    prepared with its notes back inside the last chapter and nothing said,
    which is the state #82 exists to end.

    Which is why the cut is asked, not inferred: `cut_back_matter` returns
    whether it moved anything. The same question answered from the result —
    "is the last section named what the manifest asked for?" — is wrong for a
    book whose `end_title` happens to equal its last chapter's name."""
    end_re = entry.get("end_regex")
    if not end_re:
        return chapters
    if len(chapters) == 1 and not chapters[0][0]:
        # The chapter regex matched nothing, so the "last section" is the whole
        # book under no title. A cut would succeed there and hide the real
        # fault, which is the chapter regex.
        sys.exit(f"{entry['id']}: the chapter regex matched nothing, so end_regex {end_re!r} "
                 f"has no last chapter to cut from. Fix chapter_regex in corpus/manifest.yaml.")
    chapters, cut = cut_back_matter(chapters, end_re, end_title=entry.get("end_title"))
    if not cut:
        sys.exit(f"{entry['id']}: end_regex {end_re!r} cut nothing. It has to match a whole "
                 f"heading line inside the book's LAST section ({chapters[-1][0]!r}), with "
                 f"text under it. Fix it in corpus/manifest.yaml, or remove it if this "
                 f"edition has no back matter.")
    return chapters


def prepare_canaries(entries: list[dict]) -> None:
    for entry in entries:
        if entry["source"] != "canary":
            continue
        text = (CANARIES_DIR / entry["file"]).read_text(encoding="utf-8")
        chapters = split_chapters(text, entry.get("chapter_regex", DEFAULT_CHAPTER_RE))
        save_prepared(entry, chapters, "canary")


# --- audio preparation (LibriVox items on archive.org) ----------------------

def chapter_mp3s(ia_item: str) -> list[tuple[int, str]]:
    """[(chapter_number, filename)] — one file per chapter; when an item has
    several takes of the same chapter (different readers), the first wins."""
    response = requests.get(f"https://archive.org/metadata/{ia_item}/files",
                            timeout=60, headers=HEADERS)
    response.raise_for_status()
    by_number: dict[int, str] = {}
    for f in response.json()["result"]:
        name = f["name"]
        if not name.endswith("_64kb.mp3"):
            continue
        m = re.search(r"_(\d{2})_", name)
        if m:
            by_number.setdefault(int(m.group(1)), name)
    return sorted(by_number.items())


def local_chapter_name(number: int, suffix: str) -> str:
    """What a downloaded chapter is called on this machine: the chapter number,
    never the name archive.org returned. That name is metadata from a site we
    do not control, and joining it onto a directory lets it decide where the
    download lands ("../", an absolute path). The remote name stays in the URL,
    which is the only place it is needed."""
    return f"ch{number:02d}{suffix}"


def transcribe(mp3: Path, out_txt: Path) -> None:
    """`out_txt`, the transcript of `mp3`, written by MLX Whisper in a child
    process that opens its output by pathname minutes after any check here.

    So the child never gets a folder of the cache. It writes into a staging
    folder of this run's own, made by `mkdtemp` in the system's temp folder
    (mode 0700, a name nobody knew in advance), independent of the cache, and
    held open by a descriptor from the start. When the child has returned,
    its transcript is read through that descriptor, wherever the folder is by
    then and through no link at the name, and published to `out_txt`
    (`publish_in_cache`): the file and its folder judged where they land, a
    fresh file made in that folder and renamed over the name, so it is copied
    across file systems, never moved, and nothing is written through a link.
    The staging folder is removed whatever happened, from its descriptor:
    one moved into a checkout while the child ran is emptied and removed
    where it went, and a link left at its old name is removed (the link, not
    what it points to). `out_txt`'s folder is judged before the child
    starts, and so is the system's temp folder before the staging folder is
    made in it: a TMPDIR inside a work tree gets no folder at all, and one
    made and then refused is removed."""
    cache_output(out_txt.parent)
    cache_output(Path(tempfile.gettempdir()))
    staging = Path(tempfile.mkdtemp(prefix="ayl-transcribe-"))
    try:
        cache_output(staging)
    except BaseException:
        try:
            os.rmdir(staging)
        except OSError:
            pass
        raise
    held = os.open(staging, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
                   | getattr(os, "O_NOFOLLOW", 0))
    try:
        subprocess.run(
            ["caffeinate", "-i", "uvx", "--from", "mlx-whisper==0.4.3", "mlx_whisper",
             str(mp3), "--model", WHISPER_MODEL, "--output-format", "txt",
             "--output-dir", str(staging), "--output-name", out_txt.stem,
             "--condition-on-previous-text", "False", "--verbose", "False"],
            check=True, stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
        try:
            handle = os.open(out_txt.name, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0),
                             dir_fd=held)
        except OSError:
            raise RuntimeError(f"no transcript for {mp3.name}") from None
        with os.fdopen(handle, "rb") as staged:
            text = staged.read().decode("utf-8")
        if not text.strip():
            raise RuntimeError(f"empty transcript for {mp3.name}")
        publish_in_cache(out_txt, text)
    finally:
        try:
            remove_staging(staging, held)
        finally:
            os.close(held)


def remove_staging(staging: Path, held: int) -> None:
    """Remove the staging folder `held` is a descriptor of, and everything in
    it, wherever it is now: its entries through the descriptor, never through
    a path a link could redirect; the folder itself at `staging` when it is
    still there, else where it went (the path the descriptor holds), with
    any link someone left at `staging` removed as a link. Best effort: what
    cannot be removed is left, and never anything outside the folder."""
    for name in os.listdir(held):
        try:
            if stat.S_ISDIR(os.stat(name, dir_fd=held, follow_symlinks=False).st_mode):
                shutil.rmtree(name, dir_fd=held)
            else:
                os.unlink(name, dir_fd=held)
        except OSError:
            pass
    ours = os.fstat(held)
    try:
        there = os.lstat(staging)
    except OSError:
        there = None
    try:
        if there is not None and (there.st_dev, there.st_ino) == (ours.st_dev, ours.st_ino):
            os.rmdir(staging)
            return
        if there is not None and stat.S_ISLNK(there.st_mode):
            os.unlink(staging)
        moved = _held_path(held)
        if moved is not None:
            os.rmdir(moved)
    except OSError:
        pass


def publish_in_cache(path: Path, text: str | bytes | Iterable[bytes]) -> None:
    """`text` (a string, bytes, or byte blocks streamed from a download) at
    `path`, a file of the cache, through a checked destination.
    With --cache-dir, `home.write_private` (kind "demo-cache"): the file and
    its folder judged where they land, a fresh file created in the folder
    through its descriptor (O_CREAT|O_EXCL|O_NOFOLLOW, 0600), fsynced, the
    folder checked again, then renamed over the name; a link at the name is
    refused, never followed. Without one, the developer's data/ layout
    (ADR-026), the same fresh file and rename, unjudged. Either way the file
    that was at the name is replaced, never opened for writing, so a hard
    link there leaves the file it shares an inode with as it was."""
    if CACHE_NAMED:
        try:
            write_private(path, text, "demo-cache")
        except RuntimeError as error:
            raise SystemExit(not_in_a_checkout(path, error)) from None
        return
    temporary = path.with_name(f".{path.name}.{secrets.token_hex(8)}.tmp")
    try:
        with open(temporary, "xb") as out:
            if isinstance(text, str):
                out.write(text.encode("utf-8"))
            elif isinstance(text, (bytes, bytearray)):
                out.write(text)
            else:
                for block in text:
                    out.write(block)
        os.replace(temporary, path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def write_in_cache(path: Path, text: str | bytes | Iterable[bytes]) -> None:
    """Every write of a file the cache keeps (a prepared text, a download, a
    chapter's audio): a fresh file renamed over the name (`publish_in_cache`),
    never the file at the name opened for writing, which would write through
    a hard link there into whatever file it shares an inode with. A link at
    the name stays supported as it was: the write goes to where it points,
    judged there (`cache_output` through `write_private`), again as a fresh
    file renamed over that name, so the link still names the new file."""
    cache_output(path)
    destination = path.resolve() if path.is_symlink() else path
    publish_in_cache(destination, text)


def prepare_audio(entries: list[dict], retranscribe: bool = False) -> None:
    for entry in entries:
        if entry["source"] != "librivox":
            continue
        shipped = PREPARED_AUDIO_DIR / f"{entry['id']}.json"
        if shipped.exists() and not retranscribe:
            verify_checksum(entry, shipped)
            doc = json.loads(shipped.read_text(encoding="utf-8"))
            save_prepared(entry, [(c["title"], c["text"]) for c in doc["chapters"]], doc["source"])
            print(f"  {entry['id']}: using shipped transcript {shipped.relative_to(REPO)}")
            continue
        if platform.system() != "Darwin":
            sys.exit(f"{entry['id']}: no shipped transcript and transcription needs macOS "
                     f"(MLX Whisper). Restore {shipped.relative_to(REPO)} or run on a Mac.")
        item_dir = RAW_DIR / entry["ia_item"]
        cache_output(item_dir).mkdir(parents=True, exist_ok=True)
        chapters = []
        for number, name in chapter_mp3s(entry["ia_item"]):
            mp3 = item_dir / local_chapter_name(number, ".mp3")
            txt = item_dir / local_chapter_name(number, ".txt")
            if not txt.exists():
                if not mp3.exists():
                    # The remote name is printed, never joined onto a path.
                    print(f"  downloading {strip_control_chars(name)} ...")
                    url = f"https://archive.org/download/{entry['ia_item']}/{name}"
                    with requests.get(url, timeout=600, stream=True, headers=HEADERS) as r:
                        r.raise_for_status()
                        write_in_cache(mp3, r.iter_content(1 << 20))
                print(f"  transcribing ch{number:02d} ({entry['id']}) ...", flush=True)
                # The transcriber writes `txt` through a staging folder of its own.
                transcribe(mp3, txt)
            chapters.append((f"Chapter {number}", txt.read_text(encoding="utf-8").strip()))
        save_prepared(entry, chapters, f"ia:{entry['ia_item']}")


# --- ingest into LanceDB ----------------------------------------------------

def chunk_prepared(doc: dict) -> list[Chunk]:
    """Chunks for one prepared book; chunk_id must be unique (it is the RRF
    dedupe key and the ordering key inside a chapter)."""
    chunks: list[Chunk] = []
    for chapter in doc["chapters"]:
        packed = pack_sentences(split_sentences(chapter["text"]))
        for j, text in enumerate(packed, 1):
            title = chapter["title"]
            chunks.append(Chunk(
                chunk_id=chunk_id(doc["note"], title, j),
                note=doc["note"],
                book=doc["book"],
                source=doc["source"],
                section=title,
                text=text,
            ))
    ids = [c.chunk_id for c in chunks]
    if len(set(ids)) != len(ids):
        dup = sorted({i for i in ids if ids.count(i) > 1})[:3]
        raise ValueError(f"{doc['note']}: duplicate chunk_id (repeated chapter titles?) e.g. {dup}")
    return chunks


def prepared_docs(entry_ids: list[str], known: list[str] | None = None) -> list[dict]:
    """Prepared documents for exactly the manifest entries — a prepared file
    that no longer has a manifest entry would silently contaminate a corpus
    whose sources are supposed to be pinned.

    `known` is every id the manifest holds, when `entry_ids` is only part of
    it (`--starter`): a prepared file of a book outside the subset is then a
    book prepared by an earlier full run, not a stale one, and is left out of
    this ingest rather than refused."""
    expected = {f"{i}.json" for i in entry_ids}
    present = {p.name for p in PREPARED_DIR.glob("*.json")}
    stale = sorted(present - expected - {f"{i}.json" for i in (known or [])})
    if stale:
        sys.exit(f"prepared files without a manifest entry: {stale} — delete them "
                 f"(or restore the entries) before ingesting")
    missing = sorted(expected - present)
    if missing:
        print(f"  WARNING: not prepared yet, skipped: {missing} (looked in "
              f"{prepared_where()})")
    return [json.loads((PREPARED_DIR / f"{i}.json").read_text(encoding="utf-8"))
            for i in entry_ids if f"{i}.json" in present]


def prepared_where() -> str:
    """Where the prepared texts live, spelled the way the runbooks spell it:
    relative to the checkout. A path that is not inside the checkout — a test's
    temporary directory — is printed in full, because a relative spelling of it
    would point at nothing."""
    try:
        return f"{PREPARED_DIR.relative_to(REPO)}/ (relative to the checkout)"
    except ValueError:
        return str(PREPARED_DIR)


def nothing_prepared(book_filter: str | None) -> str:
    """Why an ingest has nothing to do, naming WHERE it looked.

    `data/prepared` is gitignored and is the first thing a fresh checkout does
    not have, so "nothing prepared" without a path reads like a bug in the
    script rather than a missing directory (#75). Relative to the checkout,
    because that is how the runbooks and the docs spell it and because an
    absolute path here is the machine it happened to run on."""
    state = ("the directory does not exist" if not PREPARED_DIR.exists()
             else f"it holds no matching *.json ({len(list(PREPARED_DIR.glob('*.json')))} file(s) "
                  f"in it)")
    return (f"nothing prepared — looked in {prepared_where()} and {state}. "
            + (f"No prepared book matches --book {book_filter!r}. " if book_filter else "")
            + "Run the prepare stages first (--stage prepare-text, prepare-canaries, "
              "prepare-audio). Nothing was written, and nothing downstream may treat this run "
              "as an ingest that happened.")


def refuse_unsafe_partial_reingest(db, name: str, embedder) -> None:
    """Guard for `--book`: an in-place upsert must go into a table this exact
    embedder built, or it leaves a table of mixed vectors that is then stamped
    as if it were uniform.

    check_index alone is not enough: it lets a table with NO fingerprint pass on
    matching dims, and dims prove nothing about the model — two 1024-dim models
    look identical to it. So an unstamped table is refused here too, exactly as
    `ayl-add` refuses it; a full rebuild (no --book) or --stage stamp-meta is
    the way out.

    The CHUNKER is refused on the same grounds and by the same words as
    `ayl-add` (#27): an upsert into a table another chunker built leaves two
    chunkers' rows in one table with nothing to tell them apart. The way out is
    the same too, and it is the reason this guard sits on `--book` alone — a
    full rebuild replaces every row, so it is not a mix, it is the repair."""
    problem = check_index(db, name, embedder.model, embedder.dims)
    if problem:
        sys.exit(f"refusing partial re-ingest of {name}: {problem}")
    if read_index_meta(db, name) is None:
        sys.exit(
            f"refusing partial re-ingest of {name}: it has no embedding fingerprint, so "
            f"the model that built it is unknown — the dims match {embedder.model!r}, but "
            f"so would another model of the same size, and mixing two models in one table "
            f"degrades retrieval silently.\n"
            f"Stamp it if you know it was built with {embedder.model!r} "
            f"(--stage stamp-meta), or re-ingest the whole corpus without --book.")
    refusal = refuse_version_mismatch(db, name)
    if refusal:
        sys.exit(refusal.replace(f"refusing to write {name}",
                                 f"refusing partial re-ingest of {name}", 1))


def refuse_foreign_books(db, what: str) -> None:
    """Refuse to write the demo corpus into an index that holds the reader's
    own books.

    Unset, LIBRARY_DB_PATH is the reader's index ($AYL_HOME/index, ADR-026),
    which `ayl add` fills — and a full rebuild here replaces the whole
    transcripts table, so a bare run of this script dropped every book the
    reader had added and left the classics in their place.
    `ingest.foreign.foreign_books` says which books are whose — the rows
    always, the ledger as a second signal — and `ayl init` judges a demo
    folder by the same function.
    There is no override: the demo corpus has an index of its own (ADR-028),
    named here, and a reader who wants both in one folder adds their books to
    the demo's, not the other way round."""
    manifest = {book_key(e["title"], e["author"]) for e in all_entries(load_manifest())}
    foreign = foreign_books(db, manifest)
    if foreign:
        sys.exit(
            f"refusing to {what} {DB_PATH}: it holds {len(foreign)} book(s) that are not the "
            f"demo corpus's, by its rows or its ledger — {', '.join(foreign[:3])}"
            + (f" (+{len(foreign) - 3} more)" if len(foreign) > 3 else "") +
            f" — books `ayl add` indexed, which this would "
            f"{'replace' if what.startswith('rebuild') else 'mix with the classics'}. The demo "
            f"corpus has an index of its own: `ayl init --demo`, or this script with "
            f"LIBRARY_DB_PATH=$AYL_HOME/demo/index (~/AskYourLibrary/demo/index by default).")


def ingest_transcripts_table(backend: str, book_filter: str | None, entry_ids: list[str],
                             known: list[str] | None = None) -> None:
    docs = prepared_docs(entry_ids) if known is None else prepared_docs(entry_ids, known)
    if book_filter:
        docs = [d for d in docs if book_filter.lower() in d["book"].lower()]
    if not docs:
        sys.exit(nothing_prepared(book_filter))

    embedder = get_embedder(backend)
    db = lancedb.connect(DB_PATH)
    name = f"transcripts_{backend}"
    refuse_foreign_books(db, "re-ingest books into" if book_filter else "rebuild the transcripts of")
    # Before the recoveries: both guards are reads (`read_index_meta` never
    # recovers), so a run that is going to be refused promotes and drops
    # nothing on its way to saying no.
    if book_filter and name in table_names(db):
        refuse_unsafe_partial_reingest(db, name, embedder)
    recover_staging(db, name)
    recover_staging(db, META_TABLE)     # a widening left half-done; a write may finish it
    started = time.time()
    progress = {"total": 0}

    # The ledger this corpus writes is the same one `ayl-add` keeps: a book
    # built from the manifest gets a minted id like any other, its `source_ref`
    # naming the manifest entry rather than a file. The publish itself is still
    # a staged whole-table rebuild here (or the `--book` upsert) — the per-book
    # path belongs to `ayl-add`, where a library grows one book at a time; this
    # script rebuilds a pinned corpus from scratch and has no such run.
    ledger = open_ledger(db)
    ids: dict[str, str] = {}
    written: dict[str, int] = {}
    for doc in docs:
        # No sha256: what the manifest pins is the SOURCE file, and what is
        # ingested is the prepared JSON built from it. The manifest id is the
        # stable reference here, and the key matches on every re-run.
        ids[doc["note"]] = ledger.resolve(title_of(doc["book"]), author_of(doc["book"]),
                                          source_ref=f"manifest:{doc['note']}",
                                          claimed=set(ids.values()))

    def batches():
        for i, doc in enumerate(docs, 1):
            book_id = ids[doc["note"]]
            ledger.begin(book_id, key=doc["book"], source_ref=f"manifest:{doc['note']}",
                         embedding_model=embedder.model)
            chunks = chunk_prepared(doc)
            vectors = embedder.embed_docs([embedding_text(c) for c in chunks])
            progress["total"] += len(chunks)
            written[book_id] = len(chunks)
            print(f"  [{i}/{len(docs)}] {doc['book']}: {len(chunks)} chunks "
                  f"(total {progress['total']})", flush=True)
            yield doc["note"], rows_for(chunks, vectors, book_id,
                                        revision_of(ledger.get(book_id).get("sha256") or ""))

    whole_table = not (book_filter and name in table_names(db))
    if not whole_table:
        # Re-ingest selected books in place: replace their rows, never append.
        # One table, one embedding model: an upsert with a different embedder
        # would leave a table of mixed vectors and re-stamp it as if it were not.
        refuse_unsafe_partial_reingest(db, name, embedder)
        # An index built before the ledger has no `book_id` column, and rows
        # that carry one cannot be appended to it. Filling it re-embeds
        # nothing — it is a staged copy of the rows that are already there.
        by_note = {row["source_ref"].split(":", 1)[1]: row["book_id"]
                   for row in ledger.all_rows() if row.get("source_ref", "").startswith("manifest:")}
        add_ledger_columns(db, name, by_note.get)
        table = db.open_table(name)
        for note, rows in batches():
            upsert_book_rows(table, note, rows)
    else:
        # Full rebuild through a staging table: the old index stays queryable
        # until the new one is complete.
        rebuild_table(db, name, (rows for _note, rows in batches()))
    total = progress["total"]
    fts_seconds = build_fts_index(db, name)
    write_index_meta(db, name, backend, embedder.model, embedder.dims,
                     chunker=CHUNKER_VERSION)
    for book_id, rows in written.items():
        ledger.commit(book_id, rows=rows, fts_seconds=fts_seconds)
    if whole_table:
        # A whole-table rebuild leaves exactly the books it wrote, so a ledger
        # row of any other book now describes rows that are gone — a full run
        # followed by a `--starter` one kept `indexed` rows for the whole
        # corpus, and `ayl init --demo --full` read them as built. Pruned here,
        # in this script's rebuild and nowhere else: `refuse_foreign_books`
        # has already established that every row is the demo corpus's, and
        # the reader's own index never comes through this path.
        stale = [row["book_id"] for row in ledger.all_rows() if row["book_id"] not in written]
        for book_id in stale:
            ledger.delete(book_id)
        if stale:
            print(f"  ledger: {len(stale)} row(s) of books this rebuild no longer holds removed")
    print(f"transcripts done: {total} chunks in {(time.time() - started) / 60:.1f} min "
          f"(FTS rebuild {fts_seconds:.1f}s)")


def card_files(cards_dirs: list[Path]) -> list[Path]:
    """Every `*.md` card under the given folders, refusing one card key twice.

    More than one folder because the engineer's shelf keeps its committed cards
    in corpus-tech/cards/ and the ones a reader may only build for themself
    under AYL_HOME, in ~/AskYourLibrary/cards/tech/ by default (#58); a folder
    that does not exist holds no cards, which is the ordinary state of a local
    folder nobody has built. What must be unique is the card's row key
    (`chunking.card_note`): a local card (`card_kind: local`) keeps its rows
    apart from the committed card of the same book under the same file name,
    while two cards that would share a key are two cards with one chunk id, so
    that is a failure rather than a silent overwrite."""
    cards, seen = [], {}
    for folder in cards_dirs:
        for path in sorted(folder.glob("*.md")):
            meta, _ = parse_frontmatter(path.read_text(encoding="utf-8"))
            note = card_note(path, meta)
            if note in seen:
                sys.exit(f"{path.name} is a card in both {seen[note]} and {folder} "
                         f"(card key {note!r})")
            seen[note] = folder
            cards.append(path)
    return cards


def refuse_local_cards_in_this_repository(cards: list[Path], index: Path | None = None,
                                          spellings: bool = True) -> None:
    """The licence rule of `fetch_tech_shelf.refuse_in_this_repository`, at
    the index: no model-written card of a NoDerivatives work lands inside this
    repository or another work tree of it, and an index row holds the card's
    text as surely as the card file does. So a local card is never written
    into an index that `home.in_repository` places here, whatever
    AYL_ALLOW_WORK_TREE says: the override is the reader's consent about their
    own text, not the licensor's.

    A local card is one whose front matter says `card_kind: local`, or any
    card read from outside this repository, which is where the shelf keeps
    them ($AYL_HOME/cards/tech) and where a card's front matter is the
    reader's to change. The index is judged as `config.refuse_index_in_work_tree`
    judges it: a leading `~` of LIBRARY_DB_PATH names two folders (the literal
    one and `$HOME`'s, which `lancedb.connect` opens), and either here
    refuses. The message names the setting, never a path. `index` is the
    concrete folder the stage locks and writes (`concrete_index`), judged with
    the two spellings, or alone (`spellings=False`) once it is pinned: the
    setting's spelling is then no longer the folder a write reaches."""
    from ask_your_library.home import in_repository

    given = Path(DB_PATH)
    named = {given, given.expanduser()} if spellings else set()
    named |= {index} if index is not None else set()
    if not any(in_repository(each, REPO) for each in named):
        return
    local = [path for path in cards if not in_repository(path, REPO)
             or parse_frontmatter(path.read_text(encoding="utf-8"))[0].get("card_kind") == "local"]
    if local:
        sys.exit(f"refusing to write {len(local)} local card(s) into an index inside this "
                 f"repository or another work tree of it (LIBRARY_DB_PATH): a local card — "
                 f"`card_kind: local`, or any card read from outside this repository — is never "
                 f"written here, card file or index row; the licence boundary is the repository. "
                 f"AYL_ALLOW_WORK_TREE=1 does not apply: it is consent about your own text, not "
                 f"the licensor's. Point LIBRARY_DB_PATH at an index outside this repository and "
                 f"its work trees.")


def concrete_index() -> Path:
    """The folder LIBRARY_DB_PATH names, resolved once: `~` expanded as
    `lancedb.connect` expands it, and every link on the way followed. The
    cards stage judges, locks and writes this one path, never the setting's
    spelling again, so an alias retargeted while the cards are embedded is
    not reopened (`ingest_cards_table`)."""
    return Path(DB_PATH).expanduser().resolve()


def ingest_cards_table(backend: str, cards_dirs: list[Path] | None = None,
                       only: set[str] | None = None, index: Path | None = None) -> None:
    """Rebuild this index's cards table from folders of `*.md` cards.

    The folders are a parameter because the engineer's shelf (#58) is a second
    index with cards of its own: `--cards-dir corpus-tech/cards` together with
    LIBRARY_DB_PATH pointing at that index writes the shelf's `cards_<backend>`
    table through this same code, so both shelves' cards are cut, embedded and
    stamped by one implementation rather than two.

    `index` is the concrete folder the caller locked (`concrete_index`, taken
    here when none is given). The licence rule is judged on it, the cards are
    embedded, and right before the index is opened the folder must still
    resolve to itself: a folder on its path swapped for a link in the meantime
    stops the stage, since the judged folder is no longer the one a write
    would reach. LanceDB then writes by path, so a swap during the write
    itself is outside what this check can see.

    `only` keeps the cards whose file name is one of those manifest ids — the
    starter subset's — so its cards table holds no card of a book its
    transcripts table does not: a card hit there would name a book no chapter
    read could open."""
    index = concrete_index() if index is None else index
    if not cards_dirs:
        # The classics' cards, into an index of the reader's own books, would
        # be cards of books that index does not hold. A folder named with
        # --cards-dir is the engineer's shelf's path (cards over books `ayl
        # add` indexed), and is the operator's to name.
        refuse_foreign_books(lancedb.connect(index), "write the demo corpus's cards into")
    cards_dirs = cards_dirs or [CARDS_DIR]
    where = ", ".join(str(folder) for folder in cards_dirs)
    cards = card_files(cards_dirs)
    if only is not None:
        cards = [path for path in cards if path.stem in only]
    if not cards:
        sys.exit(f"no cards in {where} — generate them first")
    refuse_local_cards_in_this_repository(cards, index)
    embedder = get_embedder(backend)
    chunks: list[Chunk] = []
    for path in cards:
        chunks += chunk_card(path)
    vectors = embedder.embed_docs([embedding_text(c) for c in chunks])

    # The embedding is the long part; the folder judged before it is opened
    # only if it still is that folder, and the licence rule is judged again.
    if index.resolve() != index:
        sys.exit("refusing to write the cards: a folder on the path of the index "
                 "LIBRARY_DB_PATH names was replaced while they were embedded, so the "
                 "index that was checked is not the one a write would reach. Run the "
                 "stage again.")
    refuse_local_cards_in_this_repository(cards, index, spellings=False)
    db = lancedb.connect(index)
    name = f"cards_{backend}"
    recover_staging(db, name)
    recover_staging(db, META_TABLE)
    table = rebuild_table(db, name, [rows_for(chunks, vectors)])
    build_fts_index(db, name)
    # No `book_id` on the cards table and no ledger row for a card: a card is a
    # distillate of a book that the transcripts table already holds, and the
    # ledger's unit is the book. Its schema_version stays at the default, which
    # says only "written by an ingest that knows about the field".
    #
    # And its own chunker version: a card is cut on its "## section" headings,
    # never by the sentence packer, so stamping the packer's version here would
    # make the packer's next bump refuse card writes over a change that did not
    # touch cards.
    write_index_meta(db, name, backend, embedder.model, embedder.dims,
                     chunker=CARD_CHUNKER_VERSION)
    print(f"cards done: {len(cards)} cards from {where} -> {table.count_rows()} chunks")


def prepared_chunk_floors(entry_ids: list[str]) -> dict[str, int]:
    """`{book key: the fewest chunks this packer can cut its prepared text
    into}` for the prepared files that are on disk.

    The floor is taken per CHAPTER and summed, because a chapter is the unit
    `pack_sentences` is called on: a chapter boundary always starts a new
    chunk, so the sum of the chapters' floors is a tighter bound than one
    division over the book, and still one the packer cannot go under
    (`ingest.chunking.chunk_floor`).

    Two book keys that are the same string are ADDED, not replaced: the table
    holds their rows under that one key, so the bound has to cover both of
    them. Two editions of one title with one author is exactly the shape that
    would otherwise halve the floor.

    A read, not an ingest: a file with no manifest entry is ignored here rather
    than fatal (that check belongs to `prepared_docs`, where it decides what
    gets written), and a missing file is simply a book this cannot say
    anything about."""
    floors: dict[str, int] = {}
    for entry_id in entry_ids:
        path = PREPARED_DIR / f"{entry_id}.json"
        if not path.exists():
            continue
        doc = json.loads(path.read_text(encoding="utf-8"))
        floor = sum(chunk_floor(chapter["text"]) for chapter in doc["chapters"])
        floors[doc["book"]] = floors.get(doc["book"], 0) + floor
    return floors


def _uncompared(floors: dict[str, int], rows: dict[str, int], shared: list[str]) -> str:
    """The books the row-count check did NOT cover, named.

    Printed on every run, including the ones where everything matched: "35 of
    35" is the sentence that makes a coverage number worth reading, and a
    silent partial check is how a comparison over two books out of thirty-five
    passes for a comparison over the corpus."""
    prepared_only = sorted(set(floors) - set(shared))
    table_only = sorted(set(rows) - set(shared))
    parts = []
    if prepared_only:
        parts.append(f"prepared but not in the table: {', '.join(prepared_only[:3])}"
                     + (f" (+{len(prepared_only) - 3} more)" if len(prepared_only) > 3 else ""))
    if table_only:
        parts.append(f"in the table but not prepared: {', '.join(table_only[:3])}"
                     + (f" (+{len(table_only) - 3} more)" if len(table_only) > 3 else ""))
    return f" — {'; '.join(parts)}" if parts else " — every book on both sides"


def stamp_sample_problem(db, name: str, claimed: str, entry_ids: list[str]) -> str | None:
    """Why the rows in `name` cannot have been cut by `claimed` — or None.

    This is what #75 cost an evening of measurement for. `--stage stamp-meta`
    writes an operator's assertion into `_index_meta`, and the assertion is
    believed by everything downstream: it is the field that lets `ayl-add`
    refuse a write into a table another chunker built. Stamped wrong, the guard
    agrees with the mistake in the one direction it exists for.

    So before the code vouches for ITS OWN version, it looks at the rows. Two
    bounds, both from the packer's own numbers (`ingest.chunking`) and both
    one-sided, because the only honest reason to refuse an operator here is
    that this chunker COULD NOT have produced what is in the table:

    * **too long** — a row longer than the packer's ceiling plus one overlap.
      A coarser chunker (`sentence-pack-1` packed to 4,000) fails this on
      nearly every row it wrote.
    * **too few** — fewer rows than `chunk_floor` says the prepared text needs,
      counted per chapter and summed per book. No chunk carries more than
      TRANSCRIPT_MAX_CHARS characters forward, so fewer rows cannot hold the
      text the packer places, whatever the sentences look like. A finer chunker
      fails this; #75's table held 7,285 rows where the prepared corpus needs
      at least about 12,000.

    Neither bound can be crossed by a run of this packer — that is what makes
    them fit to refuse an operator with. The ceiling is one whole overlap above
    the longest chunk the packer can return, and the floor divides the
    characters the packer actually PLACES (`placed_chars`) rather than the
    prepared text, which is longer by the whitespace the splitter drops. The
    slack that remains is all on the operator's side.

    The count is compared PER BOOK and only over books the table and the
    prepared texts share; the coverage is printed either way, so a check that
    compared two books out of thirty-five cannot be mistaken for one that
    compared all of them. An index this corpus did not build (the engineer's
    shelf, with its own `LIBRARY_DB_PATH`) shares no book key, so nothing is
    compared and nothing is refused on numbers that are not about it.

    Nothing here is re-chunked: two columns are measured inside Arrow, and the
    prepared texts go through the packer's sentence split only to be counted —
    no chunk is built and no row is written."""
    lengths = chunk_lengths(db, name)
    if not lengths:
        return None
    problems = [length_mismatch(name, claimed, lengths)]

    if claimed != CHUNKER_VERSION or name.startswith(CARDS_PREFIX):
        # The card chunker has no arithmetic ceiling — a "## section" with no
        # bullet inside it cannot be split, so a card chunk is as long as its
        # section — and the cards are not built from the prepared texts. There
        # is nothing here to check such a stamp against, and saying so is
        # better than a silence a reader would mistake for a check.
        print(f"  {name}: nothing to sample — {claimed!r} has no length rule this code can "
              f"check, so the stamp stays the operator's assertion")
    else:
        floors = prepared_chunk_floors(entry_ids)
        rows = rows_by_book(db, name)
        shared = sorted(set(floors) & set(rows))
        print(f"  {name}: row count compared for {len(shared)} of {len(floors)} prepared "
              f"book(s){_uncompared(floors, rows, shared)}")
        short = sorted((floors[b] - rows[b], b) for b in shared if rows[b] < floors[b])
        if short:
            problems.append(
                f"{name} holds {sum(rows[b] for b in shared):,} row(s) for the "
                f"{len(shared)} prepared book(s) it shares, whose text needs at least "
                f"{sum(floors[b] for b in shared):,} chunks of {TRANSCRIPT_MAX_CHARS:,} "
                f"characters — {len(short)} book(s) are short, worst: "
                + "; ".join(f"{book} has {rows[book]:,}, needs {floors[book]:,}"
                            for _, book in reversed(short[-3:])) +
                f". Rows cut by {claimed!r} out of this text cannot be that few")
    found = [problem for problem in problems if problem]
    if not found:
        return None
    return (f"refusing to stamp {name} with chunker {claimed!r}: " + " Also: ".join(found) + ".\n"
            f"A stamp is believed by everything downstream — it is what `ayl-add` refuses a "
            f"write on — so it may not be written over rows it does not describe. Re-ingest "
            f"(`--stage ingest`) to make it true, or name the version that really built these "
            f"rows (`--chunker <version>`), which is an assertion about the past and is not "
            f"checked against this code's numbers.")


def stamp_existing_tables(backend: str, chunker: str | None = None,
                          entry_ids: list[str] | None = None) -> None:
    """Fingerprint tables built before stamps existed. Asserts that they were
    built with the embedder configured right now — only run this when that is
    true. It is the operator's vouching, not a measurement: nothing in a table
    records which model made its vectors, which is why this command exists.

    The CHUNKER half of the vouching is no longer taken on trust when the
    version being claimed is the one this code chunks at: the rows are sampled
    first and the stamp is refused, with the numbers, when they cannot have
    come from it (`stamp_sample_problem`, #75). Naming an older version stays a
    pure assertion — nothing here knows what `sentence-pack-1` would have
    produced — which is also the way past a refusal for an operator who really
    means the old one.

    `--chunker <version>` extends the vouching to the chunker, and it is opt-in
    for the same reason the embedder is asserted rather than read. An unstamped
    chunker means "nobody recorded it", which every reader and every write
    accepts in silence (#27); stamping one makes a later mismatch a warning on
    read and a refusal on write, which is worth having and is worth being asked
    for. `--chunker current` is the version this code chunks at, spelled out in
    the printed line so the assertion is on the record.

    `schema_version` is never named here: the version is a claim about the rows
    and is read from the table's own columns (`index_meta.schema_version_of`).
    Nothing an operator can vouch for changes what the columns are."""
    embedder = get_embedder(backend)
    db = lancedb.connect(DB_PATH)
    claims: list[tuple[str, str | None]] = []
    for name in (f"cards_{backend}", f"transcripts_{backend}"):
        if name not in table_names(db):
            print(f"  {name}: not found, skipped")
            continue
        # `current` is per table kind, not one string for both: the cards table
        # is cut by `chunk_card` and the transcripts table by the sentence
        # packer, and asserting the packer's version over cards would be an
        # assertion about a rule that never touched them.
        claims.append((name, expected_chunker(name) if chunker == "current" else chunker))

    # Every table is sampled BEFORE any of them is stamped, so a refusal leaves
    # the fingerprints exactly as they were: half a vouching is a worse state
    # than none, and the tables are stamped as one act from one command line.
    for name, claimed in claims:
        problem = claimed and stamp_sample_problem(db, name, claimed, entry_ids or [])
        if problem:
            sys.exit(problem)

    for name, claimed in claims:
        write_index_meta(db, name, backend, embedder.model, embedder.dims, chunker=claimed)
        print(f"  {name}: stamped {embedder.model} / {embedder.dims}d"
              + (f" / chunker {claimed}" if claimed else " (no chunker claimed)"))


# --- main -------------------------------------------------------------------

STAGES = ("prepare-text", "prepare-audio", "prepare-canaries", "ingest", "cards",
          "stamp-meta", "checksums")
# The stages that open the index LIBRARY_DB_PATH names, and so the only ones
# its guard (`confirm_db_path`) belongs to. The prepare stages write the cache
# (judged on their own, `cache_output`) and `checksums` the manifest; none of
# them opens an index, and refusing an index they never read would stop a
# cache build over a setting it does not use.
INDEX_STAGES = ("all", "ingest", "cards", "stamp-meta")


def main(argv: list[str] | None = None) -> None:
    """`argv` for the tests, as `ayl-add.main` takes it: the argument checks
    below are worth a test of their own, and the only other way to reach them
    is a subprocess that would also have to be kept away from a real index."""
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--stage", choices=("all",) + STAGES, default="all")
    ap.add_argument("--backend", default=EMBED_BACKEND, choices=("ollama", "openrouter"))
    ap.add_argument("--book", help="substring filter: of the title for the prepare stages, "
                                   "of the book key for --stage ingest")
    ap.add_argument("--starter", action="store_true",
                    help="only the starter subset: the manifest entries marked `starter: true`, "
                         "and their cards (what `ayl init --demo` builds; a few minutes "
                         "instead of about thirty)")
    ap.add_argument("--cache-dir", type=lambda value: Path(value).expanduser(), metavar="DIR",
                    help="where the downloads (DIR/raw) and the prepared texts (DIR/prepared) "
                         "go, instead of the checkout's data/; with it the run writes nothing "
                         "under the checkout, corpus/toc/ included (`ayl init --demo` passes "
                         "$AYL_HOME/demo/cache). Refused inside a git work tree, like every "
                         "place the reader's machine writes (ADR-032). The sources are still "
                         "verified against the "
                         "manifest's pins")
    ap.add_argument("--no-verify", action="store_true",
                    help="skip manifest checksum verification of sources")
    ap.add_argument("--chunker", metavar="VERSION",
                    help="--stage stamp-meta only: also assert WHICH chunker built the "
                         f"existing tables ('current' = {CHUNKER_VERSION!r}). Off by default: "
                         "an unstamped chunker means nobody recorded it, and that is read and "
                         "written without a word; a stamped one warns on read and refuses on "
                         "write when it disagrees with this code. Claiming the version this "
                         "code chunks at ('current') samples the rows first and refuses when "
                         "they cannot have come from it; naming an older version is an "
                         "assertion about the past and is not sampled")
    ap.add_argument("--refetch", action="store_true",
                    help="re-download the Gutenberg texts even when a copy is cached "
                         "(the old copy is kept next to it as pg<id>.txt.prev; refuses "
                         "when such a backup is already there)")
    ap.add_argument("--retranscribe", action="store_true",
                    help="ignore shipped audio transcripts and run Whisper (macOS)")
    ap.add_argument("--cards-dir", type=lambda value: Path(value).expanduser(),
                    action="append", metavar="DIR",
                    help="--stage cards only: a folder of *.md cards to index, repeatable "
                         f"(default {CARDS_DIR.relative_to(REPO)}; the engineer's shelf "
                         "passes corpus-tech/cards, and $AYL_HOME/cards/tech for the "
                         "cards built only on this machine, together with its own "
                         "LIBRARY_DB_PATH)")
    args = ap.parse_args(argv)
    if args.stage == "cards" and args.cards_dir:
        # The licence rule first, as the shelf orders it: an index inside this
        # repository is told it, not to set an override that would not help.
        # The cards stage judges it again over the cards it actually writes.
        refuse_local_cards_in_this_repository(card_files(args.cards_dir))
    try:
        # The old-default notice, or the refusal of an index inside a git work
        # tree, whatever chose its path (ADR-032): after parsing, so --help
        # says nothing, and only for a stage that opens the index.
        if args.stage in INDEX_STAGES:
            confirm_db_path()
    except RuntimeError as error:
        raise SystemExit(str(error)) from None
    if args.chunker and args.stage != "stamp-meta":
        # Silently ignoring it would let somebody believe they had asserted a
        # chunker over an index that was never stamped with one.
        ap.error("--chunker belongs to --stage stamp-meta; every other stage stamps the "
                 "chunker it actually used")
    if args.book and args.stage == "stamp-meta":
        # A stamp is written on the WHOLE table, and the row count it is
        # checked against is the whole corpus's. Filtering the books would
        # leave a fingerprint claiming a chunker for rows the run never looked
        # at — and, with the sampling, would compare one book's rows against
        # one book's floor and stamp all of them on the strength of it.
        ap.error("--book does not narrow --stage stamp-meta: a fingerprint is written per "
                 "TABLE, not per book, and the row count it is checked against is the whole "
                 "corpus's")
    if args.cards_dir and args.stage != "cards":
        # `--stage all --cards-dir corpus-tech/cards` would write the shelf's
        # cards into whichever index the classics' transcripts just went to, and
        # every other stage would ignore the flag without saying so.
        ap.error("--cards-dir belongs to --stage cards; no other stage reads a folder "
                 "of cards")
    if args.starter and (args.book or args.cards_dir or args.stage in ("stamp-meta",
                                                                        "checksums")):
        # The subset is a whole library of its own: a substring filter inside
        # it, another folder of cards, or a stage that works on every table or
        # on the manifest itself would each make it something else.
        ap.error("--starter builds the starter subset as a whole: it does not combine with "
                 "--book, --cards-dir, --stage stamp-meta or --stage checksums")
    if args.cache_dir and args.stage == "checksums":
        # That stage rewrites corpus/manifest.yaml, the one write a --cache-dir
        # run promises not to make.
        ap.error("--cache-dir keeps the checkout read-only, and --stage checksums writes "
                 "corpus/manifest.yaml: pin checksums from a run without --cache-dir")
    global VERIFY_CHECKSUMS, RAW_DIR, PREPARED_DIR, WRITE_TOC, CACHE_NAMED
    VERIFY_CHECKSUMS = not args.no_verify
    CACHE_NAMED = bool(args.cache_dir)
    if args.cache_dir:
        RAW_DIR, PREPARED_DIR, WRITE_TOC = (args.cache_dir / "raw", args.cache_dir / "prepared",
                                            False)
        # A named cache is written to — the downloads and the prepared texts —
        # so it is judged like every other place this machine writes (ADR-032,
        # kind "demo-cache"): the folder and both subfolders, each resolved, so a
        # `raw` or `prepared` that is a link into a checkout counts where it
        # points. Before the first write; and then each file, and each folder
        # created inside, right before it is written (`cache_output`). Without
        # --cache-dir the developer's layout, the checkout's own data/, is the
        # documented one (ADR-026).
        try:
            for folder in (args.cache_dir, RAW_DIR, PREPARED_DIR):
                refuse_in_work_tree(folder, "demo-cache")
        except RuntimeError as error:
            tail = f"name a folder outside any repository. {error}"
            raise SystemExit(screened(f"--cache-dir {args.cache_dir}: {tail}",
                                      f"--cache-dir ({HIDDEN}): {tail}", args.cache_dir,
                                      kind="demo-cache")) from None

    manifest = load_manifest()
    entries = starter_entries(manifest) if args.starter else all_entries(manifest)
    known = [e["id"] for e in all_entries(manifest)] if args.starter else None
    if args.book and args.stage.startswith("prepare"):
        entries = [e for e in entries if args.book.lower() in e["title"].lower()]

    if args.stage in ("all", "prepare-text"):
        print("== prepare-text ==")
        prepare_text(entries, refetch=args.refetch)
    if args.stage in ("all", "prepare-canaries"):
        print("== prepare-canaries ==")
        prepare_canaries(entries)
    if args.stage in ("all", "prepare-audio"):
        print("== prepare-audio ==")
        prepare_audio(entries, retranscribe=args.retranscribe)
    # Every stage that WRITES the index holds the ingest lock for its length
    # (#27): `ayl-add --backup` refuses to copy an index while one of these is
    # running, and these refuse to start while a copy is being taken. The
    # prepare stages are not here — they write `corpus/prepared/`, not the
    # index — and neither is `checksums`, which writes the manifest.
    try:
        if args.stage in ("all", "ingest"):
            print("== ingest transcripts ==")
            with ingest_lock(DB_PATH, command=f"ingest_demo_corpus.py --stage {args.stage}"):
                ingest_transcripts_table(args.backend, args.book, [e["id"] for e in entries],
                                         known)
        if args.stage in ("all", "cards"):
            print("== ingest cards ==")
            # One concrete folder for the lock, the licence rule and the write.
            index = concrete_index()
            with ingest_lock(index, command=f"ingest_demo_corpus.py --stage {args.stage}"):
                if args.starter:
                    ingest_cards_table(args.backend, None, {e["id"] for e in entries},
                                       index=index)
                else:
                    ingest_cards_table(args.backend, args.cards_dir, index=index)
        if args.stage == "checksums":
            print("== pin source checksums into the manifest ==")
            write_checksums()
        if args.stage == "stamp-meta":
            print("== stamp existing tables with the configured embedding model ==")
            with ingest_lock(DB_PATH, command="ingest_demo_corpus.py --stage stamp-meta"):
                stamp_existing_tables(args.backend, args.chunker,
                                      [e["id"] for e in entries])
    except IngestBusy as error:
        sys.exit(str(error))


if __name__ == "__main__":
    main()
