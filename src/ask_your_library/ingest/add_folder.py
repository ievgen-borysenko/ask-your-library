"""`ayl-add <folder>`: index a folder of .txt / .md / .epub / .pdf books into the agent's LanceDB.

The demo corpus is built from a checksum-pinned manifest; this is the generic
path for your own library. Everything downstream is the demo pipeline's code —
`chapters.split_book_sections` for sections, `chunking` for chunks, the
configured embedder (local Ollama bge-m3 by default), `publish` for the staged
write and `index_meta` for the embedding fingerprint — so a folder of your own
files is chunked and stamped exactly like the demo corpus.

    ayl add ~/books
    ayl add ~/books --db ~/my-lancedb      # another index than the configured one
    ayl add ~/books --dry-run              # what would be indexed, no embedding

(From a clone, each after `uv run`.)

One file = one book. The book key ("Title — Author", the form the agent cites
and filters on) is taken from, in order:

1. a YAML front matter block at the top of the file (`title:` / `author:`);
2. the first line, when it is a standalone title line ("Title — Author" or
   "Title by Author"); that line is then dropped from the body;
3. the file name: "Title - Author.txt" -> "Title — Author"; "Title.txt" ->
   "Title — Unknown".

An .epub takes its key from the package metadata (`dc:title`, `dc:creator`)
and its chapters from the spine and the navigation document (`epub.py`); with
no `dc:title` it falls back to rule 3. A .pdf takes its key from the
document information dictionary or XMP (`/Title`, `/Author`), its sections from
the outline, or one per page without one (`pdf.py`); with no title it falls
back to rule 3 too. A refused .epub or .pdf (DRM-protected or encrypted,
malformed, over the limits, no text, no text layer) is left out and named like
any other unreadable file.

Writes the transcripts table only. Book cards are a separate, paid step (they
need an LLM to distil each book) and are not generated here — the agent
searches full text alone when the cards table is absent.
"""
import argparse
import hashlib
import logging
import shlex
import sys
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

import lancedb

from ..bookkey import (MAX_TITLE_LINE, UNKNOWN_AUTHOR, author_of, book_key, chunk_id, slug,
                       split_title_author, title_of)
from .. import config
from ..config import DB_PATH, EMBED_BACKEND, confirm_db_path, refuse_index_in_work_tree
from ..dataflow import failure_text
from ..embeddings import get_embedder
from ..hints import command, script
from ..index_meta import (META_TABLE, check_index, forget_index_meta, read_index_meta,
                          refuse_version_mismatch, write_index_meta)
from ..sanitize import LINE_BREAK_RE, strip_control_chars
from .chapters import MergedHeading, split_book_sections
from .chunking import CHUNKER_VERSION, Chunk, embedding_text, pack_sentences, \
    parse_frontmatter, rows_for, split_sentences
from .doctor import check_ledger
from .epub import EpubRefused, read_epub
from .pdf import PdfRefused, read_pdf
from .fts import build_fts_index
from .ledger import (INDEXED, LEGACY_CHUNKER, REQUESTED, Ledger, backfill_from_index,
                     open_ledger)
from .backup import BackupError, backup, manifest_lines, read_manifest, restore
from ..home import shown_path, shown_quoted
from .lock import IngestBusy, ingest_lock
from .publish import NoRowsError, RecoveryError, add_ledger_columns, book_revisions, \
    rebuild_table, readable_table, recover_staging, replace_book_rows, revision_of, \
    rows_of_book, table_names

log = logging.getLogger(__name__)


def terminal_safe(text: str) -> str:
    """One line of this CLI, ready for a terminal: the control and invisible
    characters dropped, and every form of line break left as a plain LF — a
    bare CR in a heading would otherwise put the cursor back at the start of
    the line just written and let the rest overwrite it."""
    return LINE_BREAK_RE.sub("\n", strip_control_chars(text))


