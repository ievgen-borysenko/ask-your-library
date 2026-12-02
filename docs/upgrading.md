# Upgrading, and the backup that survives one

Building an index takes about half an hour for the demo corpus and longer for a real library, and
some upgrades change what a chunk or a vector *is*. The rule this project holds itself to is that
an upgrade never silently invalidates an index — it either migrates it in place, or it says what
it needs and leaves the index answering until you decide to spend the rebuild.

**Before any upgrade, take a backup.** It is the only copy that survives a rebuild:

```bash
uv run ayl backup ~/ayl-backups
```

The commands on this page are written as a clone types them, after `uv run`; installed as a tool
(`uv tool install`), type the same commands without it.

`ayl backup`, `ayl restore`, `ayl doctor` and `ayl add` are one program under four verbs, so
every flag on this page is one of its flags; `ayl <verb> --help` lists the ones that verb takes.
Without `--db` they work on your index, the one every command reads by default
(`LIBRARY_DB_PATH`, else `$AYL_HOME/index`: `~/AskYourLibrary/index` unless you set either);
`--db <dir>` aims the whole command at another index — the checks it runs and the report it
prints alike. Upgrading from a version before `ayl`: the two names
it replaced, `ask-library` and `ayl-add`, are still installed and still run the same code — each
prints one deprecation line and is removed at `0.6.0`, so a script of your own has one minor
release to change the name it types.

## From 0.5.x to 0.6.0

Not released yet: this section collects what 0.6.0 changes for an existing install as it lands.

