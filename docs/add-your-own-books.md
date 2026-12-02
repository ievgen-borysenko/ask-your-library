# Add your own books

```bash
uv run ayl add ~/books            # index a folder
uv run ayl add ~/books --dry-run  # what it would change, no writes
uv run ayl doctor                 # ledger vs index, no writes
uv run ayl add ~/books --prune    # also delete books whose file is gone
uv run ayl backup ~/backups       # copy the index + chat.db, verified
uv run ayl add ~/books --rebuild --backup ~/backups  # copy, then rebuild
uv run ayl books                  # what the index holds; no model call
uv run ayl ask "..."              # ask it
```

Written as a clone types them; installed as a tool (`uv tool install`), drop the `uv run`. They
work on your index, `~/AskYourLibrary/index` — the one `ayl init` names and every command reads by
default. A prefix such as `LIBRARY_DB_PATH=~/ayl-index` on every one of them, the `ayl ask`
included, builds and reads a second index in a folder of its own instead; a plain `ayl ask` does
not see it. The demo library `ayl init --demo` builds is a separate index beside it,
so your books and the classics are never mixed unless you point `ayl add` at the demo's folder.
Wherever an index is — the default, `LIBRARY_DB_PATH` or `--db` — every command refuses it inside a
git work tree (a folder with a `.git` in it or above it), because the index holds your books' full
text and one `git add` would commit it; a backup's destination likewise. Keep your indexes outside
any repository, or set `AYL_ALLOW_WORK_TREE=1` to keep one in a work tree on purpose
([ADR-032](adr/README.md#adr-032-every-write-sink-is-refused-inside-a-git-work-tree-with-one-override)).

`ayl add`, `ayl doctor`, `ayl backup` and `ayl restore` are one program under four verbs. Each
verb's own `--help` lists what it takes; `ayl add --help` lists everything the ingest command
accepts, and anything written after a bare `--` reaches it verbatim (`ayl backup <dir> --
--backend openrouter`), except a flag that would turn one verb into another. `ayl-add`, the name
this had before, is still installed and still runs the same code; it prints one deprecation line
and is removed at `0.6.0`.

Every `.txt`, `.md`, `.epub` and `.pdf` file under the folder (recursively) is **one book**. Skipped, and
reported on stderr: hidden files and directories; **symlinks** — in or out of the folder, including
files under a symlinked directory; files that are not UTF-8 text; files with nothing but a front
matter block or a title line; a folder named `*.epub` (an unpacked EPUB, the way Apple Books keeps
one: zip it, or export it as a file; nothing inside it is read as a book of its own) and a folder
named `*.pdf` (a PDF is a single file; nothing inside the folder is read either); an EPUB that is
refused ([below](#an-epub)): DRM-protected, malformed, with an unsafe member path or an XML entity
declaration in its package files, not readable in the encoding a document declares or holding a
NUL, over the archive limits, or without text; and a PDF that is refused ([below](#a-pdf)):
without a text layer (a scan), encrypted, unreadable, or over its limits.
A link is not followed, so nothing outside the folder is ever read or embedded; copy the file in
if you want it indexed. A file skipped for any of these reasons never aborts the run — the
others are still indexed, and every skip is named on stderr (hidden ones as a single line with
the count and the first few names, so one hidden directory cannot bury the rest). Only a folder
in which *nothing* is indexable is an error, and then the existing index is left untouched.
Two file-level failures do stop the run. A `.txt` or `.md` that cannot be opened at all (no
permission, or gone since the folder was listed) ends it before anything is written (`read_book`
in `src/ask_your_library/ingest/add_folder.py`). An embedding call that fails ends it at that
book, which is marked `failed` in the ledger with the error's text, any URL in it reduced to
scheme, host and port (#107): on an index that
already has its table, the books before it stay indexed and that one keeps the rows it had; a
first run or a `--rebuild` publishes nothing (after a failed `--rebuild`, restore the backup).

Re-running the command re-indexes, **one book at a time**. Each book is resolved to a stable
`book_id` in the index's `books` ledger, its rows are deleted by that id and the new ones
appended, and its ledger row is written before and after — so a run that adds a folder of one book
to an index of three hundred touches that book alone, and the rows of the other 299 are not
rewritten (the full-text index is still rebuilt over all of them, see below). A run over a folder reads and re-embeds every book in it. The first build of
a table is still a single staged publish (nothing to update yet).
A staged publish builds `<table>__staging`, drops the live table and copies staging over; one
interrupted there (an error, a full disk, Ctrl-C, a kill) is finished by the next `ayl add`, which
promotes the staging copy when the live table does not open or when the marker the publish wrote
(`.publish-<table>.json` in the index directory) is still there. A first build or a `--rebuild`
interrupted there is the exception: the table is stamped with its embedding model only when the
run finishes (a rebuild drops the old stamp with the old table, #147), so the next plain `ayl add`
refuses the staging copy as having no embedding fingerprint, and
`uv run ayl add <folder> --rebuild --backup <dir>` is the way out. When neither copy opens,
nothing is dropped and the run stops on one line: restore a backup, or move the index directory
aside and add the books again (ADR-031).

The id is **minted, never derived**. That is what makes a correction cheap: fix `author:` in the
front matter (or on the title line), re-run, and the same book is updated rather than indexed a
second time. Two signals identify a book — its key, and failing that the fact that it is the same
file in the same folder, which is what a correction leaves untouched. Content alone identifies
nothing: a byte-identical copy of a book under another title is a second book, with a warning
naming the first, because the alternative is one book silently replacing another.

One case the rules cannot carry, and it is worth knowing before it surprises you: when the key
comes from the **file name**, renaming the file to correct the author changes the key and the path
in the same move, and nothing is left to tell a correction from a second copy. The new name is
indexed as a new book and the old one is reported as vanished; `--prune` clears it. Put the title
and author in front matter if you expect to correct them.

The ledger also makes an interruption visible, and it is careful about what it concludes from
one. A crash while a book was being embedded leaves the index holding the *previous* version of
that book, which from the outside is indistinguishable from a finished write — so every row
carries the revision of the book it was built from, and the recovery pass compares that with what
the ledger asked for. Matching, the rows are confirmed; not matching, the book is re-indexed, or
reported as `STALE` if this run does not cover it. It is never quietly marked as done. Deleting and appending is not one transaction, so a crash in
between leaves a book out of the index; the ledger row still says `requested`, and the **recovery
pass at the start of the next run** finds it, re-indexes it when that run covers it, and names it
when it does not. Nothing else in the index can tell you that a book you added last month is
quietly absent.

The BM25 (full-text) index is still rebuilt **whole** after every run, because LanceDB drops it
with the table it belongs to. That cost is now measured rather than assumed: **0.8 s for the
7,285 rows the demo corpus had at `sentence-pack-1`**, about 0.1 ms a row — the same books are
about 11,282 rows after the re-chunk (#28) and that second number has not been timed, so the rate
is the claim here, not the total. The seconds of each run are written into
the ledger rows it wrote. An incremental merge is not worth its complexity at that price.

The index is checked, not trusted:

```
uv run ayl doctor
```

reconciles the ledger against the index tables and reports the drift — a book the ledger calls
indexed with no rows, a book in the index the ledger has no row for, a book requested and never
finished, one key with two ids. It writes nothing and exits non-zero when it finds something, so
it can gate a script. Re-running `ayl add` is what repairs.

**A book whose file is gone** is reported, not deleted: a folder that failed to mount, a file
being edited in place and a half-finished sync all look exactly like a deletion. `--dry-run` lists
such books as `VANISHED`, a normal run names them at the end, and only `--prune` removes their
rows and their ledger entry. Only books of the folder you named are ever considered: one index can
hold several folders, and the books of the others are not missing merely because this folder does
not have them. `--prune` deletes full-text rows only: a **book card** of the same key is kept and
the run says so, because `ayl add` never writes the cards table and a card is a model call per book
that usually came from the demo corpus. The catalogue then lists that key as a book with no text
until you delete the card yourself, and `--doctor` names it as a card without a book.

**Upgrading an existing index** usually needs nothing from you, and the exceptions say so out
loud. The first run over an index built before the ledger backfills one row per book already in it
(`chunker: legacy`, because nothing recorded which chunker wrote them) and adds the `book_id`
column to the table by a staged copy that re-embeds nothing. One caveat, stated because it is
invisible otherwise: a backfilled row carries no content digest, so the *first* author correction
after such an upgrade still creates a second book. The re-ingest records the digest, and every
correction after it renames in place.

What an upgrade may NOT do is silently invalidate an index that took half an hour to build. Each
table is stamped with the chunker and the row schema that wrote it, and a disagreement **warns on
read and refuses on write**: the index goes on answering, and the next `ayl add` into it stops
before embedding or deleting anything, naming both versions and the way out. A rebuild is the way
out, and it discards what it replaces — so take a copy first.

**This release is the first time that happens.** The chunker changed in #28 (`sentence-pack-1` ->
`sentence-pack-2`: chunks packed to 2,400 characters instead of 4,000, so a hit is no longer
longer than the window the model reads it through), so an index built before 2026-09-17 warns on
every read and refuses the next write until you run the three commands below. Expect a full
re-embed and about 55% more rows. If your index was fed from more than one folder, `--rebuild`
goes **once** — it drops the whole table, so a second one would throw away what the first
produced — and every other folder follows with a plain `uv run ayl add <folder>`, which appends.
A rebuild that would drop another folder's books refuses and says so before dropping anything. Cards are cut
by a different rule and are not affected. See [upgrading](upgrading.md) for what the warning and
the refusal actually say.

```bash
uv run ayl backup ~/ayl-backups                          # index + chat.db + a verified manifest
uv run ayl doctor                                        # what this code makes of that index
uv run ayl add ~/books --rebuild --backup ~/ayl-backups  # copy, drop, re-index
uv run ayl restore ~/ayl-backups/<timestamp> --force
```

`--rebuild` is what a refusal names, because a plain re-run hits the same refusal: it drops the
transcripts table and indexes the folder from scratch. The `books` ledger is kept, so every book
keeps its minted id; books the ledger holds that this folder does not lose their rows with the
table, go back to `requested` and are named at the end of the run. It needs `--backup <dir>` in
the same command (taken first) or `--force`, and it is also the way out of a first build or a
rebuild that was interrupted (above).

`--backup` refuses while an ingest is running (both write paths hold an `flock` on a lock file
beside the index directory, `.ayl-ingest-<name>.lock`) and finishes any half-swapped staged rebuild
before it copies, which is what makes the copy a copy of a *whole* index. `--restore` verifies every
digest before it touches anything, stages the copy beside the target and publishes it by rename, and
moves the index it replaces aside rather than deleting it. The whole procedure, and what each kind
of upgrade costs, is [`docs/upgrading.md`](upgrading.md).

**The book key** is `Title — Author` — the string the agent cites and filters chapter reads on.
It is taken from, in priority order:

1. a YAML front matter block at the top of the file (`title:`, `author:`);
2. the first line, when it is a standalone title line — a Markdown heading, or a short line
   followed by a blank one — in the form `Title — Author` or `Title by Author`; that line is then
   dropped from the book text;
3. the file name: `Title - Author.txt` → `Title — Author`; a plain `Title.txt` →
   `Title — Unknown`.

Two files that resolve to the same key are refused rather than merged; give one of them front
matter. The row key derived from the key keeps a short digest of it (`the-green-ledger-…-9f2c1b04`),
so two titles that reduce to the same ASCII slug — two Cyrillic titles, say — stay two books
instead of one silently overwriting the other.

**Chapters** come from Markdown `#` / `##` headings (a lone `#` above `##` headings is read as
the book title, not a chapter), else from the same whole-line prose heuristic the demo corpus
uses (`CHAPTER IV.`, `STAVE ONE`, `LETTER 3`, …), else the file becomes a single section named
`Full text`.

**Nothing in your file is dropped, and nothing spurious is added.** Every heading becomes a
section, however short its text — a two-line `CHAPTER I` is a chapter — and the text before the
first heading is kept as a section named `Front matter`; a heading with nothing under it keeps a
section too, with the heading line as its text. The one exception is a table-of-contents line in
a `.txt` file (Markdown headings are taken as written), and it is still not dropped: a prose
heading whose text runs to fewer than
200 characters **and whose title reappears later in the file** is read as a contents entry, so
its heading line and its text are merged into the section above it (into `Front matter` when it
comes before the first real section) instead of opening one. That test is deliberately narrow —
a short heading whose title never comes back is a genuinely short chapter and keeps its own
section — and it is a heuristic, not a parser of book structure: a short real `CHAPTER I` in a
volume whose numbering restarts in the next volume is read as a contents line and merged (reported,
never lost); if that shape matters to you, split the volumes into files. Both halves of the rule
matter: without the merge, the contents page of a raw Gutenberg `.txt`
took the bare names `CHAPTER I`, `CHAPTER II`, … for its one-line entries and the real chapters
were renamed `CHAPTER I (2)`, so drilling into chapter one landed on a line of the contents
page. Every merge is reported: one warning per heading (its title, how much text followed it,
where the text went) and a `N short headings merged into their preceding section` count in the
run summary and in `--dry-run`.

Section names are then made unique within the book (`Chapter I`, `Chapter I (2)`, and so on
until the name is free, so a file that already contains a `Chapter I (2)` still gets three
distinct sections). Uniqueness is not cosmetic: the section name is part of the chunk id and is
how the agent addresses a chapter when it drills down, so two sections sharing a name would read
as one. The demo corpus is cut more aggressively — it *discards* contents lines and short
chapters, with a pinned manifest behind that — but your own files lose no text, and `--dry-run`
lists every section that would be indexed.

**Local vs paid.** `ayl add` makes no paid calls by default (`EMBED_BACKEND=openrouter` is the
exception): chunking is local, embeddings are computed by your local Ollama (`bge-m3`), and the
LanceDB is written on your machine. Asking questions is free too in the shipped default, which
answers on that same local Ollama. Only `LLM_BACKEND=openrouter` costs money — the orchestrator
LLM: under $0.001 per research question on the demo core set with the hosted default since
2026-09-18, and roughly $0.04-0.05 on Sonnet 4.6, the hosted default before, at `v0.2.0-rc1` — the
figures and the runs [`cost.md`](cost.md) works through. (An earlier `v0.1.0` measurement, before the 2,500-character
window and the coverage gate, read $0.03-0.04; this page used to quote that one.)
`EMBED_BACKEND=openrouter` would send your book text to the embedding API too; the default does
not.

**What you do not get:** book cards. The demo corpus carries a distilled card per book (plot,
characters, takeaways) as a second corpus, and generating one costs an LLM call per book, so
`ayl add` does not make them — `--cards` prints that and exits. An index without a
`cards_<backend>` table is fully supported: the agent searches full text only and says so — the
preflight reports it as a notice (not an error) at CLI start-up and as the first message of a web
chat, and `library.search` logs it once
per process. Answers are still cited and quote-checked; broad "what is this book about" questions
are simply weaker without cards.

`ayl add` writes into an existing table only when the table's fingerprint (`index_meta`) matches
the configured embedder exactly — same model, same dims. A table built by another model, and a
table with **no** fingerprint at all (matching dims prove nothing about the model), are both
refused before anything is embedded: one table, one model. Stamp a known-good unstamped table
with `uv run scripts/ingest_demo_corpus.py --stage stamp-meta`, or rebuild it.

Prefer to build the index yourself? The table contract: `transcripts_<backend>` (and optionally
`cards_<backend>`) with columns `chunk_id, note, book, source, section, text, vector, book_id,
book_rev`,
stamped via `index_meta.write_index_meta` — which now also records the chunker and a schema
version. `book_id` and `book_rev` are new and sit *beside* `note` rather than replacing it, so chunk ids
are byte-for-byte what they always were; a table without the column still reads, and the next
`ayl add` over it adds one. Beside the index tables is the `books` ledger — `book_id`, `key`,
`title`, `author`, `source_ref`, `sha256`, `chunker`, `embedding_model`, `status`, `error`,
`requested_at`, `indexed_at`, `rows`, `fts_seconds` — which is what `--doctor` reads. `sha256` is
a digest of the book's *text*, taken after the front matter and any title line are off it, so
correcting the metadata does not read as a different book; `source_ref` is
`local:<folder digest>:<path inside the folder>`, the folder as a digest rather than a path so
that nothing in the ledger names a directory on your machine. The index rows carry the first
16 characters of that digest as `book_rev`, which is what lets a recovery tell a finished write
from the version before it. `schema_version` is read from the table's own columns: `2` once the
rows carry `book_id` and `book_rev`, `1` for a table not yet migrated and for the cards table,
which never gains them. The
catalogue deliberately does not: what your library holds is answered from the rows that can
actually be searched, never from the record of what was ingested. `ayl add` is that contract with
a CLI in front of it.

## An EPUB

An `.epub` is read for what it declares, never guessed at. **The book key** is the package
metadata: `dc:title`, and `dc:creator` as the author — the creators with the author role (`aut`),
or with no role at all, joined with commas, so a translator or an illustrator is not named as the
author; every creator when none of them qualifies. With no `dc:title` the file name rule above
applies (`Title - Author.epub`); with a title and no creator the author is `Unknown`. Front
matter and title lines do not apply: an EPUB has metadata of its own.

**A chapter is one file of the spine.** The spine is the reading order the book itself declares;
each of its XHTML/HTML documents is read in that order, and the documents marked `linear="no"`
(notes, answer keys — text with no place of its own in the reading order) follow the rest rather
than being dropped. The navigation document itself is not read as text when the spine lists it:
it is the contents page, and its entries are the section names already. A document is named by the book's table of contents — the EPUB 3 navigation
document (`<nav epub:type="toc">`), or the EPUB 2 `toc.ncx` when there is none — with the first
entry that points at it, in the order the contents list them, so a part named above its chapters
keeps its own name and a chapter keeps its name when the contents also list a scene inside it. A
document the contents do not name continues the section before it (a chapter split over two
files, which converters do for size); one before the first named document is `Front matter`
(cover, title page, copyright page), the rule a `.txt` follows for text before its first heading.
An unnamed `linear="no"` document continues nothing, so it is a section of its own, `Notes`
(`Notes (2)` for the next), and a note is never cited as the chapter read before it. **With no usable table of contents** — none at all, or one that names none of the spine's
documents — every document with text is a section of its own, `Section 1`, `Section 2`, … in
reading order, and a book of one document is `Full text`. Nothing is inferred from headings in
the text. Section names are made unique as for a text book. **A label is at most 500
characters**: a title, an author line or a contents entry longer than that is cut to its first
490 characters, `… ` and eight hex characters of a SHA-256 of the whole of it, and the book is
indexed (every chunk of it carries a copy of its labels). The digest keeps two long titles that
differ only past the cut, two volumes of one work, apart as two books.

The text is taken out of the markup with Python's HTML parser: paragraphs and headings become
paragraphs, scripts, styles, SVG and images are left out, whitespace is normalised, and the
control and invisible characters the text path strips are stripped here too. A document may
declare its encoding in its XML prolog (`windows-1252`, say); one that does not decode as it
declares, or declares UTF-7 or a codec that is not a character set, refuses the book rather than
indexing mojibake. So does a document whose decoded text holds a NUL: a UTF-16 or UTF-32 file
without a byte-order mark, its usual source, would otherwise be indexed as its raw markup. A DTD
in a content document is dropped: the HTML parser never expands an entity it declares, so it is
not refused there, only in the package files below.

**Refused, with one line naming the file and why** — never a line of its text — and the rest of
the folder is indexed as usual:

- **DRM-protected**: a `META-INF/encryption.xml` that lists anything other than font obfuscation
  (the IDPF and Adobe algorithms that only mangle an embedded font). Nothing is decrypted, stripped
  or worked around; a book you bought with DRM is not indexable, by design.
- **Malformed**: not a zip archive, no package document, no spine, a package or contents file that
  is not well-formed XML, a reference to a file the archive does not hold.
- **Unsafe**: an archive member whose path is absolute or climbs out with `..`, and a package
  file (`container.xml`, the package document, `toc.ncx`, `encryption.xml`) that declares an XML
  entity (the "billion laughs" shape; a book has no need of one).
- **Not readable in its declared encoding**, or **holding a NUL**: see above.
- **Could not be read**: anything else that goes wrong reading the file. The line names the kind
  of error and nothing of what it said, and the rest of the folder is indexed as usual.
- **Too large**: more than 10,000 files in the archive, a directory over 16 MiB, any one file
  over 64 MiB uncompressed, over 512 MiB uncompressed in total, or more than **20 million
  characters** of text in its documents (the PDF figure; counted as the documents are read, with
  two characters for each document, the blank line that may join it to the one before, so the rest
  of the book is not read once it is over). The file count is checked from
  the archive's end record and its directory, before the archive is opened, so a directory of a
  million entries costs no memory to refuse. A **ZIP64** archive is refused outright: ZIP64 exists
  for more than 65,535 files or a file over 4 GiB, which no EPUB needs. What is read is read into memory by name — nothing is ever
  extracted to disk — and every read is cut off at the per-file cap, whatever the archive claims.
- **No text**: a spine with no XHTML/HTML document, or one whose documents hold no text (a book of
  images).

The limits of what is read — fixed layout, MOBI and AZW, footnotes, a file that holds several
chapters — are in [Known limits](known-limits.md).

## A PDF

A `.pdf` is read through its **text layer**: the characters its pages draw, as the
[`pypdf`](https://pypi.org/project/pypdf/) library extracts them (BSD-licensed, pure Python,
installed with `ayl`; [ADR-030](adr/README.md#adr-030-pdf-is-read-through-its-text-layer-with-pypdf-in-a-child-process-bounded-from-outside-and-encryption-is-refused)).
Nothing is rendered and nothing is recognised from images: a scanned book has no text layer, and
is refused rather than indexed empty.

**The book key** is the document's own metadata: `/Title` and `/Author` in its information
dictionary, else `dc:title` and the `dc:creator` names in its XMP metadata. With no title the file
name rule above applies (`Title - Author.pdf`); with a title and no author the author is
`Unknown`. A title the producing program wrote for you (a word processor's file name, say) is
taken as written; front matter and title lines do not apply. A title, an author line or an
outline entry longer than 500 characters is cut as an EPUB's is.

**A section comes from the outline**, the bookmarks a PDF viewer shows in its side panel, when the
document has one. Each top-level entry opens a section at the page it points to, and the section
runs to the page before the next entry's; when the top level is a single entry with entries
under it (a book whose one bookmark is its own title), the level under it is used instead. Pages
before the first entry are `Front matter`. The outline's order does not matter, the pages' does:
sections are in page order. A page is the smallest unit: the page an entry points to belongs
wholly to that entry's section, so a chapter that starts halfway down a page takes the end of the
chapter before it along, and when two entries point at the same page the first one names it. Deeper entries (sections inside a chapter) do not split it. An entry that points at no
page of this document (past the last page, at something that is not a page, at another file) is
ignored, and so is one with no title. When no entry is left, or the outline cannot be read, or it
is too deep or too large (more than 10,000 entries or 32 levels), the run says so in one line and
indexes the pages instead.

**Without an outline, a page is a section**: every page with text, named `Page N`, where N counts
from the first page of the file — the number a viewer's page box shows, not the number printed on
the page. A page without text is no section, so the numbering keeps its gaps.

The text of a page is `pypdf`'s plain extraction, in page order: every run of whitespace becomes
one space, lines are trimmed and empty ones dropped, and the control and invisible characters the
text path strips are stripped here too. A word hyphenated at a line end stays hyphenated, running
headers, footers and page numbers are read as text, and a two-column page comes out in the order
it was drawn — see [Known limits](known-limits.md).

**Refused, with one line naming the file and why** — never a line of its text — and the rest of
the folder is indexed as usual:

- **No text layer**: fewer than 200 characters of text (whitespace not counted) on its first 10
  pages, or on all of them when it has fewer. A scan needs OCR, which `ayl` does not do; a PDF
  you ran OCR over yourself has a text layer and is read. Ten pages, because a real book's cover,
  half-title and title page can be nearly empty.
- **Encrypted**: any `/Encrypt` dictionary, a password to open the file or only restrictions on
  what may be done with it. No password is tried, the empty one included, and nothing is
  decrypted; save an unrestricted copy if you have the right to.
- **Could not be read**: anything the library raises while it reads the file — not a PDF, cut
  short, a damaged object, a reference cycle, a stream that inflates past **16 MiB**, chains more than
  **4** filters or passes more than **128 MiB** through its decoding, a font map
  past the library's own limits, an array or a dictionary of more than **100,000** entries, a
  page whose instructions hold more than **2 million** tokens (a vector figure of more than about
  650,000 segments drawn on the page itself; one drawn as a form is skipped and the page read).
  The line names the kind of error
  (`could not be read (PdfStreamError)`) and nothing of what it said. A damaged cross-reference
  table alone is not a refusal: the library rebuilds it.
- **Too long or too large to read** — the bound that holds whatever is inside the file. Each PDF
  is read by a separate Python process that `ayl add` starts:
  - it took longer than **60 s** to read: `ayl add` stops the reading process, and anything it
    started;
  - it needed more than **1 GiB** of memory to read: `ayl add` reads the reading process's memory
    fifty times a second, from outside it, and stops it past the cap; the process also watches the
    highest its own memory has been and stops itself, and on Linux the kernel will not let it
    reserve more than the cap plus 768 MiB of address space. On macOS, which lets no process set itself a hard memory
    limit, the bound is a sampled one: a file that allocates as fast as the machine can is
    stopped at the cap plus what the machine fills in between two looks — up to about 0.7 GiB
    under a 256 MiB cap, measured — so the most a PDF can hold for the moment before it is stopped
    is a few hundred MiB over 1 GiB;
  - memory cannot be measured here, so the file is not read: the process could not be started, its
    memory cannot be read on this system, or it could not watch its own. A file is never read
    unwatched.

  A 400-page book reads in well under a second and a few dozen MiB; a file built to make the
  library loop or allocate — a font's character maps rebuilt for every page, a form drawn
  hundreds of times — ends in one of these two lines instead of stalling the run.
- **Too large**, before that, each with its own line:
  - the file is larger than **256 MiB**;
  - it has more than **5,000 pages**, or its page tree is too deep or too large to read (more than
    10,000 entries or 64 levels, or pages holding more than **2 million** entries between them,
    a page counted once for every place the tree names it);
  - a page in it holds more than **100,000 characters** of text (the bytes it shows are counted
    while the page is read, the characters they make after it), or the book more than
    **20 million**.

  A page draws at most 200 forms; the library skips the rest of them.
- **No text** at all after extraction, or **no pages**.

A PDF that is read but **mostly without text** — fewer than half its pages yield any, the shape of
a scan with a text-layer cover and front matter, which the ten-page rule lets through — is
indexed with what it has, and the run says so in one line: `only 12 of its 300 pages have text
(the others may be scanned images, which are not read)`.

What is never done with a PDF: no JavaScript is run, no action or link is followed, no attached
or embedded file is read, no page is rendered, no image is decoded, and no external program is
started.

## More than one library

`LIBRARY_DB_PATH` is a whole index, not a filter, so a second shelf is a second directory and
nothing else. Point it somewhere new (outside any repository), add a folder, and every command —
`ayl add`, `ayl doctor`, `ayl ask`, the web UI, the eval runner — answers from that library alone:

```bash
LIBRARY_DB_PATH=~/ayl-tech uv run ayl add ~/engineering-books
LIBRARY_DB_PATH=~/ayl-tech uv run ayl ask "where is the error budget formula?"
uv run ayl ask "who is Fagin?"                                 # your own index, untouched
```

Two indexes rather than a shelf column on one, deliberately: the catalogue ("what do I have?",
"anything by this author?") is exhaustive over the index it reads, so it stays truthful per shelf,
and a number measured over one library keeps its meaning when another is added. The cost is that
one question is answered from one library.

The project's own second shelf is [`corpus-tech/`](../corpus-tech/README.md) — thirteen openly
licensed engineering books, guides and papers, fetched at build time rather than committed. Its
README has the recipe, including the one thing `ayl add` does not do: a **book card** needs a
model, so the cards table of any index is written by
`scripts/ingest_demo_corpus.py --stage cards --cards-dir <folder of cards>`.