class _StripControlChars(logging.Filter):
    """Every warning this module writes names something from the indexed
    folder: a file name, a heading, a book key. The strip sits on the logger
    instead of on each call site, so a warning added later is safe by
    construction and cannot repaint the terminal it is read in."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(self._clean(a) for a in record.args)
        elif isinstance(record.args, Mapping):
            # log.warning("%(book)s ...", {"book": key}): logging keeps a lone
            # mapping argument as the args itself, so the tuple branch never
            # sees it and those names would reach the terminal unstripped.
            record.args = {key: self._clean(value) for key, value in record.args.items()}
        return True

    @staticmethod
    def _clean(value):
        # Names arrive as str or as Path (always formatted with %s here);
        # counts and exceptions are left alone so %d keeps working.
        if isinstance(value, (str, Path)):
            return terminal_safe(str(value))
        return value


log.addFilter(_StripControlChars())


def say(line: str, error: bool = False) -> None:
    """The CLI's own output, through the same strip as the warnings: book keys
    and section titles come from the files being indexed."""
    print(terminal_safe(line), file=sys.stderr if error else sys.stdout, flush=True)


class IngestError(Exception):
    """A problem the user can fix, reported as one line instead of a traceback."""


BOOK_SUFFIXES = (".txt", ".md", ".markdown", ".epub", ".pdf")
MARKDOWN_SUFFIXES = (".md", ".markdown")
EPUB_SUFFIX = ".epub"
PDF_SUFFIX = ".pdf"
# A directory named like a one-file book: reported once, and never descended into.
FILE_BOOK_SUFFIXES = (EPUB_SUFFIX, PDF_SUFFIX)


@dataclass
class Book:
    """One source file, resolved into what the index needs."""
    note: str                          # row key for idempotent re-adds
    book: str                          # "Title — Author", the agent's citation key
    source: str                        # provenance, file name only (no local paths)
    path: Path
    sections: list[tuple[str, str]]
    # sha256 of the book's TEXT — the body after the front matter and any title
    # line have been taken off it, which is exactly the part that gets chunked
    # and embedded. Deliberately not a digest of the file: correcting `author:`
    # in the front matter rewrites the file and changes nothing about the book,
    # and the ledger has to be able to see that.
    text_sha256: str = ""
    # contents lines merged into the section above them, reported by the CLI
    merged_headings: list[MergedHeading] = field(default_factory=list)


# --- book key ---------------------------------------------------------------
# `book_key`, `split_title_author` and `slug` live in `ask_your_library.bookkey`
# with the rest of book identity; what stays here is where a key is FOUND in a
# file — front matter, a first title line, the file name.


def key_from_frontmatter(meta: dict) -> str | None:
    title = (meta.get("title") or "").strip()
    if not title:
        return None
    return book_key(title, (meta.get("author") or "").strip())


def key_from_first_line(body: str) -> tuple[str, str] | None:
    """(key, body without the title line), or None.

    A first line counts as a title line only when it is short and structurally
    set apart — a Markdown heading, or followed by a blank line — so a book
    that opens straight into prose is never mined for a fake author."""
    stripped = body.lstrip("\n")
    first, newline, rest = stripped.partition("\n")
    line = first.strip()
    is_heading = line.startswith("#")
    if is_heading:
        line = line.lstrip("#").strip().rstrip("#").strip()
    if not line or len(line) > MAX_TITLE_LINE:
        return None
    if not newline or not rest.strip():
        return None                     # nothing follows: not a title line
    if not is_heading and not rest.startswith("\n"):
        return None                     # no blank line after it: ordinary prose
    parts = split_title_author(line)
    if not parts:
        return None
    return book_key(*parts), rest.lstrip("\n")


def key_from_filename(path: Path) -> str:
    parts = split_title_author(path.stem)
    if parts:
        return book_key(*parts)
    return book_key(path.stem, UNKNOWN_AUTHOR)


# --- reading a folder -------------------------------------------------------

def book_files(folder: Path) -> list[Path]:
    """Every .txt / .md / .epub / .pdf file under the folder, recursively.

    Skipped, and reported: hidden files and hidden directories; symlinks, in or
    out of the folder; anything that resolves outside the folder (a symlinked
    parent directory). `is_file()` follows symlinks, so without this a
    `books/notes.md -> ~/.ssh/id_rsa` would be read and its text handed to the
    embedding backend. Copy the file in if you want it indexed.

    Hidden paths are reported as one line, not one per file: a single hidden
    directory can hold hundreds of them, and a warning per file would bury the
    per-file warnings that need reading."""
    root = folder.resolve()
    found = []
    hidden = []
    for path in folder.rglob("*"):
        relative = path.relative_to(folder)
        if any(part.lower().endswith(FILE_BOOK_SUFFIXES) for part in relative.parts[:-1]):
            # Inside an unpacked EPUB folder (or a folder named like a PDF),
            # which is reported once, below, as the folder it is: the files in
            # it are parts of that book, and a notes.txt among them is not a
            # book of its own.
            continue
        if path.suffix.lower() not in BOOK_SUFFIXES:
            continue
        if any(part.startswith(".") for part in relative.parts):
            # Checked after the suffix, so the count names the files that would
            # otherwise have been indexed, not everything under a .git.
            hidden.append(relative)
            continue
        if path.is_symlink():
            log.warning("%s: symlink, skipped (copy the file in to index it)", relative)
            continue
        if path.is_dir() and path.suffix.lower() == EPUB_SUFFIX:
            # Apple Books keeps a book as a folder named like the file. Named,
            # not passed over: every file this run leaves out is reported.
            log.warning("%s: an unpacked EPUB folder, skipped (zip it, or export it as "
                        "a file)", relative)
            continue
        if path.is_dir() and path.suffix.lower() == PDF_SUFFIX:
            # A PDF is always one file; a folder with the name is not one, and
            # nothing inside it is read as a book either.
            log.warning("%s: a folder named like a PDF, skipped (a PDF is a single file)",
                        relative)
            continue
        if not path.is_file():
            continue
        try:
            resolved = path.resolve()
        except OSError as error:                    # broken link, permissions
            log.warning("%s: cannot be resolved (%s), skipped", relative, error)
            continue
        if not resolved.is_relative_to(root):
            log.warning("%s: resolves outside %s, skipped", relative, folder)
            continue
        found.append(path)
    if hidden:
        hidden.sort()                               # same report for the same folder
        names = ", ".join(str(h) for h in hidden[:3])
        more = f", and {len(hidden) - 3} more" if len(hidden) > 3 else ""
        log.warning("%d hidden file%s skipped (hidden, or under a hidden directory): %s%s "
                    "(rename or move them out to index them)",
                    len(hidden), "" if len(hidden) == 1 else "s", names, more)
    return sorted(found)


def read_book(path: Path, folder: Path) -> Book | None:
    """One file -> a Book, or None when the file cannot be indexed.

    An EPUB or PDF that cannot be read, and a .txt/.md that is not UTF-8 text,
    is warned about and skipped: a folder of a few hundred books should not be
    blocked by one stray PDF that happens to be named .txt, and the run reports
    every file it left out. A .txt/.md that cannot be opened at all (no
    permission, or gone since the folder was listed) is not caught here: the
    OSError ends the run before anything is written."""
    if path.suffix.lower() == EPUB_SUFFIX:
        return read_epub_book(path, folder)
    if path.suffix.lower() == PDF_SUFFIX:
        return read_pdf_book(path, folder)
    try:
        raw = path.read_text(encoding="utf-8")
    except UnicodeDecodeError as error:
        log.warning("%s: not UTF-8 text (%s), skipped — convert it or move it out of "
                    "the folder", path.relative_to(folder), error)
        return None
    meta, body = parse_frontmatter(raw)
    key = key_from_frontmatter(meta)
    if not key:
        from_line = key_from_first_line(body)
        if from_line:
            key, body = from_line
        else:
            key = key_from_filename(path)
    if not body.strip():
        log.warning("%s: no text after the title/front matter, skipped",
                    path.relative_to(folder))
        return None
    sections, merged = split_book_sections(
        body, markdown=path.suffix.lower() in MARKDOWN_SUFFIXES)
    for heading in merged:
        # Not silent: the user asked for this file to be indexed, and part of it
        # is now searchable under a section name other than its own heading.
        log.warning("%s: %r looks like a table-of-contents line (%d characters of text, "
                    "and the same heading appears later in the file) — its text was merged "
                    "into %r instead of opening a section",
                    path.relative_to(folder), heading.title, heading.body_chars,
                    heading.target)
    return Book(note=slug(key), book=key, source=f"local:{path.name}", path=path,
                sections=sections, text_sha256=text_digest(body), merged_headings=merged)


def read_epub_book(path: Path, folder: Path) -> Book | None:
    """One .epub -> a Book, or None when it is refused.

    The refusal is one warning naming the file by its path inside the folder and
    giving the reason `epub` wrote — never an exception's text and never a line
    of the book. The key comes from the package metadata, and from the file
    name when the package has no title, which is the text path's last rule."""
    try:
        epub = read_epub(path)
    except EpubRefused as reason:
        log.warning("%s: %s, skipped", path.relative_to(folder), reason)
        return None
    except Exception as error:
        # The last resort, and deliberately broad: an EPUB is untrusted input,
        # and an input `epub` did not foresee must cost this one file, not the
        # folder. Only the exception's class is named — its text could quote
        # the book (a decoder names the bytes it choked on).
        log.warning("%s: could not be read (%s), skipped", path.relative_to(folder),
                    type(error).__name__)
        return None
    key = book_key(epub.title, epub.author) if epub.title else key_from_filename(path)
    text = "\n\n".join(body for _, body in epub.sections)
    return Book(note=slug(key), book=key, source=f"local:{path.name}", path=path,
                sections=epub.sections, text_sha256=text_digest(text))


def read_pdf_book(path: Path, folder: Path) -> Book | None:
    """One .pdf -> a Book, or None when it is refused: the EPUB path's rules
    (`read_epub_book`), with `pdf` writing the reasons. What `pdf` notes about
    a book it reads anyway (an outline it could not use, so the sections are
    pages; most pages without text) is one more warning each."""
    try:
        pdf = read_pdf(path)
    except PdfRefused as reason:
        log.warning("%s: %s, skipped", path.relative_to(folder), reason)
        return None
    except Exception as error:
        # The same last resort as an EPUB's, for the same reason: one bad file
        # costs that file, and only the exception's class is named.
        log.warning("%s: could not be read (%s), skipped", path.relative_to(folder),
                    type(error).__name__)
        return None
    for note in pdf.notes:
        log.warning("%s: %s", path.relative_to(folder), note)
    key = book_key(pdf.title, pdf.author) if pdf.title else key_from_filename(path)
    text = "\n\n".join(body for _, body in pdf.sections)
    return Book(note=slug(key), book=key, source=f"local:{path.name}", path=path,
                sections=pdf.sections, text_sha256=text_digest(text))