1. **Nothing of your books is written inside a git work tree, whatever path names it (#200,
   [ADR-032](adr/README.md#adr-032-every-write-sink-is-refused-inside-a-git-work-tree-with-one-override)).** Until now only the *default* index (and the demo library and the local
   cards) was refused inside a repository; a path you named was obeyed. Since 0.5.0 the index is
   your own books, and the scratchpads, the chat database and a backup all carry their text, so
   every one of them is refused when its path resolves inside a git work tree — a folder with a
   `.git` in it or above it — however the path was chosen. Read commands are refused too: `ayl
   ask`, `ayl doctor` and `ayl books` exit 1 over an index inside a work tree, as `ayl add` does.
   A 0.5.x setup meets this at its first command when any of these is inside a work tree:
   `LIBRARY_DB_PATH` (in your `.env`, `$AYL_HOME/config.env` or the shell), an index at the old
   `data/lancedb` in the checkout you run from, `ASK_SCRATCH_DIR`, `AYL_CHAINLIT_DIR`, a
   checkout's old `.chainlit/chat.db`, or `AYL_HOME` itself. It sees one line naming the path,
   the work tree, the variable that moves that one thing, and the override:

   ```
   /…/notes/ayl-index is inside the git work tree /…/notes: the index would land in a checkout,
   where one `git add` commits it, and nothing that may never be shared — your books' text, or
   anything built from it — is written there. Set LIBRARY_DB_PATH to put the index somewhere
   else, outside any repository; `--db` names another index for one command. Or set
   AYL_ALLOW_WORK_TREE=1 to keep it in a work tree on purpose.
   ```

   (one line on the terminal, wrapped here). Nothing is moved for you. Pick one of three:

   **Move the index out** (the default place is outside any repository). `ayl backup` opens the
   index it copies, and the chat database it copies with it, so it needs the override for this one
   command when either is inside a work tree (a checkout's old `.chainlit/chat.db` included: it is
   opened read-write) — run it in the checkout when the index is the old `data/lancedb` there:

   ```bash
   AYL_ALLOW_WORK_TREE=1 uv run ayl backup ~/ayl-backups
   uv run ayl restore ~/ayl-backups/<timestamp> --db ~/AskYourLibrary/index \
       --chat-db ~/AskYourLibrary/ui/.chainlit/chat.db
   # then delete the LIBRARY_DB_PATH line from .env / $AYL_HOME/config.env (unset, the index is
   # $AYL_HOME/index), and move the old index folder out of the repository
   uv run ayl doctor                                   # the same books, the same stamps
   ```

   **Move only the scratchpads or the chat database**: point `ASK_SCRATCH_DIR` at a folder outside
   any repository, or unset it (`$AYL_HOME/scratch`); old scratchpads are a per-run log, and
   nothing needs to be carried over. For the chat database, with the web chat stopped, move the
   files of the folder `AYL_CHAINLIT_DIR` names (or the checkout's `.chainlit/`) and unset the
   variable — the auth secret too, or the next start mints a new one and you log in again:

   ```bash
   mkdir -p ~/AskYourLibrary/ui/.chainlit
   mv <that folder>/chat.db* <that folder>/auth-secret ~/AskYourLibrary/ui/.chainlit/
   ```

   With `AYL_HOME` itself inside a repository, set `AYL_HOME` to a folder outside one (unset, it
   is `~/AskYourLibrary`), move the index and the chat database as above, and move
   `config.env` and `cards/` with `mv`.

   **Keep it where it is, on purpose**: `AYL_ALLOW_WORK_TREE=1`, exported or in a `.env` or
   `$AYL_HOME/config.env` — exactly `1`; any other value is unset. Every command then says once on
   stderr, per kind of file, that it is writing inside a work tree, and nothing but you stops a
   `git add` from committing your books' text. An index at the old `data/lancedb`, or a checkout's
   old `.chainlit/chat.db`, is found there only by a rule that is going away (#202): name its folder
   as well, `LIBRARY_DB_PATH` or `AYL_CHAINLIT_DIR` set to the absolute path, as the notice each
   prints says, and it stays where it is after that.

## From 0.5.1 to 0.5.2

A patch: nothing to migrate and nothing to rebuild. Upgrade the install (`uv tool install --force
git+https://github.com/ievgen-borysenko/ask-your-library@v0.5.2`, or `git pull && uv sync` in a
clone); an index 0.5.1 built, its stamps and `config.env` are read as they are, because the
chunker and the row schema are the ones 0.5.1 had. What an existing install meets:

1. **Python 3.11.5 or later.** `requires-python` is now `>=3.11.5`: the EPUB reader's DOCTYPE
   match needs it, and 3.11.0 to 3.11.4 matched it wrongly. On a Mac, `scripts/install-mac.sh`
   builds a clone's environment on 3.11.5 to 3.14, the series the locked wheels cover (#158); a
   plain `uv sync` on an interpreter newer than 3.14 turns into source builds
   ([quick start](quick-start.md#install)).
2. **EPUB books that 0.5.1 read wrongly are read again by the next `ayl add <folder>`.** A
   chapter whose HTML leaves out `</head>` (#154), a document with a UTF-32 byte-order mark (#155)
   and a DOCTYPE in lowercase, outside the prolog or with `]>` in a quoted value (#156) lost text,
   let markup in as text, or refused the book under 0.5.1. `ayl add` reads and re-embeds every
   book of the folder it is given on every run, so a plain `ayl add <folder>` reads them again;
   `--rebuild` is not needed.
3. **Some files are now refused, and a book 0.5.1 indexed from one keeps its rows.** An EPUB
   document whose text holds a NUL (a UTF-16 or UTF-32 file without a byte-order mark, or a stray
   NUL in UTF-8, which 0.5.1 stripped), an EPUB of more than 20 million characters of text (#124),
   and a PDF over one of the caps 0.5.2 sets on the PDF library (#159, #161, #165;
   [A PDF](add-your-own-books.md#a-pdf) lists them) are refused, each on one line; a PDF whose
   outline alone holds an object over a cap is not refused, it is indexed by its pages under a
   note that its outline could not be read. These caps are fixed in the code, not settings. A refused file is not part of the run, so the rows an earlier
   run wrote for it stay and keep answering. To take them out, move the file out of the folder
   and run `ayl add <folder> --prune`, with at least one readable book left in the folder (a run
   in which no book reads stops before it prunes anything). An EPUB refused for a NUL is kept by
   saving that document as UTF-8 in an EPUB editor, with any NUL taken out, and running
   `ayl add <folder>` again.
4. **An EPUB's or a PDF's label over 500 characters is cut (#124).** A title, an author line or
   a contents or outline entry longer than that is indexed on the next run as at most its first
   490 characters, `… ` and eight hex characters of a digest of the whole label; a `.txt` or
   `.md` title is not cut. The file is the same, so the book keeps
   its id, and its rows are replaced.
5. **A rebuild 0.5.1 did not finish still carries the old stamp (#147).** A `--rebuild` now drops
   the table's stamp with the table, so one interrupted under 0.5.2 leaves its staging copy
   unstamped, and the next plain `ayl add` refuses it, naming
   `ayl add <folder> --rebuild --backup <dir>`. A rebuild that 0.5.1 started and did not finish
   (stopped while embedding, in its publish copy, or before its final stamp) still carries the
   stamp of the model it replaced: run that `--rebuild` again rather than a plain `ayl add`.
   `ayl backup` over an index whose interrupted rebuild cannot be finished now stops on the one
   line `ayl add` prints and exits 1 ([from 0.5.0 to 0.5.1](#from-050-to-051), item 2).
6. **The web chat's login field reads Username (#139).** On its next start `ayl ui` replaces the
   translation and the welcome page in the web chat's app root (`$AYL_HOME/ui` by default) when
   the copy there is the one 0.5.0 or 0.5.1 wrote; a copy you edited is left alone, with its old
   wording.
7. **The demo library, from a clone.** Project Gutenberg regenerated Frankenstein and The Hound of
   the Baskervilles, two of the six starter books, and Moby Dick and The Odyssey, and 0.5.2 pins
   their new files (#170, #182). A demo library that is already built needs nothing. A build that
   still has work to do (one that was interrupted, or `--demo --full` after the starter) checks
   every cached download against the new pins, and a copy cached before the change (in
   `~/AskYourLibrary/demo/cache/raw/`, or the clone's `data/raw/` for a build run by hand) stops it
   on a checksum mismatch naming the file: move that file out of the cache and run the same
   command again, which downloads it anew.
8. **The search loop behaves differently, with nothing to migrate.** It no longer runs a search it
   already ran in the same question, nor keeps a quote it already holds (#163), and it may stop on
   a new reason, "no new query"; `reflect` is shown the searches already run (#179); and `observe`
   is shown two book cards per step (four when the question is to identify a book), transcripts
   first, and normally each card once (#184; a card comes back after a refused quote of its book,
   after a clarify answered with its book, and on a step that retrieved only cards already shown,
   as the [changelog](CHANGELOG.md) entry says). The CLI and the web chat name a search that already ran.
   The Ollama-not-running message is three lines that name the action for this platform (#140),
   and with `LLM_BACKEND=ollama`, `ayl ask` says on stderr before the first run that a research
   answer takes minutes (#137); the exit statuses are unchanged.

## From 0.5.0 to 0.5.1

A patch: nothing to migrate and nothing to rebuild. Upgrade the install (`uv tool install --force
git+https://github.com/ievgen-borysenko/ask-your-library@v0.5.1`, or `git pull && uv sync` in a
clone); the index, its stamps and `config.env` are read as they are. What an existing install
meets:

1. **A file `.publish-<name>.json` may appear in the index directory**, beside the tables (for
   `_index_meta`, or the transcripts table). A rebuild of a table writes it, atomically, before it
   drops the live table, and removes it once the copy opens with every row; it stays only when a
   publish was interrupted, and while it is there the next write promotes the staging copy
   (ADR-031). Leave it where it is: deleting it takes away the one record that the live table may
   be an older, shorter version of itself. It is written only for an index in a local directory.
2. **An index an interrupted 0.5.0 rebuild left broken heals on the next `ayl add`.** In 0.5.0, a
   publish copy interrupted part way (an error, a full disk, Ctrl-C, a kill) left the live table
   listed and unreadable beside a complete staging copy, and the next write deleted the staging
   copy. While that staging copy is still there, the next `ayl add` (or `ayl backup`) drops the
   unreadable table and promotes it. When neither opens, nothing is dropped and the run stops on a
   `RecoveryError` that says what to do: restore a backup, or move the index directory aside and
   add the books again. `ayl add` prints it as one line; in 0.5.1 `ayl backup` stops on the same
   message under a traceback, and from the next release it prints the one line too. An index
   where a 0.5.0 run already went past such an interruption has lost its staging copy, and 0.5.1
   cannot bring it back: restore a backup, or rebuild.
3. **Failure text no longer carries a URL's credential (#107)**, and what was stored before is not
   rewritten. If an endpoint URL with a `user:password@` or a token in it failed under 0.5.0, the
   failure line may be in `chat.db`, the books ledger or an eval report: rotate that credential,
   and move it out of the URL ([known limits](known-limits.md) lists the outputs the fix does not
   reach).

## From 0.3.1 to 0.5.0

0.5.0 is the next release after 0.3.1: the 0.4.0 milestone was closed without a tag, and its work
ships here. What a reader of 0.3.1 meets, in the order it matters:

1. **One command, `ayl`.** `ayl ask`, `ayl add`, `ayl doctor`, `ayl backup`, `ayl restore`,
   `ayl books`, `ayl ui` and `ayl init`. The old names, `ask-library` and `ayl-add`, still run the
   same code and print one deprecation line each; they are removed at 0.6.0. A flag of
   `ayl-add` that chose another command (`--doctor`, `--backup`, `--restore`) is its own verb now.
2. **An install that is not a clone.** `uv tool install
   git+https://github.com/ievgen-borysenko/ask-your-library@v0.5.2` (0.5.0's second patch, the
   one to install) puts `ayl` on your `PATH` ([quick start](quick-start.md#install)); a clone keeps
   working as before, with `git pull && uv sync`. The demo library and the evals still need a
   clone.
3. **`AYL_HOME`.** Everything built on this machine — your index, the demo library, the
   scratchpads, the web chat's database, the configuration `ayl init` writes — now defaults to
   `~/AskYourLibrary` instead of the directory a command is typed in. An index at the old default,
   `data/lancedb`, is not moved: it is read where it is, with one notice per process, until
   0.6.0, when it becomes an error ([below](#the-index-moved-to-ayl_homeindex); ADR-026). A `.env`
   copied from 0.3.1's `.env.example` sets `LIBRARY_DB_PATH=data/lancedb` and keeps the index
   there silently; delete the line after the move.
4. **`ayl init`** checks Ollama, pulls the models, writes `$AYL_HOME/config.env`, and says where
   your books go; it never rewrites a `.env` or a `config.env` that already chooses the mode, and
   it reports an index or chat database at the old place with the commands that move it, rather
   than building a second one ([quick start](quick-start.md#the-first-run-ayl-init); ADR-027 for
   the order the three configuration files are read in).
5. **The index stamp says more.** Besides the embedding model it now records the chunker and the
   row schema each table was built with (ADR-020, amended): a different embedding model is still
   fatal on read, and a *stamped* chunker that is not this code's reads with a warning and refuses
   the next write. **An index 0.3.1 built has no chunker stamp** — the stamp gained the chunker
   after that release — and an absent stamp is not a mismatch, so nothing warns about it, although
   its rows were cut by the old chunker. `ayl doctor` prints its stamps and how long its chunks
   are; the rebuild that brings it to the new chunker is below
   ([the chunker changed](#from-031-the-chunker-changed-28-and-every-earlier-index-is-one-behind-it)).
6. **`ayl add` reads EPUB and PDF** as well as text and Markdown, and keeps a ledger of the books
   it indexed; an index from 0.3.1 gets its ledger filled from its rows on the first run
   ([Add your own books](add-your-own-books.md)).

## What an upgrade may change, and what each costs you

| What changed | What it costs | How you find out |
|---|---|---|
| **The chunker** (what a chunk *is*) | a full rebuild: every row is re-chunked and re-embedded | `_index_meta.chunker` differs from this code's — **warned** on every read, **refused** on the next write. Compared per table kind: the sentence packer for transcripts, the card chunker for cards, because they are two rules and a bump to one says nothing about the other |
| **The row schema** (what a row *holds*) | usually nothing: `ayl add` migrates the table in place, re-embedding no row | nothing to see. A *newer* schema than this code knows is warned and refused, which means you downgraded |
| **The embedding model or its width** | a full rebuild: a query vector from one model against document vectors from another is not a search | **fatal on read** — the CLI and the web UI refuse to start against it |
| **The chat database's schema** (the web UI's history) | nothing, usually: SQLite leaves an existing table alone, so an older `chat.db` keeps its columns | the web UI checks the columns it writes against the ones that are there at every start and **warns**, naming the missing ones; the file is stamped with a chat-schema version |

The three are enforced differently on purpose. A wrong embedder makes retrieval meaningless with
nothing to see, so nothing may read the index. A wrong chunker makes it *worse*, not meaningless —
the same text, cut differently, still retrieves and still quotes verbatim — so a read is allowed
and a write is not: one `ayl add` into such a table leaves two chunkers' rows in it with nothing
to tell them apart, and the only repair after that is rebuilding all of it. That is the whole
policy, in one line each: **warn on read, refuse on write** ([ADR-020](adr/README.md)).

## The index moved to `$AYL_HOME/index`

Three defaults moved out of the directory a command was typed in and into the reader's own
folder, `AYL_HOME` (`~/AskYourLibrary` unless set) — [ADR-026](adr/README.md#adr-026-ayl_home-is-the-home-of-everything-built-on-this-machine-the-index-the-scratchpads-the-chat-database-the-private-shelf):

| What | Old default | New default | Set this to keep it elsewhere |
|---|---|---|---|
| the index | `data/lancedb`, relative to the working directory | `$AYL_HOME/index` | `LIBRARY_DB_PATH` |
| the scratchpads of `ayl ask` | `.scratch`, relative to the working directory | `$AYL_HOME/scratch` | `ASK_SCRATCH_DIR` |
| the web chat's database and auth secret | the checkout's `.chainlit/` | `$AYL_HOME/ui/.chainlit/` | `AYL_CHAINLIT_DIR` |

The demo corpus's downloads and prepared texts go to `$AYL_HOME/demo/cache` when `ayl init
--demo` builds it, and that build writes nothing into the checkout; `scripts/ingest_demo_corpus.py`
run by hand still stages them in the checkout's `data/raw/` and `data/prepared/` unless given
`--cache-dir`.

**Nothing is moved, copied or deleted for you**, and nothing you already built stops answering.
The index a command opens, when no `--db` names one, is decided by three rules in this order, and
`ayl doctor` prints which one applied and why:

1. **`LIBRARY_DB_PATH` is set** — that path, exactly as written, always, with nothing said about it
   (from 0.6.0 it is refused inside a git work tree, like every other path of your books' text:
   [from 0.5.x to 0.6.0](#from-05x-to-060)). Check your `.env`: every `.env.example` before this one
   had the line `LIBRARY_DB_PATH=data/lancedb` in it, uncommented, so a `.env` copied from one (or
   written by `scripts/install-mac.sh`) keeps the index in the checkout through this rule, silently.
   Delete the line to take the new default — after the move below, if that is where your index is.
2. **It is unset, and the working directory holds `data/lancedb` with a `transcripts_<backend>`
   table in it** — that index is read where it is, and every process that uses it says so once, on
   stderr:

   ```
   note: reading the index at /…/ask-your-library/data/lancedb, the old default. The default is
   now /Users/…/AskYourLibrary/index ($AYL_HOME/index); the old place is read until 0.6.0, when
   it becomes an error. Nothing is moved for you. To move it: `ayl backup <dir>`, then `ayl
   restore <dir>/<timestamp> --db /Users/…/AskYourLibrary/index --chat-db
   /Users/…/AskYourLibrary/ui/.chainlit/chat.db`, then move data/lancedb out of this directory,
   and the checkout's .chainlit/chat.db (with its -wal/-shm) if there is one; or set
   LIBRARY_DB_PATH=/…/ask-your-library/data/lancedb to keep the index where it is.
   ```

   (one line on the terminal, wrapped here; a path in a command is shell-quoted when it holds a
   space or anything a shell would expand), and never when a command is only asked for its help or
   its version. That is the 0.5.x line. From 0.6.0 an index there inside a git work tree — which a
   checkout is — is refused instead, with the same move in the refusal and `AYL_ALLOW_WORK_TREE=1`
   in front of its backup. Outside one, or with that override, the notice is still printed, and its
   way to keep the index names the folder with `LIBRARY_DB_PATH` (inside a work tree followed by
   `AYL_ALLOW_WORK_TREE=1`), which keeps working once this rule is gone. **This rule is on its way
   out: until clause 2 is removed (#202) an index found there is read or refused as described here,
   and after that it is an error naming the same two commands.** The chat database has a rule of its
   own with the same sunset: when `AYL_CHAINLIT_DIR` is unset and the checkout the package runs from
   — not the working directory — has any `chat.db` file in its `.chainlit/`, the web chat reads that
   file where it is and says so once when it starts; its way to keep it names the folder with
   `AYL_CHAINLIT_DIR` in the same way.
3. **Otherwise** — `$AYL_HOME/index`, created by the first write.

`$AYL_HOME/index` is refused when `AYL_HOME` resolves inside a git work tree — the index holds the
full text of the books it was built from. From 0.6.0 so is the index whatever rule chose it, and so
are the scratchpads and the web chat's state; `AYL_ALLOW_WORK_TREE=1` is the one way to keep any of
them inside a checkout on purpose ([from 0.5.x to 0.6.0](#from-05x-to-060)).

**The move**, from the checkout, with the web chat stopped:

```bash
AYL_ALLOW_WORK_TREE=1 uv run ayl backup ~/ayl-backups   # the index rule 2 found, and the chat db
uv run ayl restore ~/ayl-backups/<timestamp> --db ~/AskYourLibrary/index \
    --chat-db ~/AskYourLibrary/ui/.chainlit/chat.db
uv run ayl doctor --db ~/AskYourLibrary/index      # the same books, the same stamps
mv data/lancedb ~/ayl-old-index                     # out of the working directory, so rule 2
mv .chainlit ~/ayl-old-chainlit                     # no longer applies; delete them when satisfied
uv run ayl doctor                                   # "index: …/AskYourLibrary/index — … the default"
```

A restore refuses an index already at `--db` — `~/AskYourLibrary/index` exists if a demo build has
run since you upgraded — and `--force` moves that one aside rather than deleting it
([Restore](#restore)). The web chat's login secret is not in a backup: the first start after the
move mints a new one, and you log in again. To keep everything where it is instead, set
`LIBRARY_DB_PATH` and `AYL_CHAINLIT_DIR` to the two old directories as absolute paths — and, since
both are inside the checkout, `AYL_ALLOW_WORK_TREE=1` from 0.6.0.

## From 0.3.1: the chunker changed (#28), and every earlier index is one behind it

This is the first chunker bump this project has shipped, so it is also the first time the policy
above does anything. **If you built an index before 2026-09-17, it was cut by `sentence-pack-1`
and this code chunks as `sentence-pack-2`.** What changed: transcript chunks are packed to 2,400
characters instead of 4,000, and a "sentence" with no punctuation in it — an hour of speech
transcribed as one run — is broken on whitespace instead of being carried whole. The reason is
that `observe` reads 2,500 characters of a retrieved passage, and 90% of the old chunks were
longer than that, so the retriever ranked text the model never saw
([ADR-025](adr/README.md), [known limits](known-limits.md)). Book cards are cut by a different
rule and are **not** affected: a cards table built by an earlier release stays valid and is not
re-chunked.

**What your index does until you rebuild it.** It answers, and retrieval and the quote check work
exactly as before, on the chunks the index already holds. What it says about them depends on its
stamp:

- **No chunker stamp — every index 0.3.1 built.** An absent stamp is not a mismatch
  (`index_meta.version_mismatch`): nothing warns, and the next `ayl add` is not refused. That write
  stamps the table `sentence-pack-2`, and the books it did not re-index keep their old, longer
  rows, which `ayl doctor` then reports as `CHUNK LENGTH` drift, exiting 1. Before any write,
  `ayl doctor`'s `chunks:` line shows which chunker you hold: a longest row above 2,640 characters
  is one this code cannot cut.
- **Stamped `sentence-pack-1`** (a build from `main` between #27 and #28, or an
  `ingest_demo_corpus.py --stage stamp-meta --chunker` claim): every read logs one warning line and the CLI and the web UI show a startup
  notice, and the next `ayl add` write refuses, because one append would leave two chunkers' rows
  in one table.

Either way, the rebuild below is what brings the index to the new chunks.

**Your own library, in order:**

```bash
uv run ayl backup ~/ayl-backups                     # 1. the copy that survives step 3
uv run ayl doctor                                   # 2. the stamps and chunk lengths; non-zero on a stamped mismatch
uv run ayl add ~/books --rebuild --backup ~/ayl-backups   # 3. re-chunk and re-embed
uv run ayl add ~/more-books                         # 4. every OTHER folder, plain
```

Step 3 takes its own backup first and then replaces every row, so step 1 is only belt-and-braces
if you are running the two back to back — but take it anyway if the index is the only copy of a
library you spent hours building. It re-embeds everything: budget roughly what the first build
took (about half an hour for the demo corpus on an M3 Pro, longer for a large library), and expect
**around 55% more rows** out of the same text.

**`--rebuild` goes once, whatever the number of folders.** It drops the whole transcripts table,
so it rebuilds the INDEX and not a folder — running it once per folder would leave only the folder
that ran last, each run dropping what the one before it wrote. After the rebuild there is no
mismatch left to refuse, so every other folder goes in with a plain `ayl add <folder>`, which
appends. A `--rebuild` that would drop another folder's books stops before it drops anything and
says exactly this, naming them; `--rebuild --force` goes ahead and reports every book it orphaned
(their ids are kept and their rows are not, so they go back to `requested` until you re-add their
folder).

**The demo corpus** has its own rebuild and does not go through `ayl add`. It lives in an index of
its own, `~/AskYourLibrary/demo/index`, and `ayl init` rebuilds it there: it sees a stamp that does
not name this chunker (or names none), calls the library unfinished, and runs the demo build the
way it first did. A demo corpus 0.3.1 built is in a clone's `data/lancedb`, the old default, and
while it is there `ayl init --demo` builds nothing beside it and prints the commands that move it
([above](#the-index-moved-to-ayl_homeindex)).

```bash
uv run ayl init --demo          # --demo --full for the whole corpus
```

The cards table is untouched by the bump, so the cards stage of `scripts/ingest_demo_corpus.py`
(`--stage cards`) is not part of this upgrade.

**If you do not want to rebuild yet**, nothing forces you: keep reading the index and postpone
adding books to it. What you must not do is silence the warning by re-stamping the table
(`ingest_demo_corpus.py --stage stamp-meta --chunker …`) — the stamp would then claim something the rows do not have,
which is worse than no stamp at all. Since #75 the command refuses that attempt itself: claiming the
version this code chunks at samples the rows first and refuses when they cannot have come from it.

### What the warning looks like

Once per table per process, in the log, and as a startup notice in the CLI and the web UI:

```
transcripts_ollama was built by chunker 'sentence-pack-1', this code chunks as
'sentence-pack-2'. The index still answers, from the chunks it already holds. The way out
is a rebuild, which replaces every row: `uv run ayl add <folder> --rebuild --backup <dir>`
takes a copy first, drops the table and re-indexes (`--rebuild --force` skips the copy).
For the demo library, `uv run ayl init --demo` (`--demo --full` for the whole corpus) rebuilds it
in its own index (ADR-028).
```

### What the refusal looks like

`ayl add` stops before it embeds or deletes anything, so a refused run leaves the index exactly as
it was:

```
refusing to write transcripts_ollama: transcripts_ollama was built by chunker
'sentence-pack-1', this code chunks as 'sentence-pack-2'. A write would leave one table
holding rows from two chunkers, and nothing afterwards can tell which rows came from
which — unlike a read, that cannot be undone except by rebuilding the whole table.
The way out is a rebuild, which replaces every row: `uv run ayl add <folder> --rebuild
--backup <dir>` ...
```

A plain `ayl add <folder>` would hit that same refusal — a rebuild is what gets past it,
and it is one command:

```bash
uv run ayl add ~/books --rebuild --backup ~/ayl-backups
```

It takes the backup **first** (a failed backup stops the rebuild), drops the transcripts
table, and indexes the folder from scratch. The `books` ledger is kept, so every book
keeps the id it was minted with — re-minting them would turn the whole library into new
books, which is the defect the ledger exists to prevent. Books the ledger holds that this
folder does **not** (another folder's, or the demo corpus's) lose their rows with the
table: they are put back to `requested` and named at the end of the run, so you know to
re-run `ayl add` over their folders too. `--rebuild --force` goes ahead without a backup.

### A cards table is rebuilt on its own

A cards table has its own chunker version (`card-sections-2` since #58, which gave a card built on
your own machine — `card_kind: local` — row keys of its own). A cards table stamped with an older one
reads with a warning, and the warning, the refusal and `--doctor` name the quick way out, which
rebuilds only the cards from the card files and leaves the full text alone:

```bash
LIBRARY_DB_PATH=~/AskYourLibrary/demo/index uv run scripts/ingest_demo_corpus.py --stage cards \
    --starter                    # the six-book demo library; without --starter, the whole corpus
LIBRARY_DB_PATH=~/ayl-tech uv run scripts/ingest_demo_corpus.py --stage cards \
    --cards-dir corpus-tech/cards --cards-dir "${AYL_HOME:-$HOME/AskYourLibrary}/cards/tech"
```

The first is the demo library, in its own index; the second is the engineer's shelf, with its own index.

### Checking before you upgrade

`--doctor` reads every stamp out, agreeing or not, and exits non-zero on a mismatch:

```bash
uv run ayl doctor
```

```
index /Users/…/AskYourLibrary/index
ledger: 33 book(s); index (transcripts_ollama, cards_ollama): 33 book key(s)
  stamp: transcripts_ollama: bge-m3 / 1024d, chunker sentence-pack-2, row schema 2, stamped 2026-09-17T05:12:44
  stamp: cards_ollama: bge-m3 / 1024d, chunker card-sections-2, row schema 1, stamped 2026-09-17T05:19:02
  chunks: transcripts_ollama: 11,342 row(s), median 2,287, p95 2,396, longest 2,400 characters (chunker sentence-pack-2 packs to 2,400 and cannot return more than 2,640)
  chunks: cards_ollama: 412 row(s), median 863, p95 1,704, longest 1,988 characters
  no drift: every indexed book has its rows, and every row its book
```

The `chunks:` line is the stamp checked against the rows under it rather than taken on trust
(#75). The ceiling it names is the sentence packer's own arithmetic — the longest chunk it can
return, plus one overlap of slack — and a table holding rows above it is reported as drift and
exits non-zero, because a chunker name that does not describe the rows is the one thing the stamp
exists to prevent:

```
  CHUNK LENGTH        transcripts_ollama holds 6,551 of its 7,285 rows longer than chunker
  'sentence-pack-2' can return — it packs to 2,400 characters and cannot return more than 2,640
  (2,400 plus one 240-character overlap), and the longest here is 10,778. These rows are not
  what that chunker produces. The way out is a rebuild, which replaces every row: …
```

The cards table has no such line: a "## section" with no bullet inside it cannot be split, so a
card chunk is as long as its section and there is no ceiling to check it against. Its distribution
is still printed.

A table stamped with **no chunker** is not a mismatch and never warns. That is every index built
before the stamp gained the chunker (by 0.3.1 or earlier), and it means "nobody recorded which chunker made these rows" — not "they disagree".
The ledger writes `legacy` for the same absence. If you know which chunker built such an index,
you can say so once and get the checks from then on:

```bash
uv run scripts/ingest_demo_corpus.py --stage stamp-meta --chunker current
```

`--chunker current` claims the version this code chunks at, and that claim is **sampled before it
is written**: the stamp is refused if the longest row is above the ceiling named above, or if a
book holds fewer rows than its prepared text needs chunks. Both bounds are ones a run of this
chunker cannot cross, so an honest index is never refused — the ceiling sits a whole overlap above
the longest chunk the packer can return, and the row floor divides, per chapter, the characters the
packer actually places into chunks (the whitespace between two sentences is in the file and in no
chunk) by the 2,400 that no chunk carries more than. The refusal prints both numbers, names the
books that are short, and writes nothing: neither table is stamped if either one fails.

Naming an **older** version — `--chunker sentence-pack-1` — is an assertion about the past that
nothing here can check, so it is believed as-is; that is the way through for an operator who
really means the old one. Either way it is an assertion, like the embedding model the same command
stamps. Leave it off if you are not sure.

## Backup

```bash
uv run ayl backup ~/ayl-backups
```

writes `~/ayl-backups/<timestamp>/` holding

- `lancedb/` — the whole index directory: every table, the `books` ledger, the `_index_meta`
  stamps and the BM25 index;
- `chat.db` — the web UI's history, from `AYL_CHAINLIT_DIR`, else `$AYL_HOME/ui/.chainlit/` (or
  a checkout's `.chainlit/` that still holds one, until 0.6.0), or wherever `--chat-db` names. Taken through SQLite's own backup, so it is **one consistent snapshot in one
  file** rather than a main file copied beside somebody else's write-ahead log. Absent if you never
  started the web UI, and the report says so; a file SQLite cannot open is reported and the index
  is still backed up without it;
- `MANIFEST.json` — what was copied, the `_index_meta` rows, the row count per table, the number
  of ledger rows, the version of the code that took it, and a sha256 of every file plus one
  digest over the whole set.

**When a copy is safe.** This is the part a plain `cp -r` cannot give you, and it is the reason
the command exists rather than a line in the README:

1. **No ingest is running.** Both write paths (`ayl add`, the demo corpus's ingest stages) hold an
   **`flock`** for the length of a run, on a file **beside** the index directory and named after it
   (`.ayl-ingest-<name>.lock`); `--backup` and `--restore` take the same lock. Beside rather than
   inside, because a restore publishes by renaming the directory and a lock living in it would
   travel with the rename; keyed by the resolved path, so two spellings of one index are one lock.
   A backup started while an ingest is writing is refused, naming the command and pid that holds
   it; an ingest started while a backup or restore is under way is refused the same way.

   The lock is held by the operating system, not by the file's existence, and **there is nothing
   to clear**: the kernel releases it when the holding process ends, however it ends — including a
   crash, a `kill -9` or a power cut. The file is never deleted (it is only what the lock is held
   on) and the line inside it, naming the pid and the command, exists so a refusal can say who is
   holding it; nothing is decided from that line. On a network share `flock` means whatever the
   share implements, and a refusal that names another machine says so rather than promising
   something this code cannot.
2. **No staged rebuild is half-finished.** LanceDB has no rename, so replacing a table goes
   through a staging copy, and there is a moment with the live table dropped and the staged one
   not yet promoted. A copy taken there restores to an index with a table missing. `--backup`
   finishes or discards any such rebuild before it copies, and the manifest records that it did;
   since 0.5.1 it discards a staging copy only beside a live table that opens, and stops,
   dropping nothing, when neither opens (ADR-031).
3. **Nothing rotted since.** `--restore` recomputes every digest before it touches anything.

And the restore itself is staged: the verified copy is built **beside** the target and only a
complete one is swapped in, by rename. A failure while copying leaves the index that is there
exactly as it was; a failure in the swap puts the moved-aside index back. The chat database is
restored the same way — snapshotted to a file beside the live one and renamed over it — so a
failure there cannot leave you with no history at all.

A **symlink inside the index** is refused, at backup and at restore: a copy follows links while the
manifest's digests skip them, so a linked file would be in the backup and in no digest, and one
pointing outside the index would pull whatever it names into the copy. LanceDB writes none. The
index path itself may of course be a link — that is the case above.

A destination **inside** the index directory is refused: that is a copy of a directory into itself.
So is a destination inside a git work tree (from 0.6.0, unless `AYL_ALLOW_WORK_TREE=1`): a backup is
the index, your books' text, and one `git add` would commit it. A restore checks its two targets the
same way — the index at `--db` and the chat database — before anything is moved. A failure part-way
through removes the half-written directory rather than leaving something shaped like a backup with
no manifest to say what it is missing.

What is **not** backed up: the scratchpads, `$AYL_HOME/scratch/` (the passages as the model saw
them, written per run and not cleaned) and `.env` (a backup of secrets is a second place to lose them from).

## The chat database

The web UI's history has the same two things the index has, for the same reason. The web chat
creates its tables with `CREATE TABLE IF NOT EXISTS`, which by design does nothing to a table
that is already there — so a `chat.db` written by an older release keeps its old columns, looks healthy,
and fails on the first insert naming a column it does not have, in the middle of somebody's
question. At every start the UI now compares the columns its schema declares against the columns
that are actually there and warns, naming them:

```
…/.chainlit/chat.db: the table 'steps' has no column(s) command, defaultOpen, which this
version writes. SQLite leaves an existing table alone, so an older chat database keeps its
old shape and fails on the first insert that names one of them. Move the file aside and let
the UI create a new one (the conversation history in it is lost — back it up first with
`uv run ayl backup <dir>`), or add the column(s) by hand.
```

A warning and not a refusal: the UI works for everything that does not touch the missing column,
and the remedy throws away every past conversation, so it is the reader's decision. The file also
carries a `ayl_schema` row with the chat-schema version, so a database written by a **newer**
release is recognisable as one rather than discovered column by column.

## Restore

```bash
uv run ayl restore ~/ayl-backups/20260917-051244           # no index there yet
uv run ayl restore ~/ayl-backups/20260917-051244 --force   # over an index
```

The backup is verified against its manifest first, every time. Three things are refused, and
`--force` overrides exactly one of them:

- a backup that no longer matches its manifest — **nothing is touched**, and no flag makes
  overwriting a working index with a corrupt copy safe;
- an index already at `--db` — this is what `--force` is for, and it covers the **chat database**
  too: without it a `chat.db` already at the target is left alone and the report says so, with it
  that file is replaced as well;
- an ingest in flight on the index being replaced.

The index that `--force` replaces is **moved aside, not deleted**: it stays as
`<index>.replaced-<timestamp>` and the report names it. Delete it yourself once you are satisfied.
The chat database is restored only when the target is absent or `--force` is given, and it is
restored owner-readable only, as the web UI keeps it.

If `--db` is a **symlink** — `data/lancedb` is one in this project's own dev checkout — the link is
followed: the real directory is what is moved aside and what the backup is written into, and the
link goes on pointing at it. Renaming the link instead would leave the real index where it was and
put the restored one on whichever volume the link lives on.

Then check what you have:

```bash
uv run ayl doctor
```

## The procedure, end to end

```bash
# 1. before pulling: know what you have, and keep it
uv run ayl doctor
uv run ayl backup ~/ayl-backups

# 2. upgrade: from a clone, or as a tool (the tag of the release you want)
git pull && uv sync
uv tool install --force git+https://github.com/ievgen-borysenko/ask-your-library@v0.5.2

# 3. what does the new code think of the old index?
uv run ayl doctor

# 4a. no mismatch: nothing to do. A newer ROW SCHEMA is migrated in place by the next run:
uv run ayl add ~/books

# 4b. a chunker or embedder mismatch: rebuild, which discards every row it replaces
uv run ayl add ~/books                                       # refused, and it names --rebuild
uv run ayl add ~/books --rebuild --backup ~/ayl-backups      # copy, drop, re-index
# for the demo library, in its own index, a full rebuild is the repair (it replaces every row):
uv run ayl init --demo                                      # --demo --full for the whole corpus

# 5. only now, and only if step 4b succeeded, is the index what the stamp would claim
uv run ayl doctor

# 6. if the rebuild goes wrong, the backup is the way back
uv run ayl restore ~/ayl-backups/<timestamp> --force
```

Run steps 4b and 5 from a **script** rather than pasting them into a terminal, so that a failing
line ends the run instead of the next line going ahead on top of it:

```bash
#!/usr/bin/env bash
set -euo pipefail                  # any failing line ends the run

uv run ayl init --demo
uv run ayl doctor
```

**A failed ingest stops the chain: never stamp after one.** `ayl init --demo` exits non-zero
when the demo build stops, and the build (`scripts/ingest_demo_corpus.py`) exits non-zero when it
has nothing to ingest — a missing prepared folder is the ordinary case, and it names the directory
it looked in — so the `set -euo pipefail` above is what keeps the rest of the script from
running. #75 is what its absence costs: the ingest skipped all 35 books and exited
1, the next line stamped the chunker anyway onto the rows the old one had left, `--doctor` said
"no drift", and an hour of measurement ran on an index that claimed one chunker and held another.
The stamp now samples the rows and would refuse that write — but a chain that runs on after a
failure is the defect, and the refusal is the second line of defence, not the first.

Do not reach for `|| exit 1` when you are pasting the lines into a terminal instead: in an
interactive shell that closes the window. The script above is the version that stops safely.

## See also

- [`docs/add-your-own-books.md`](add-your-own-books.md) — `ayl add` itself, the ledger, `--prune`
- [`docs/known-limits.md`](known-limits.md) — what a rebuild costs, and what the lock does not cover
- [`docs/adr/README.md`](adr/README.md) — ADR-020 (what is stamped and how it is enforced),
  ADR-024 (the ledger and the row schema)
