# Quick start

The short version is on the [README](../README.md); this page is the same thing step by step,
what each step does, and every command the project ships.

## Install

Requirements: [uv](https://docs.astral.sh/uv/) (it provides Python itself: 3.11.5 or newer, and
for a clone's locked environment 3.11.5 to 3.14, the newest series its wheels cover; the web chat
runs on 3.11.5 to 3.13) and [Ollama](https://ollama.com), installed and running — Ollama runs the embeddings in both modes
and, in the default configuration, the answering model too. No account and no API key: see
[Fully local, no account](configuration.md#fully-local-no-account).

```bash
uv tool install git+https://github.com/ievgen-borysenko/ask-your-library@v0.5.2
uv tool update-shell                     # once, only if `ayl` is not found; then open a new terminal
ayl --version                            # ayl 0.5.2
```

`uv tool install` puts `ayl` (and the two older names, `ask-library` and `ayl-add`) in uv's tool
directory, in an environment of its own; `uv tool update-shell` adds that directory to your
shell's `PATH` when it is not there yet. To move to a later release, run the same install with
its tag and `--force`. The web chat is the `ui` extra, added by installing again with it, on
Python 3.13, because Chainlit, which it is built on, does not run on 3.14:

```bash
uv tool install --force --python 3.13 'ask-your-library[ui] @ git+https://github.com/ievgen-borysenko/ask-your-library@v0.5.2'
```

`ayl ui` without the extra, or on a Python the web chat does not run on, prints the line to type.
**From a clone** — for the demo library, the evals, the tests or a change of your own — every
`ayl` command on this page is typed after `uv run`, and the web chat is
`uv run --python 3.13 --extra ui ayl ui`:

```bash
git clone https://github.com/ievgen-borysenko/ask-your-library.git && cd ask-your-library
uv sync                                  # the locked environment
uv run ayl init --dry-run
```

`uv sync` builds on the first interpreter uv finds that meets `requires-python`. Where that one is
newer than 3.14 (Homebrew's 3.15, say), the locked wheels do not cover it and `uv sync` turns into
source builds that need a Rust toolchain; on 3.14 everything but the web chat runs, and `ayl ui`
refuses to start. `uv sync --python 3.13` builds on a series the wheels cover; the web chat's
command above names 3.13 itself, so it runs whichever one was synced.

## The first run: `ayl init`

```bash
ayl init --dry-run                       # every step, printed; nothing is pulled, written or built
ayl init                                 # check Ollama, pull the models, write the configuration
ayl add ~/books                          # your own .txt / .md / .epub / .pdf books, into your index
ayl ask "How many books do I have?"      # a catalogue question: seconds
ayl ask "..."                            # a research one: 1-4 minutes locally, longest the first time
```

`ayl init` runs five steps, and each one is skipped when it is already done, so a second run
changes nothing and says so:

1. **Model server** — asks Ollama's `/api/tags` whether it answers and what it has pulled. When
   nothing answers it stops with exit status 5 and the remedy (install, start, or set
   `OLLAMA_URL`).
2. **Mode** — `--mode local` (the default: Ollama answers and embeds, no key) or `--mode hosted`
   (OpenRouter answers, the embeddings stay local, and you set `OPENROUTER_API_KEY` yourself;
   `ayl init` never takes a key). A configuration that already chooses the mode — a `.env` that
   sets `LLM_BACKEND` or `EMBED_BACKEND`, or an existing `config.env` — decides instead and is
   never rewritten. In the local mode an exported `LLM_BACKEND` or `EMBED_BACKEND` that is not
   `ollama` is refused (exit 2) before anything changes, because an exported variable would win
   over the file; in the hosted mode, as in the installer's hosted run, the export decides and
   step 2 names it. A value of either that is not `ollama` or `openrouter` is refused in every mode,
   wherever it came from — and `install-mac.sh` refuses all of these before it installs anything.
   The local mode is held to what it promises, the rule `install-mac.sh` applies: an `OLLAMA_URL`
   that is not this machine, a tracing flag that uploads, or a `LANGCHAIN_API_KEY` that would turn
   tracing on is refused (exit 2), each named with where its value came from.
3. **Models** — pulls what that mode needs and Ollama does not have (by default `qwen2.5:14b`,
   9.0 GB, and `bge-m3`; the names come from `OLLAMA_LLM_MODEL` / `OLLAMA_EMBED_MODEL`), with the
   progress streamed. An interrupted pull resumes on the next run.
4. **Configuration** — writes `~/AskYourLibrary/config.env` (`$AYL_HOME/config.env`, readable by
   you only), unless that file already exists or the project's `.env` already sets
   `LLM_BACKEND` or `EMBED_BACKEND`; a `.env` that sets neither does not stop it. It is read
   beneath exported variables and the project's `.env` ([configuration](configuration.md)).
5. **Libraries** — names your index (`~/AskYourLibrary/index`) and what `ayl add` puts in it. An
   index or chat history an earlier version kept in the clone is reported with the commands that
   move it ([upgrading](upgrading.md#the-index-moved-to-ayl_homeindex)); nothing is moved for you,
   and no second index is built beside it.

Then it runs `ayl doctor` and prints the next commands, in the form this install types them (bare
`ayl` from a tool install, `uv run ayl` from a clone): a catalogue question first, which code
answers from the index in seconds, then a research one. On the local model a research answer usually
takes 1-4 minutes, longest the first time while the model loads, and both `ayl init` and `ayl ask`
say so before you wait.
Before the first `ayl add` that doctor says the index is empty and names `ayl add`; that is the
state a first run leaves, not a fault, and the status it exits with is still 3. `--dry-run` ends on
the status the real run would, wherever that can be told without a request (a refused folder, a demo
that would not be built, an index or ledger the doctor would fail), and names what it did not check.
`--yes` asks nothing; `ayl init --print-env-resolution` prints where each setting that decides where
your data goes comes from.

**The demo library — from a clone.** `ayl init` asks once whether to build it — on a terminal, and no is the
default — or `--demo` builds it and `--no-demo` skips the question. It is six public-domain
classics (`starter: true` in `corpus/manifest.yaml`, chosen to reach every path a first question
takes) built in a few minutes into `~/AskYourLibrary/demo/index`, **apart from your own index**, so
your library never starts mixed with the classics. It is built only while every URL-valued setting
(`OLLAMA_URL`, `OPENROUTER_BASE_URL`, a trace endpoint) is a plain `scheme://host[:port]` with no
`@` and a path of nothing, `/`, `/v1` or `/api/v1` (a trailing `/` allowed): anything else — a
`user:password@`, a query, a fragment, any other path — could carry a credential, and the build's
error output could print it (issue #107), so `ayl init --demo` refuses that step (exit 2, after
steps 1–4), and `install-mac.sh --yes` refuses before installing anything; move it out of the URL
first. `--demo --full` builds the whole demo corpus
(33 books and two canaries, about 30 minutes). Ask it by naming it:

```bash
uv run ayl init --demo
LIBRARY_DB_PATH=~/AskYourLibrary/demo/index uv run ayl ask "What does Marcus Aurelius say about anger?"
LIBRARY_DB_PATH=~/AskYourLibrary/demo/index uv run ayl books
```

The demo library is built by [`scripts/ingest_demo_corpus.py`](../scripts/ingest_demo_corpus.py)
(`--starter` for the subset), which ships with the clone and not with the package, so
`ayl init --demo` needs a clone; from a tool install it refuses that step, says why, and steps 1–4
still run. It downloads the checksum-pinned texts from gutenberg.org — the
two LibriVox books are not fetched, their transcripts being committed — and stages and caches
them in `~/AskYourLibrary/demo/cache` (it runs `ingest_demo_corpus.py --cache-dir` with that
folder, and such a run writes nothing into the clone), so the build is safe to interrupt: running
`ayl init` with `--demo` again resumes it. Run directly, `ingest_demo_corpus.py` caches in the
clone's `data/` as it always did unless given that option. Run by hand, it writes whatever
`LIBRARY_DB_PATH` names, so name the demo library; run bare, it would aim at your own index, and it
refuses one that holds books `ayl add` indexed. What `ayl init --demo` runs is:

```bash
LIBRARY_DB_PATH=~/AskYourLibrary/demo/index uv run scripts/ingest_demo_corpus.py \
    --starter --cache-dir ~/AskYourLibrary/demo/cache     # without --starter: --demo --full
```

It takes `--stage prepare-text|prepare-audio|prepare-canaries|ingest|cards` for one stage,
`--book <substring>` to re-ingest a single book in place, and `--no-verify` to skip the checksum
pins; running the transcription itself (`--retranscribe`) needs macOS with MLX Whisper.

To answer on a hosted model instead, run `ayl init --mode hosted` and set `OPENROUTER_API_KEY` in
the `config.env` it writes; the embeddings stay on Ollama. That path costs money per question ([Cost](cost.md)); the local one
does not, and quotes less reliably — the default `qwen2.5:14b` left 1 unattributed and 2 broken
quotes among the 61 checked by code on the run of 2026-09-10
([`eval-results/2026-09-10-local-models.md`](eval-results/2026-09-10-local-models.md)). Single run,
nobody graded the answers, and no hosted run is paired with it; the qualified comparison is in
[Known limits](known-limits.md).

Your index is `~/AskYourLibrary/index` — `$AYL_HOME/index`, outside the clone — and
`LIBRARY_DB_PATH` puts it anywhere else ([configuration](configuration.md)); an index an earlier
version built in the clone's `data/lancedb` is read where it is until 0.6.0
([upgrading](upgrading.md#the-index-moved-to-ayl_homeindex)). Adding books is
[Add your own books](add-your-own-books.md); `ayl doctor` reports whether the index and its book
ledger agree.

## From a clone on a Mac, one script does the installs too

Run from the root of a clone:

```bash
bash scripts/install-mac.sh --dry-run    # the plan, printed; nothing is changed
bash scripts/install-mac.sh              # mostly download time
```

[`scripts/install-mac.sh`](../scripts/install-mac.sh) installs `uv` and Ollama through Homebrew
(whose own install command it prints and never runs for you), starts Ollama for this session
only (`brew services run`, which registers no login item — the one-liner that makes it permanent
is printed at the end), pulls the two models, syncs the locked environment on Python 3.11.5 to 3.13
(an interpreter uv already has in that range, else 3.13, which uv installs), writes the fully local
`.env`, hands the demo library to `ayl init` (which asks its one question), and finishes on the
preflight the CLI runs before every question. An exported `UV_PYTHON` decides instead of that
range, but a uv pin does not: with a `.python-version` in the clone or uv's global one (both
written by `uv python pin`), the first `uv run` after the sync rebuilds the environment on the
pinned interpreter, which for a pin to 3.14 is one the web chat does not run on. Remove the pin
before running the script, or export `UV_PYTHON=3.13` and keep it exported (in your shell profile,
say): a later `uv run` without it rebuilds the environment on the pinned interpreter again.
`install-mac.sh` also takes `--no-demo`,
`--hosted` (the OpenRouter answering model, which needs a key you set yourself), `--yes` (build
the demo library without asking) and `--help`; its `--print-env-resolution` prints how the
installer resolved every setting that decides where your data goes, with values whose names look
like credentials shown as `<set, N chars>`. It never runs `sudo`. What reaches the network is the package fetches through
`brew`, `uv` and `ollama` and, if you say yes to the demo library, the checksum-pinned texts above.

## Ask a question, run the UI, run the evals

Every command below reads your index; put `LIBRARY_DB_PATH=~/AskYourLibrary/demo/index` in front
of one to aim it at the demo library instead. Installed as a tool, type them as shown; from a
clone, after `uv run` (`uv run --python 3.13 --extra ui ayl ui` for the web chat).

```bash
ayl ask "Which book in my library is about a shipwreck?"
ayl ask                                  # interactive chat with conversation memory
ayl ask --verbose "..."                  # plus every evidence item with the passage it was checked against
ayl books                                # what the index holds, listed by code: no model call, $0
ayl doctor                               # the environment and the index, both halves, nothing written

# web UI (Chainlit, same core as the CLI; the `ui` extra), bound to loopback; throwaway local
# demo, admin / change-me
AYL_ALLOW_DEFAULT_LOGIN=1 ayl ui
# with a real password (the UI refuses to start on the placeholder one):
CHAINLIT_USERNAME=... CHAINLIT_PASSWORD=... ayl ui
```

The evals and the tests need a clone:

```bash
uv run eval/run_retrieval_eval.py        # no LLM calls, free
uv run eval/run_agent_eval.py            # full agentic loop over the golden set
uv run eval/injection_canary.py          # one LLM call (the last stage; free on the local backend)
uv run --extra ui eval/injection_canary.py --no-live  # all available stages, no LLM call, free
uv run eval/scope_canary.py --live       # out-of-scope requests + the in-scope controls, on the configured model
uv run eval/scope_canary.py --no-live    # the same set on the scripted backend: mechanics, no LLM call, free
uv run --group dev pytest -q             # unit tests, the compiled graph end to end with a scripted model, golden-set/manifest guard
uv run playwright install chromium      # once: the browser tests/ui drives (not a Python package)
uv run --group dev --extra ui pytest -q tests/ui  # the web UI's release walkthrough in a browser,
                                        # desktop and phone, against a scripted backend (no model, no index)
```

`ayl --help` lists the commands and `ayl <command> --help` prints what one of them accepts;
`ayl add`, `ayl backup`, `ayl restore` and `ayl doctor` take the flags of
[Add your own books](add-your-own-books.md) and [Upgrading](upgrading.md). The two names `ayl`
replaced — `ask-library` and `ayl-add` — are still installed and still run the same code; each
prints one deprecation line and is removed at `0.6.0`.