def read_folder(folder: Path) -> list[Book]:
    files = book_files(folder)
    if not files:
        raise IngestError(f"no .txt, .md, .epub or .pdf files in {folder}")
    books: list[Book] = []
    by_note: dict[str, Book] = {}
    for path in files:
        book = read_book(path, folder)
        if book is None:
            continue
        clash = by_note.get(book.note)
        if clash:
            raise IngestError(
                f"two files resolve to the same book {book.book!r}: "
                f"{clash.path.name} and {path.name} — give them distinct titles "
                f"(front matter `title:`/`author:`) or remove one")
        by_note[book.note] = book
        books.append(book)
    if not books:
        raise IngestError(f"no readable text in {folder}")
    return books


def chunks_for(book: Book) -> list[Chunk]:
    """Chunks for one book, with the demo pipeline's chunker and a chunk_id of
    the shape `note#index.section/n`: the id is the retrieval dedupe key and the
    ordering key inside a chapter, so it must stay unique and parseable
    (`rsplit("/", 1)` gives the position within the section).

    The section's ordinal is part of the id because the section TITLE alone is
    not a unique name: an untitled preamble is written as "full", and a book may
    well contain a section actually titled "full" — the two would then share
    every chunk id, and each would drop the other's chunks out of the retrieval
    results. No sentinel string fixes that, since any sentinel could itself be a
    heading; the ordinal cannot repeat."""
    chunks: list[Chunk] = []
    for section, (title, text) in enumerate(book.sections, 1):
        for i, packed in enumerate(pack_sentences(split_sentences(text)), 1):
            chunks.append(Chunk(
                chunk_id=chunk_id(book.note, title, i, ordinal=section),
                note=book.note,
                book=book.book,
                source=book.source,
                section=title,
                text=packed,
            ))
    ids = [c.chunk_id for c in chunks]
    if len(set(ids)) != len(ids):      # invariant guard: the ordinal makes this unreachable
        duplicates = sorted({i for i in ids if ids.count(i) > 1})[:3]
        raise IngestError(f"{book.path.name}: duplicate chunk ids, e.g. {duplicates}")
    return chunks


# --- writing the index ------------------------------------------------------

def refuse_model_mismatch(db, table: str, embedder) -> None:
    """One table, one embedding model. Adding bge-m3 rows to a table built by
    another model degrades retrieval silently whenever the dims happen to
    match, so the mismatch is fatal here, before anything is written.

    Unlike the readers (`library`, `preflight`), which tolerate a table built
    before fingerprints existed, `ayl-add` requires a full fingerprint match:
    an unstamped table would let a partial write mix two embedding models and
    then stamp the whole table with the model that wrote only some of it.

    Judged on the table the write will land in: the staging copy when an
    interrupted publish left the live name gone or unreadable, since recovery
    promotes it before the write and nothing checks again after that."""
    source = readable_table(db, table)
    if source is None:
        return
    problem = check_index(db, table, embedder.model, embedder.dims, source=source)
    if problem:
        raise IngestError(
            f"refusing to write {table}: {problem}\n"
            f"Point LIBRARY_DB_PATH at a different database, or rebuild this one "
            f"with the matching model.")
    meta = read_index_meta(db, table)
    if meta is None:
        raise IngestError(
            f"refusing to write {table}: it has no embedding fingerprint, so the model "
            f"that built it is unknown — the dims match {embedder.model!r}, but so would "
            f"another model of the same size, and mixing two models in one table degrades "
            f"retrieval silently.\n"
            f"Stamp the existing table if you know it was built with {embedder.model!r} "
            f"({script('scripts/ingest_demo_corpus.py --stage stamp-meta')}), or rebuild it "
            f"(`{command('ayl add <folder> --rebuild --backup <dir>')}`, also the way out when "
            f"a first build or a rebuild was interrupted), or point LIBRARY_DB_PATH at a "
            f"different database.")
    if int(meta["dims"]) != int(embedder.dims):
        raise IngestError(
            f"refusing to write {table}: it is stamped {meta['dims']} dims, configured "
            f"embedder {embedder.model!r} produces {embedder.dims} — rebuild the index.")


def refuse_chunker_mismatch(db, table: str) -> None:
    """One table, one chunker (#27, ADR-020's policy implemented).

    The embedder above is fatal on READ as well; this is not, and the asymmetry
    is the whole decision. A table built by another chunker still answers — the
    same text, cut differently — so a reader warns and goes on rather than
    invalidating an index that took about half an hour to build. Appending to
    it is the case that cannot be taken back: after one `ayl-add` the table
    holds two chunkers' rows and nothing records which is which, so the only
    repair left is rebuilding all of it.

    A table that is not there yet, and one whose stamp says nothing about a
    chunker, are both written to without a word: see `index_meta.version_mismatch`.
    A table mid-swap (only its staging copy readable) is there: recovery
    publishes it before the write."""
    if readable_table(db, table) is None:
        return
    refusal = refuse_version_mismatch(db, table)
    if refusal:
        raise IngestError(refusal)


def text_digest(body: str) -> str:
    """sha256 of a book's text.

    Of the TEXT, not of the file: the ledger uses this to recognise a book
    whose metadata changed, and the metadata lives in the same file. Correct
    `author:` in the front matter, or fix the author on the title line, and the
    file's bytes change while the book does not — so a file digest would call
    the corrected book a different book, which is the defect this whole issue
    is about. The body handed here is the one that gets chunked and embedded,
    after `parse_frontmatter` and after a title line has been lifted off it."""
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def folder_digest(folder: Path | None) -> str:
    """A short, stable tag for the folder a book was indexed from.

    One index can be fed from several folders (`LIBRARY_DB_PATH` is one
    database, `ayl-add <folder>` names one folder per run), and two libraries
    may well both hold `notes.md`. Without the folder in the reference, a file
    at the same relative path in a second folder would look like the FIRST
    folder's book — and adopt its id, and replace its rows. A digest rather
    than the path itself: the ledger is read out loud in `--doctor` output and
    in the run summary, and nothing there should name a directory on this
    machine."""
    if folder is None:
        return "nofolder"
    try:
        resolved = str(Path(folder).resolve())
    except OSError:
        resolved = str(folder)
    return hashlib.sha256(resolved.encode("utf-8")).hexdigest()[:8]


def source_ref_for(book: "Book", folder: Path | None) -> str:
    """`local:<folder digest>:<path inside the folder>` — what the ledger
    records as a book's source, and what `resolve` matches a corrected book on."""
    return f"local:{folder_digest(folder)}:{relative_name(book, folder)}"


def parse_source_ref(ref: str) -> tuple[str, str] | None:
    """(folder digest, relative path) of a `local:` reference, or None for a
    reference written by another ingest path (`manifest:`, `note:`)."""
    if not ref.startswith("local:"):
        return None
    parts = ref.split(":", 2)
    if len(parts) != 3:
        return None
    return parts[1], parts[2]


def display_source(ref: str) -> str:
    """A source reference as a person should read it: the file, and the folder
    named by its tag rather than by its path."""
    parsed = parse_source_ref(ref)
    if not parsed:
        return ref
    digest, relative = parsed
    return f"{relative} (folder {digest})"


def open_book_ledger(db, backend: str, embedder) -> Ledger:
    """The ledger of this index, backfilled on first sight of an older one.

    An index built before the ledger existed knows its books only as rows, and
    a per-book update keyed by a minted id cannot touch rows that have no id.
    So the first run over such an index mints one per distinct book key and
    records it as `indexed` with `chunker=legacy` — what is true of it, and no
    more."""
    ledger = open_ledger(db)
    if ledger.exists():
        return ledger
    names = table_names(db)
    present = [name for name in (f"transcripts_{backend}", f"cards_{backend}") if name in names]
    if present:
        backfill_from_index(db, present, embedding_model=embedder.model)
    return ledger


def recover_interrupted(db, table_name: str, ledger: Ledger, about_to_write: set[str]) -> list[str]:
    """The recovery pass at the start of a run: every ledger row that says a
    book was requested and never confirmed indexed.

    What decides the outcome is the REVISION the rows carry, never the fact that
    rows exist. `begin` marks a book `requested` before its text is embedded, so
    at that moment the index still holds the PREVIOUS version of it — and a
    crash there (a power cut, not an exception, which is recorded as `failed`)
    leaves `requested` with a full set of perfectly good, perfectly stale rows.
    Reading presence alone, this pass used to call that a completed append and
    mark the old text current. Nothing else in the system could then tell.

    So each book's rows are asked which version of it they are (`book_rev`, a
    short prefix of the digest the ledger recorded when the write began) and
    compared with what the ledger expected:

    *The revision matches* — the append landed and only the ledger's second
    write was lost. One book is one `table.add()`, which LanceDB commits as a
    unit, so those rows are the whole book at that revision; the ledger is
    corrected to say so.

    *The revision does not match, or the rows cannot say* (empty, mixed, or
    written before the column existed) — the index holds something other than
    what was asked for. Re-indexed when this run covers the book, reported as
    stale when it does not. Never committed: calling an older text current is
    the one thing a ledger must not do.

    *No rows at all* — the crash fell between the delete and the append. Same
    two outcomes, and the report says which case it was.

    Returns the lines to report."""
    report: list[str] = []
    if table_name not in table_names(db):
        return report
    table = db.open_table(table_name)
    for row in ledger.missing():
        key, book_id = row.get("key") or "(no key)", row["book_id"]
        present = rows_of_book(table, book_id)
        expected = revision_of(row.get("sha256") or "")
        revisions = book_revisions(table, book_id) if present else set()
        current = bool(expected) and revisions == {expected}

        if present and current and row.get("status") == REQUESTED:
            ledger.commit(book_id, rows=present)
            report.append(f"recovered {key}: its {present} rows are the text that was "
                          f"requested, and the ledger now says so")
        elif present and row.get("status") != REQUESTED:
            # `failed`, with rows: the index holds an EARLIER version of this
            # book. Never silently promoted to `indexed`.
            report.append(f"failed {key}: {row.get('error') or 'no reason recorded'} — the "
                          f"rows in the index are from an earlier run")
        elif present and key in about_to_write:
            report.append(f"re-indexing {key}: an earlier run left the index holding an "
                          f"older version of it")
        elif present:
            report.append(f"STALE {key}: requested, but the {present} rows in the index are "
                          f"an older version of it — run `ayl add` over its folder again "
                          f"(the index is still answering from the older text)")
        elif key in about_to_write:
            report.append(f"re-indexing {key}: an earlier run did not finish it")
        else:
            source = display_source(row.get("source_ref") or "") or "an unrecorded source"
            report.append(f"MISSING {key}: requested from {source}, never indexed — "
                          f"run `ayl add` over that folder again to finish it")
    return report


def folder_diff(db_path: Path, backend: str, books: list[Book], folder: Path):
    """The ledger's view of this folder: which books are new, which it already
    has, and which of its rows name a file that is no longer there.

    Returns None when there is no index yet — `lancedb.connect` CREATES the
    directory it is given, and `--dry-run` must not leave one behind."""
    if not Path(db_path).exists():
        return None
    db = lancedb.connect(db_path)
    ledger = open_ledger(db)
    if not ledger.exists():
        return None
    return folder_ledger_diff(ledger, folder, books)


def folder_ledger_diff(ledger: Ledger, folder: Path, books: list[Book]):
    """The ledger's diff for these books, scoped to this folder — the one place
    the injected rules are assembled, so the dry run, the run summary and
    `--prune` cannot answer differently."""
    by_path = {book.path: book.book for book in books}
    refs = {book.path: source_ref_for(book, folder) for book in books}
    return ledger.diff(folder, files=list(by_path), key_of=by_path.get,
                       scope=folder_digest(folder), path_of=refs.get)


def books_from_elsewhere(ledger: Ledger, folder: Path | None, keeping: set[str]) -> list[str]:
    """Books the ledger calls indexed that this run cannot re-index, because
    they came from somewhere else: another folder, or the demo corpus.

    "Somewhere else" is decided by the source reference and not by the key: a
    book of THIS folder that the folder no longer holds is a different fact —
    a deleted file — and the rebuild reports it as vanished rather than
    refusing over it. A row whose source was written by another ingest path
    (`manifest:`) has no folder digest to compare and is counted as elsewhere,
    which it is."""
    # `folder_digest(None)` is "nofolder", the same tag `source_ref_for`
    # writes for a run without one, so the two sides are compared the same
    # way whether or not this run names a folder.
    here = folder_digest(folder)
    elsewhere = []
    for row in ledger.all_rows():
        if row.get("status") != INDEXED or (row.get("key") or "") in keeping:
            continue
        parsed = parse_source_ref(row.get("source_ref") or "")
        if parsed is None or parsed[0] != here:
            elsewhere.append(row.get("key") or row["book_id"])
    return sorted(elsewhere)


def refuse_rebuild_over_other_folders(ledger: Ledger, folder: Path | None, keeping: set[str],
                                      table_name: str) -> None:
    """A rebuild drops the WHOLE table, so it is a rebuild of the index and not
    of a folder — and an index is usually fed from more than one.

    Running it once per folder, which is the obvious reading of "rebuild your
    library", leaves only the folder that ran last: each run drops what the one
    before it wrote. The books are not lost (the ledger keeps their ids and
    puts them back to `requested`), but the index is, and the loss is silent
    until somebody asks a question about a book that is no longer there. So the
    run stops before the drop and says what to do instead; `--force` is for the
    case where losing the others is the intention."""
    elsewhere = books_from_elsewhere(ledger, folder, keeping)
    if not elsewhere:
        return
    shown = ", ".join(f"{key!r}" for key in elsewhere[:3])
    more = f" and {len(elsewhere) - 3} more" if len(elsewhere) > 3 else ""
    raise IngestError(
        f"refusing to rebuild {table_name}: the books ledger holds {len(elsewhere)} indexed "
        f"book(s) this run does not cover ({shown}{more}) — a rebuild drops the whole table, so "
        f"their rows would go with it and only {folder or 'this run'}'s books would be left in "
        f"the index. Rebuild ONCE, with any one of the folders, and add the rest with a plain "
        f"`{command('ayl add <folder>')}`: an ordinary run appends, and after the rebuild there is no "
        f"mismatch left for it to refuse. `--rebuild --force` goes ahead anyway and names every "
        f"book it orphans.")


def drop_for_rebuild(db, table_name: str, ledger: Ledger, keeping: set[str]) -> list[str]:
    """`--rebuild`: the table goes, the ledger stays.

    A chunker mismatch has exactly one remedy — replace every row — and until
    this existed the only way to get there was deleting the index directory by
    hand, which no message mentioned. Dropping the table is the whole of it:
    LanceDB drops the BM25 index with it, `ayl-add` then takes its
    no-table-yet path (one staged publish for the whole folder), and a run that
    replaces everything is not a mixed write, so no refusal applies to it.

    The LEDGER is deliberately kept. It holds the minted ids, and re-minting
    them would turn every book in the library into a new book — which is the
    defect the ledger exists to prevent, arriving by the back door. Each book
    this run covers is re-`begin`/`commit`ted by the ordinary path.

    What is left is books the ledger calls indexed that this folder does not
    hold — another folder's, or the demo corpus's. Their rows went with the
    table, so the ledger's `indexed` is no longer true of them; they are put
    back to `requested`, which is what they are, and returned so the run can
    name them. Silently leaving them `indexed` would make `--doctor` the only
    place the loss ever surfaced.

    The table's fingerprint row goes with it, here and not at the end of the
    run (#147): the staged publish that follows is the step an interruption
    leaves half done, and the guards of the next run judge its staging copy by
    this row. Left in place, it named the model that built the DROPPED rows."""
    present = table_name in table_names(db)
    if present:
        db.drop_table(table_name)
    # After the drop, and whether or not there was a table: a stamp with no
    # table under it (a run stopped between these two lines, or an older
    # release's rebuild that stopped before its publish) would describe the
    # rows this run is about to write. Before the drop, a stop between the two
    # would leave the old rows unstamped, which a reader checks on dims alone.
    forget_index_meta(db, table_name)
    if not present:
        return []
    orphaned = []
    for row in sorted(ledger.all_rows(), key=lambda r: r.get("key") or ""):
        key = row.get("key") or ""
        if key in keeping:
            continue
        ledger.begin(row["book_id"], key=key, source_ref=row.get("source_ref") or "",
                     sha256=row.get("sha256") or "",
                     # the chunker that BUILT it, not this code's: nothing was
                     # re-chunked here, and the row is a record of what was.
                     # A row that records none is `legacy` — the name the ledger
                     # gives an absence everywhere else — because claiming this
                     # code's chunker for rows nobody can vouch for is how an
                     # index stops being able to say it is mixed (#27, #28).
                     chunker=row.get("chunker") or LEGACY_CHUNKER,
                     embedding_model=row.get("embedding_model") or "")
        orphaned.append(f"{key or row['book_id']}: its rows were in {table_name} and this "
                        f"rebuild does not cover it — run `ayl add` over its folder "
                        f"({display_source(row.get('source_ref') or '') or 'source unrecorded'}) "
                        f"to put it back")
    return orphaned


def add_books(books: list[Book], backend: str, db_path: Path, folder: Path | None = None,
              prune: bool = False, rebuild: bool = False, force: bool = False) -> dict:
    """Index these books, holding the index's ingest lock for the whole run.

    The lock is what makes `--backup` mean anything (#27): a LanceDB index is a
    directory, a backup of it is a file copy, and a copy taken mid-run is a copy
    of a half-written index — the delete and the append are two operations, a
    staged rebuild has a window with no live table at all, and the FTS index is
    rebuilt whole at the end. None of that is visible from outside the process
    doing it, so the process doing it says so. The same lock refuses a second
    `ayl-add` in another terminal, which is the older half of the same problem.

    Everything else is `_write_books`, unchanged and unindented, so that the
    lock is one line and not a re-reading of the whole ingest."""
    with ingest_lock(db_path, command=f"ayl add {folder}" if folder else "ayl add"):
        return _write_books(books, backend, db_path, folder, prune, rebuild, force)


def _write_books(books: list[Book], backend: str, db_path: Path, folder: Path | None = None,
                 prune: bool = False, rebuild: bool = False, force: bool = False) -> dict:
    """Index these books, one book at a time, keyed by the ledger's `book_id`.

    Not a whole-table rebuild any more (ADR-015's "an update is a staged
    rebuild with a single publish" is partly superseded by ADR-024). A run that
    adds one book to a library of three hundred now deletes and appends that
    book's rows, instead of copying every row of the index through a staging
    table twice. What is still whole is the BM25 index, which LanceDB drops with
    the table it belongs to and which has no incremental merge here: its
    seconds are measured and written into the ledger rows of the run, because
    the backlog asked for a measurement before anyone makes it incremental
    (#33).

    The crash window moved rather than closed: between the delete and the
    append one book is absent from the index, with a ledger row that says
    `requested`. That is what `recover_interrupted` looks for on the next run —
    and it is why the ledger comes before incrementality, not after it."""
    embedder = get_embedder(backend)
    db = lancedb.connect(db_path)
    table_name = f"transcripts_{backend}"
    counts = {"books": 0, "sections": 0, "chunks": 0, "merged_headings": 0,
              "recovered": [], "vanished": [], "pruned": 0, "orphaned_by_rebuild": [],
              # the first run into this index: where the no-cards line is said, once
              "new_table": table_name not in table_names(db)}

    if not rebuild:
        # BEFORE any recovery, and that ordering is the whole of it. Both
        # checks are reads — `read_index_meta` never recovers, and takes the
        # staged copy read-only when the live fingerprint table is mid-swap —
        # so a refused run touches nothing at all. Recovering first meant a run
        # that was about to be refused could still promote or drop a staging
        # table on its way to saying no, which is a write nobody asked for and
        # the one thing a refusal is supposed to guarantee it did not do.
        refuse_model_mismatch(db, table_name, embedder)
        refuse_chunker_mismatch(db, table_name)

    recover_staging(db, table_name)
    # The fingerprint table has its own staged rebuild (a widening), and
    # recovering it is a write — so it happens here, on the write path, and
    # never in the readers that check a stamp before every search.
    recover_staging(db, META_TABLE)

    if rebuild:
        # No refusal above: a rebuild is the remedy they name. Once the table is
        # gone there is nothing to mismatch, nothing to mix, and the run takes
        # the staged-publish path.
        ledger = open_book_ledger(db, backend, embedder)
        keeping = {book.book for book in books}
        if not force and table_name in table_names(db):
            # Before the drop, like every other refusal on this path: a run that
            # says no must not have written anything on its way there.
            refuse_rebuild_over_other_folders(ledger, folder, keeping, table_name)
        counts["orphaned_by_rebuild"] = drop_for_rebuild(db, table_name, ledger, keeping)
        say(f"  --rebuild: dropped {table_name}; every book in {folder or 'this run'} is "
            f"re-indexed from scratch, and the books ledger keeps its ids")
    else:
        ledger = open_book_ledger(db, backend, embedder)

    counts["recovered"] = recover_interrupted(db, table_name, ledger,
                                              {book.book for book in books})
    for line in counts["recovered"]:
        say(f"  {line}")
    for line in counts["orphaned_by_rebuild"]:
        say(f"  {line}")

    existing = table_name in table_names(db)
    # Resolved for the whole run before anything is written, and each id is
    # taken out of circulation as it is handed out: two files with identical
    # bytes are two books, not one of them renamed.
    ids: dict[str, str] = {}
    for book in books:
        # title and author SEPARATELY: `book_key` is what `resolve` compares on,
        # and handing it the composite key as a title produced
        # "Title — Author — Unknown", which matches no row ever written. Every
        # re-ingest of an edited book then minted a fresh id.
        ids[book.note] = ledger.resolve(
            title_of(book.book), author_of(book.book), sha256=book.text_sha256,
            source_ref=source_ref_for(book, folder), claimed=set(ids.values()))

    def prepare(book: Book) -> tuple[str, list[dict]] | None:
        """One book, embedded, as rows ready to write. None when it chunked to
        nothing — never an empty batch, never a blanked book."""
        book_id = ids[book.note]
        chunks = chunks_for(book)
        if not chunks:
            # Defensive: split_book_sections currently guarantees at least one
            # non-empty section, so a book always chunks to something. If a
            # future chunker stops guaranteeing it, skip the book.
            log.warning("%s: produced no text chunks, skipped", book.path.name)
            ledger.fail(book_id, "produced no text chunks")
            return None
        ledger.begin(book_id, key=book.book, source_ref=source_ref_for(book, folder),
                     sha256=book.text_sha256, embedding_model=embedder.model)
        try:
            vectors = embedder.embed_docs([embedding_text(c) for c in chunks])
        except Exception as error:
            # The ledger says `failed`, with the reason, and the book keeps
            # whatever rows it already had: the next run reports the pair
            # instead of promoting stale rows to current.
            ledger.fail(book_id, f"{type(error).__name__}: {failure_text(error)}")
            raise
        counts["books"] += 1
        counts["sections"] += len(book.sections)
        counts["chunks"] += len(chunks)
        counts["merged_headings"] += len(book.merged_headings)
        return book_id, rows_for(chunks, vectors, book_id, revision_of(book.text_sha256))

    written: list[tuple[str, int]] = []
    if existing:
        # The per-book path. The column has to be there before a delete can be
        # keyed on it; filling it is a staged rebuild that re-embeds nothing.
        add_ledger_columns(db, table_name, _book_id_by_note(ledger))
        table = db.open_table(table_name)
        for i, book in enumerate(books, 1):
            prepared = prepare(book)
            if prepared is None:
                continue
            book_id, rows = prepared
            say(f"  [{i}/{len(books)}] {book.book}: {len(book.sections)} sections, "
                f"{len(rows)} chunks")
            replace_book_rows(table, book_id, book.note, rows)
            written.append((book_id, len(rows)))
    else:
        # No table yet: one staged publish for the whole folder is both cheaper
        # and safer than creating a table and appending to it book by book.
        def batches():
            for i, book in enumerate(books, 1):
                prepared = prepare(book)
                if prepared is None:
                    continue
                book_id, rows = prepared
                say(f"  [{i}/{len(books)}] {book.book}: {len(book.sections)} sections, "
                    f"{len(rows)} chunks")
                written.append((book_id, len(rows)))
                yield rows

        # No live table after recovery, so any stamp for it is stale: left by a
        # stop between the drop and the forget of a `--rebuild`, or by a rebuild
        # an older release stopped before its publish with no staging left (one
        # that left staging is promoted above, under the old stamp). Kept, it would name
        # another model over the staging copy this publish leaves if it is
        # interrupted, and the next run's guards judge that copy by it (#147).
        forget_index_meta(db, table_name)
        try:
            rebuild_table(db, table_name, batches())
        except NoRowsError as error:
            raise IngestError(
                f"nothing to index: none of the {len(books)} files produced any text chunks "
                f"— the index was left unchanged") from error

    fts_seconds = build_fts_index(db, table_name)
    write_index_meta(db, table_name, backend, embedder.model, embedder.dims,
                     chunker=CHUNKER_VERSION)
    # After the FTS rebuild, so a crash during it leaves the books `requested`
    # and the next run's recovery pass sees rows and confirms them.
    for book_id, rows in written:
        ledger.commit(book_id, rows=rows, fts_seconds=fts_seconds)

    if folder is not None:
        counts["vanished"] = [row for row in folder_vanished(ledger, folder, books)]
        if prune and counts["vanished"]:
            counts["pruned"] = prune_books(db, table_name, ledger, counts["vanished"],
                                           cards_table=f"cards_{backend}")
            fts_seconds = build_fts_index(db, table_name)

    counts["table"] = table_name
    counts["model"] = embedder.model
    counts["dims"] = embedder.dims
    counts["fts_seconds"] = fts_seconds
    counts["cards_table"] = f"cards_{backend}" in table_names(db)
    return counts


def relative_name(book: Book, folder: Path | None) -> str:
    """What the ledger records as the book's file: the path inside the folder,
    never an absolute one — the same rule the `source` column already follows,
    so a ledger read out loud names nothing about this machine."""
    if folder is None:
        return book.path.name
    try:
        return str(book.path.relative_to(folder))
    except ValueError:
        return book.path.name


def _book_id_by_note(ledger: Ledger):
    """`note` -> `book_id` for the column migration. A backfilled row carries
    the row key its chunks were written under (`note:<slug>`); a row written by
    a later run carries its file instead, and is found by re-deriving the slug
    from its key."""
    by_note: dict[str, str] = {}
    for row in ledger.all_rows():
        ref = row.get("source_ref") or ""
        if ref.startswith("note:"):
            by_note.setdefault(ref[len("note:"):], row["book_id"])
        key = row.get("key")
        if key:
            by_note.setdefault(slug(key), row["book_id"])
    return by_note.get


def folder_vanished(ledger: Ledger, folder: Path, books: list[Book]) -> list[dict]:
    return folder_ledger_diff(ledger, folder, books).vanished


def prune_books(db, table_name: str, ledger: Ledger, rows: list[dict],
                cards_table: str = "") -> int:
    """Delete the rows of books whose file is gone, and their ledger rows.

    Only ever under `--prune`. A folder that failed to mount, a file being
    edited in place, a partial sync — all of them look exactly like a deletion,
    and the difference between reporting and deleting is the difference between
    a warning and a lost book.

    The full-text rows go; a book CARD of the same key stays, and the line says
    so. `ayl-add` does not write the cards table — a card is an LLM-distilled
    summary that costs a model call per book and usually came from the demo
    corpus, so deleting one because a text file vanished from a folder would
    reach well past what this flag promises. What it costs is stated instead:
    the catalogue goes on listing that key as a book with no text, and
    `--doctor` names it as a card without a book."""
    table = db.open_table(table_name)
    cards = db.open_table(cards_table) if cards_table in table_names(db) else None
    for row in rows:
        key = row.get("key") or ""
        replace_book_rows(table, row["book_id"], slug(key), [])
        ledger.delete(row["book_id"])
        say(f"  pruned {key}: its file is no longer in the folder")
        if cards is not None and cards.count_rows(f"book = '{key.replace(chr(39), chr(39) * 2)}'"):
            say(f"      its book card in {cards_table} is kept (`ayl add` does not write that "
                f"table): the catalogue still lists {key} as a book with no text")
    return len(rows)


def merged_headings_line(count: int) -> str:
    """The one-line report of the contents lines that did not open a section.
    Nothing was lost — their text is in the section above them — but the section
    list does not show them, so the count says so explicitly."""
    return (f"{count} short heading{'' if count == 1 else 's'} merged into their "
            f"preceding section (table-of-contents lines: the same heading appears "
            f"later in the file)")


def dry_run(books: list[Book], backend: str, db_path: Path, folder: Path | None = None) -> int:
    sections = chunks = merged = 0
    for book in books:
        book_chunks = chunks_for(book)
        sections += len(book.sections)
        chunks += len(book_chunks)
        merged += len(book.merged_headings)
        say(f"  {book.book}  ({book.path.name})")
        for title, _ in book.sections:
            say(f"      - {title or '(untitled)'}")
        say(f"      {len(book_chunks)} chunks")
    say(f"\nwould index {len(books)} books, {sections} sections, {chunks} chunks "
        f"into transcripts_{backend} at {shown_path(db_path)} (nothing written, nothing "
        f"embedded)")
    if merged:
        say(merged_headings_line(merged))
    if folder is not None:
        print_diff(folder_diff(db_path, backend, books, folder), db_path)
    return 0


def print_diff(diff, db_path: Path) -> None:
    """What the run would change, against the ledger: the half of `--dry-run`
    that needs an index to answer. Without one every book is new, and saying so
    is more use than printing three empty lists."""
    if diff is None:
        say(f"\nno book ledger at {shown_path(db_path)} yet — every book above is new")
        return
    say(f"\nagainst the ledger at {shown_path(db_path)}:")
    say(f"  {len(diff.new)} new, {len(diff.known)} already indexed "
        f"(their rows would be replaced)")
    for path in diff.new:
        say(f"      new       {path.name}")
    for path, _ in diff.known:
        say(f"      replaces  {path.name}")
    for row in diff.vanished:
        say(f"      VANISHED  {row.get('key')} ({display_source(row.get('source_ref') or '')}) "
            f"— still in the index; --prune removes it")


def run_doctor(backend: str, db_path: Path) -> int:
    """`ayl-add <anything> --doctor`: what the ledger and the index disagree
    about. Exit 0 when they agree, 1 when they do not — so it can gate a
    script, and so "no drift" is a statement and not the absence of output."""
    if not Path(db_path).exists():
        say(f"no index at {shown_path(db_path)}", error=True)
        return 1
    db = lancedb.connect(db_path)
    report = check_ledger(db, [f"transcripts_{backend}", f"cards_{backend}"])
    say(f"index {shown_path(db_path)}")
    for line in report.lines():
        say(line)
    return 0 if report.ok else 1


def run_backup(db_path: Path, dest: Path, chat_db: Path | None) -> int:
    """`ayl-add --backup <dir>`: a verified copy of the index and the chat
    database, into a timestamped directory under `<dir>`.

    No folder is read and nothing is embedded. The one thing it writes to the
    index is `recover_staging`, which is what makes the copy a copy of a whole
    index rather than of one caught mid-rebuild. When that recovery cannot
    finish (`RecoveryError`: neither copy of a table opens), nothing is copied
    and the run stops on the recovery's own line, as `ayl add` does."""
    try:
        target = backup(db_path, dest, chat_db=chat_db)
    except (BackupError, IngestBusy, RecoveryError) as error:  # one line, not a traceback
        say(str(error), error=True)
        return 1
    for line in manifest_lines(target, read_manifest(target)):
        say(line)
    # Both paths shell-quoted: the line is meant to be copied, and a space in
    # either would split it into arguments that name other places.
    say(f"restore it with:  {command('ayl restore')} {shown_quoted(target, 'backup')} "
        f"--db {shown_quoted(db_path)}")
    return 0


def run_restore(db_path: Path, source: Path, chat_db: Path | None, force: bool) -> int:
    """`ayl-add --restore <backup dir>`: verify a backup and put it back.

    The verification is not optional and `--force` does not skip it: a backup
    that no longer matches its own manifest is not the index that was backed
    up, and overwriting a working index with it is the one outcome worse than
    having no backup."""
    try:
        for line in restore(source, db_path, chat_db=chat_db, force=force):
            say(line)
    except (BackupError, IngestBusy) as error:
        say(str(error), error=True)
        return 1
    say(f"check it with:  {command('ayl doctor')} --db {shown_quoted(db_path)}")
    return 0


# --- entry point ------------------------------------------------------------

def build_parser(prog: str = "ayl-add") -> argparse.ArgumentParser:
    """The command line `ayl-add` accepts, built apart from `main` so that it
    can be asked what it accepts without running a command: the docs-as-code
    check of #72 compares the flags docs/add-your-own-books.md, docs/upgrading.md
    and the README tell a reader to type against this parser's own options.

    `prog` is what the usage line and the errors call the command: the
    dispatcher passes "ayl add", "ayl doctor", "ayl backup" or "ayl restore",
    which are the names a reader typed (#30)."""
    parser = argparse.ArgumentParser(
        prog=prog,
        description="Index a folder of .txt / .md / .epub / .pdf books into the Ask Your Library "
                    "LanceDB.",
        # No long-option abbreviations. `--doctor`, `--backup`, `--restore` and
        # `--rebuild` each decide WHICH command this run is, and argparse
        # resolves an unambiguous prefix to the option itself: `--doct` was
        # `--doctor`, so `ayl backup <dir> -- --doct` reported a clean index and
        # exited 0 having copied nothing (#30). A flag worth typing is worth
        # typing out.
        allow_abbrev=False)
    # Optional only because --doctor reads the index and needs no folder; a
    # run without either is the argparse error it always was.
    parser.add_argument("folder", type=Path, nargs="?",
                        help="folder of .txt / .md / .epub / .pdf files (searched recursively)")
    parser.add_argument("--backend", default=EMBED_BACKEND, choices=("ollama", "openrouter"),
                        help="embedding backend; also selects the table suffix")
    parser.add_argument("--db", type=Path, default=None,
                        help=f"LanceDB directory (default: LIBRARY_DB_PATH, else "
                             f"$AYL_HOME/index; now {shown_path(DB_PATH)})")
    parser.add_argument("--dry-run", action="store_true",
                        help="print the books, sections and chunk counts and the diff against "
                             "the book ledger; embed and write nothing")
    parser.add_argument("--prune", action="store_true",
                        help="also DELETE the rows of books whose file is no longer in the "
                             "folder (without it they are reported and kept)")
    parser.add_argument("--doctor", action="store_true",
                        help="the index half of `ayl doctor`, which is the command to type: "
                             "reconcile the book ledger against the index tables and report "
                             "any drift, and check the stamped chunker and row schema against "
                             "what this code writes; read nothing else, write nothing")
    parser.add_argument("--backup", type=Path, metavar="DIR", default=None,
                        help="with --rebuild, take this copy first; on its own, what "
                             "`ayl backup DIR` runs, which is the command to type: "
                             "copy the index and the web UI's chat database into "
                             "DIR/<timestamp>/ with a MANIFEST.json (what was copied, the "
                             "stamps, the row counts, a sha256 per file). Refuses while an "
                             "ingest is running. Take one before any upgrade that rebuilds")
    parser.add_argument("--restore", type=Path, metavar="BACKUP_DIR", default=None,
                        help="what `ayl restore BACKUP_DIR` runs, which is the command to "
                             "type: verify a backup directory against its manifest and put it "
                             "back; refuses to overwrite an existing index unless --force")
    parser.add_argument("--rebuild", action="store_true",
                        help="drop the transcripts table and index the folder from scratch — the "
                             "way out of a chunker or embedder mismatch, and the only write that "
                             "is not a mix. The books ledger keeps its ids; books it holds that "
                             "this folder does not are put back to `requested` and named. Needs "
                             "--backup <dir> (a copy first) or --force, and refuses — naming what "
                             "to run instead — when the ledger holds indexed books from another "
                             "folder, which a rebuild would drop")
    parser.add_argument("--force", action="store_true",
                        help="--restore: move the index that is there aside (it is kept, not "
                             "deleted) and restore over it, replacing the chat database too. "
                             "--rebuild: go ahead without taking a backup first, and without "
                             "the check that another folder's books are about to lose their rows")
    parser.add_argument("--chat-db", type=Path, default=None, metavar="PATH",
                        help="--backup / --restore: the web UI's chat database "
                             "(default: AYL_CHAINLIT_DIR, else "
                             "$AYL_HOME/ui/.chainlit/chat.db)")
    parser.add_argument("--cards", action="store_true",
                        help="not a feature: book cards are not built for your own books; "
                             "the flag prints why and exits 2")
    return parser


def main(argv: list[str] | None = None, prog: str = "ayl-add") -> int:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    args = build_parser(prog).parse_args(argv)

    if args.cards:
        say("--cards is not implemented: book cards are LLM-distilled summaries, which "
            "means paid model calls per book. The demo corpus ships its cards in "
            "corpus/cards/ and indexes them with "
            f"{script('scripts/ingest_demo_corpus.py --stage cards')}; there is no generic "
            f"card generator yet. Run `{command('ayl add')}` without --cards for a full-text-only "
            "index.",
            error=True)
        return 2

    # The index is about to be used — written by `add` and `restore`, read and
    # recovered by `backup`, read by `doctor`: the old-default notice, or the
    # refusal of an index inside a git work tree (ADR-032). The configured one
    # whatever clause chose it, and one named with --db alike: a path a reader
    # typed is still a folder one `git add` can commit.
    try:
        if args.db is None:
            confirm_db_path()
        else:
            refuse_index_in_work_tree(args.db.expanduser())
    except RuntimeError as error:
        say(str(error), error=True)
        return 1
    db_default = (args.db.expanduser() if args.db else DB_PATH)
    chat_db = args.chat_db.expanduser() if args.chat_db else None
    if args.doctor:
        return run_doctor(args.backend, db_default)
    if args.backup and args.restore:
        say("--backup and --restore are two different runs: take the copy, then put one back",
            error=True)
        return 2
    if args.restore:
        return run_restore(db_default, args.restore.expanduser(), chat_db, args.force)
    # Named rather than ignored: a flag that quietly does nothing is read as a
    # flag that did something.
    if args.force and not args.rebuild:
        say("--force belongs to --restore (overwrite the index that is there) or to --rebuild "
            "(rebuild without taking a backup first); on its own it does nothing", error=True)
        return 2
    if args.backup and args.folder is None:
        return run_backup(db_default, args.backup.expanduser(), chat_db)
    if args.folder is None:
        say(f"no folder given: `{command('ayl add <folder>')}`, or one of "
            f"`{command('ayl doctor')}`, `{command('ayl backup <dir>')}`, "
            f"`{command('ayl restore <backup dir>')}` over an existing index", error=True)
        return 2
    if args.rebuild and not (args.backup or args.force):
        say("--rebuild replaces every row in the transcripts table, and what it replaces is "
            "gone. Take the copy in the same command — "
            f"`{command('ayl add <folder> --rebuild --backup <dir>')}` — or say --force if you "
            "have one already (or do not want one).", error=True)
        return 2
    folder = args.folder.expanduser()
    if not folder.is_dir():
        say(f"not a folder: {folder}", error=True)
        return 2
    db_path = db_default

    try:
        books = read_folder(folder)
        if args.dry_run:
            if args.rebuild:
                say("--dry-run: nothing is dropped and nothing is written; --rebuild would "
                    "replace every row of the table below")
            return dry_run(books, args.backend, db_path, folder)
        # Before a single row is touched, and it is a hard stop: a rebuild that
        # went ahead after a failed backup would be the one sequence this flag
        # exists to make safe, run in reverse.
        if args.backup:
            code = run_backup(db_path, args.backup.expanduser(), chat_db)
            if code:
                return code
        say(f"embedding {len(books)} books with {args.backend} into {shown_path(db_path)} ...")
        counts = add_books(books, args.backend, db_path, folder, prune=args.prune,
                           rebuild=args.rebuild, force=args.force)
    except (IngestError, IngestBusy, RecoveryError) as error:  # one line, not a traceback
        say(str(error), error=True)
        return 1

    say(f"\nadded {counts['books']} books, {counts['sections']} sections, "
        f"{counts['chunks']} chunks")
    if counts["merged_headings"]:
        say(merged_headings_line(counts["merged_headings"]))
    say(f"table {counts['table']} in {shown_path(db_path)}; embedding model {counts['model']} "
        f"({counts['dims']} dims), FTS index rebuilt in {counts['fts_seconds']:.1f}s "
        f"(whole, every run)")
    for line in counts["orphaned_by_rebuild"]:
        say(f"still in the ledger, no longer in the index: {line}")
    for row in counts["vanished"]:
        say(f"still in the index, but no longer in the folder: {row.get('key')} "
            f"({display_source(row.get('source_ref') or '')}) — re-run with --prune to "
            f"delete its rows")
    if counts["pruned"]:
        say(f"pruned {counts['pruned']} book(s) whose file is gone")
    if not counts["cards_table"] and counts.get("new_table"):
        say(f"no cards_{args.backend} table here: the agent will search full text only "
            f"(book cards need an LLM and are not generated by `ayl add`)")
    say(f"ask it something:  {ask_line(db_path, named=args.db is not None)}")
    return 0


def ask_line(db_path: Path, named: bool) -> str:
    """The command that asks the index this run wrote. `LIBRARY_DB_PATH=` in
    front unless the next shell opens that index without it: no `--db` was
    `named`, and the configured path persists (`config.db_path_persists`: the
    default under AYL_HOME — clause 3 — or LIBRARY_DB_PATH from a `.env` or
    `config.env`, never one set only in this process's environment). A prefix
    the reader does not need reads as a step they must not skip; one they do
    need, dropped, sends the question to another index."""
    ask = f'{command("ayl ask")} "..."'
    if not named and config.db_path_persists():
        return ask
    return f"LIBRARY_DB_PATH={shown_quoted(db_path)} {ask}"


def ayl_add_main(argv: list[str] | None = None) -> int:
    """The `ayl-add` console script: this same run under the name it had before
    `ayl add` (#30).

    The notice is printed here rather than in `main` so that `ayl add`, `ayl
    doctor`, `ayl backup` and `ayl restore` — all of them this same `main` —
    say nothing. Removed at 0.6.0."""
    say("ayl-add is deprecated and will be removed in 0.6.0 — run `ayl add` instead "
        "(`ayl doctor`, `ayl backup`, `ayl restore` for the other flags).", error=True)
    return main(argv)


if __name__ == "__main__":
    raise SystemExit(main())
