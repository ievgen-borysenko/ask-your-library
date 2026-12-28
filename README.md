# Ask Your Library

[![ci](https://github.com/ievgen-borysenko/ask-your-library/actions/workflows/ci.yml/badge.svg)](https://github.com/ievgen-borysenko/ask-your-library/actions/workflows/ci.yml) [![security](https://github.com/ievgen-borysenko/ask-your-library/actions/workflows/security.yml/badge.svg)](https://github.com/ievgen-borysenko/ask-your-library/actions/workflows/security.yml) [![licence: Apache-2.0](https://img.shields.io/badge/licence-Apache--2.0-blue.svg)](LICENSE)

Answers questions across all the books you own, and tells you which book and chapter the answer
comes from.

- You remember the idea, not the book.
- The agent finds the passage in the books you own and quotes it verbatim — checked by code, not
  by another model.
- When the question is ambiguous it asks back, and when your books do not cover it, it says so
  instead of inventing.

## See it work

![The CLI naming Robinson Crusoe from a half-remembered description, over the demo corpus with a local model](docs/img/ask-library-demo.gif)

*"I remember a book in which a man happened to end up on an island and came across cannibals.
What is the name of the book, and why did that happen?" — the default local model (qwen2.5:14b) on
the demo corpus, no API key. 147.7 s by the CLI's own metrics line in the last frame — a cold first
ask, the same band as the 160.8 s a different first question takes from a clean clone
([`docs/eval-results/2026-09-10-first-question-local.md`](docs/eval-results/2026-09-10-first-question-local.md)).
Recorded on 2026-09-10 and first shipped in `v0.2.1`, so it types `uv run ask-library`, the older
name of `ayl ask` (still installed, deprecated), and its one citation, "Plot", is a heading of the
book's card rather than a chapter. The badge and the evidence labels have changed since 16.09: a
quote matched only inside a book card is still retrieved, still checked and still counted, but it
is counted separately and no longer as a traced quote from the book's text. The counts in these
frames are
not the counts a run shows today.*

![The web UI answering what d'Artagnan said before fighting three men at once: the answer, the quote-provenance badge, and one evidence passage opened under it](docs/img/ask-library-ui.gif)

*"What exactly did Dartangnan say before the fight with not 1 but 3 people? And why?" — the same
library in the web UI, this run on a hosted model (`LLM_BACKEND=openrouter` with Sonnet 4.6, which
is not the default and is what the $0.0724 on its metrics line paid for): the verified-quotes
badge, and the evidence passage under it. Recorded on 2026-09-10, before 16.09 — the badge counts
book-card matches
apart from traced book-text quotes now (they are still checked, and still counted), the evidence
passages say which kind they are, the watermark under the composer is different, and the first
frame is the login page rather than the chat, with the field labelled Email address where 0.5.2
says Username. Both GIFs are due a re-record
([`docs/backlog.md`](docs/backlog.md)).*

## One question, end to end

```mermaid
flowchart TB
    Q(["I remember a book about a man alone on an island…"]):::human
    Q --> P["plan: ask for 2–4 English queries"]:::ai
    P --> A["hybrid search over the books you own<br/>vectors + BM25, fused"]:::code
    A --> O["observe: distill candidate quotes, each pinned to the passage<br/>it came from — then code checks every quote against that passage:<br/>kept, re-pinned to the passage that holds it, or dropped"]:::ai
    O --> R{"enough?"}:::ai
    R -->|"no, steps left"| A
    R -->|"fits several books"| C["ask back: Robinson Crusoe or Gulliver's Travels?"]:::human
    C --> P
    R -->|"yes, or the budget is spent"| S["answer with [book, chapter] citations,<br/>or 'your books do not cover this'"]:::ai
    S --> V["validate: plain code, no model<br/>confirmed / unattributed / card-only / broken"]:::code
    V --> OUT(["answer + provenance badge"]):::code
    classDef code fill:#dbeafe,stroke:#1d4ed8,color:#000
    classDef ai fill:#fed7aa,stroke:#c2410c,color:#000
    classDef human fill:#bbf7d0,stroke:#15803d,color:#000
```

Blue = no answering-model call · orange = a call to the answering model you configure · green =
human in the loop. Search is blue because the search step itself calls no answering model: it is
plain code apart from embedding your query, which the default runs on your own machine. The
passages it finds do reach the answering model, one step later, at `observe`. Nothing is verbatim
until code says so, and code says so **before the answer is written**: the same check runs at
`observe`, where a quote that is in no retrieved passage is dropped instead of becoming evidence, and
again at `validate`, which reports what the gate let through.

**A book card is not the book, and `validate` has four outcomes because of it.** Some of what a
search returns is a *book card*: a per-book summary written by one model call when the index was
built. A quote found verbatim only inside a card is verbatim in a model's words, so it is
**card-only** — still retrieved, still checked, counted and shown, and never counted as traced to
the book. **Confirmed**, **unattributed** and **broken** are about the books' own text alone, and
the count under the badge is out of that text, not out of everything checked. The rest of the control flow, including
the catalogue path and the deterministic gate behind the ask-back, is in
[`docs/architecture.md`](docs/architecture.md).

## Quick start

You need [uv](https://docs.astral.sh/uv/) and [Ollama](https://ollama.com), installed and
running: Ollama embeds your books in both modes and, in the default local mode, also answers, with
no account and no key. The hosted mode answers on [OpenRouter](https://openrouter.ai) instead and
needs its key. Then one command installs `ayl`:

```bash
uv tool install git+https://github.com/ievgen-borysenko/ask-your-library@v0.5.2
uv tool update-shell                     # once, only if `ayl` is not found; then open a new terminal
ayl init --dry-run                       # the plan, printed; nothing is changed
ayl init                                 # the models (mostly download time) and the configuration
ayl add ~/books                          # your own .txt / .md / .epub / .pdf books
ayl ask "How many books do I have?"      # a catalogue question: seconds
ayl ask "..."                            # a research one: 1-4 minutes locally, longest the first time
```

`ayl init` checks that Ollama answers, pulls the two models the configuration names, writes
`~/AskYourLibrary/config.env` (unless that file, or a `.env` that sets `LLM_BACKEND` or
`EMBED_BACKEND`, already chooses the mode), and says where your books go; run it again and it
changes nothing. For the hosted mode, `ayl init --mode hosted`, then set `OPENROUTER_API_KEY` in
the `config.env` it wrote; that mode is billed per question ([`docs/cost.md`](docs/cost.md)).

The web chat is an extra, so a tool install adds it by installing again with it, on Python 3.13:
Chainlit, which it is built on, does not run on 3.14.

```bash
uv tool install --force --python 3.13 'ask-your-library[ui] @ git+https://github.com/ievgen-borysenko/ask-your-library@v0.5.2'
AYL_ALLOW_DEFAULT_LOGIN=1 ayl ui         # on 127.0.0.1; login admin / change-me, a throwaway demo
```

No account, no API key, nothing to pay in the default mode: the answering model and the
embeddings both run on your own machine through Ollama, and the cost line under the answer reads
$0.0000. A hosted answering model is the only thing here that needs a key.

`ayl` is the one command: `ayl init` the first run, `ayl ask` a question, `ayl add` a folder of your own books, `ayl books`
for what the index holds, `ayl doctor` for whether this machine is ready, `ayl backup` /
`ayl restore` for a verified copy, `ayl ui` for the web chat. `ayl --help` lists them, and
`ayl <command> --help` prints what that command accepts. The two names it replaced,
`ask-library` and `ayl-add`, still run the same code under a deprecation notice and are removed
at `0.6.0`.

What this machine builds for you — your index, the demo library if you asked for it, the
configuration `ayl init` writes, the scratchpads, the web chat's history — lives in
`~/AskYourLibrary` (`AYL_HOME`) by default, rather than in the directory a command is typed in (a
relative `LIBRARY_DB_PATH` you set is still read against that directory). An index an earlier
version built in a clone's `data/lancedb` is still read there, with a notice, when a command runs
in the directory that holds it, until `0.6.0`; [upgrading](docs/upgrading.md#the-index-moved-to-ayl_homeindex) has the two
commands that move it.

### From a clone

For contributors, for the demo library, and for the evals, which ship with the repository and not
with the package. Every `ayl` command above is the same here, typed after `uv run`:

```bash
git clone https://github.com/ievgen-borysenko/ask-your-library.git && cd ask-your-library
uv sync
uv run ayl init --dry-run                # the plan, printed; nothing is changed
uv run ayl init
uv run ayl add ~/books
uv run ayl ask "How many books do I have?"
uv run ayl ask "..."
AYL_ALLOW_DEFAULT_LOGIN=1 uv run --python 3.13 --extra ui ayl ui  # on 127.0.0.1; login admin / change-me, a throwaway demo
```

On a Mac, `bash scripts/install-mac.sh` (with `--dry-run` to read it first) does the installs too:
it installs uv and Ollama through Homebrew, starts Ollama for the session, pulls the models, syncs
the locked environment with the web chat's extra on Python 3.11.5 to 3.13 (the series the web chat
runs on; uv installs 3.13 when it has none of them), writes a `.env` in the clone (fully local
unless `--hosted`), then runs `ayl init`.

**The demo library is opt-in, kept apart from yours, and built from a clone.** `uv run ayl init
--demo` builds six public-domain classics in a few minutes (`--demo --full`: the whole corpus of
33 books, about 30 minutes) into `~/AskYourLibrary/demo/index`, never into your own index; the
corpus and the script that builds it are in the repository, so a tool install refuses `--demo`
and says so. Ask it by naming it:

```bash
LIBRARY_DB_PATH=~/AskYourLibrary/demo/index uv run ayl ask "What does Marcus Aurelius say about anger?"
```

**Local is slower, and it quotes less reliably: both halves are the trade.** The quoting half is
under [Privacy and cost](#privacy-and-cost) below and in
[`docs/known-limits.md`](docs/known-limits.md). On a Mac the default `qwen2.5:14b` answers a catalogue
question ("how many books do I have?") in 1 to 12 s and a research one in 61 to 217 s (83 to 217 s
over the research set; the catalogue set's four research controls widen it to 61 s), at $0; the
hosted `claude-sonnet-4.6` (the hosted default until 18.09) takes 1 to 2 s and 8 to 61 s — a mean of 27 to 28 s over the eleven
research questions of the core eval set — for about $0.002 and $0.05 respectively. The hosted
default since 18.09, DeepSeek V4 Flash with thinking off, averaged 22.3 to 31.9 s per core
question over its three core runs of 18.09
([`docs/eval-results/2026-09-18-hosted-models.md`](docs/eval-results/2026-09-18-hosted-models.md),
[`docs/eval-results/2026-09-19-hosted-default-quality.md`](docs/eval-results/2026-09-19-hosted-default-quality.md)).
Free costs time.
Every figure here is a measured single run, over the rows of that one kind of question, and
[`docs/cost.md`](docs/cost.md) names which run and which rows each one comes from.

**On every system the commands above are the whole install** once uv and Ollama are there;
[`docs/quick-start.md`](docs/quick-start.md) has each step by hand as well, with your own books,
the web UI and the eval commands.

## How it works

- Offline, on your machine: books become chapters from their own headings and chunks packed from
  whole sentences, then bge-m3 embeddings — local Ollama by default — in a LanceDB index that is
  searched both ways, vectors and BM25, fused with Reciprocal Rank Fusion.
- Only `observe` sees retrieved text, sanitized and cut to a budget; the loop sees distilled evidence.
- A 4-step budget, a CRAG-style stop after 2 dry steps (a step whose every quote the gate dropped
  counts as dry from the second such step in a row, `MAX_DROPPED_STREAK`; so does a step that
  only repeats quotes the run already holds), no search run twice in one question, drill-down,
  one clarify interrupt per run.
- Catalogue questions skip retrieval; the count is the length of the list read from the tables (ADR-016).
- The quote check is plain code: a quote must be a contiguous whole-token run of the passage it
  names. It runs at the `observe` gate, so a quote that is in no retrieved passage never becomes
  evidence and the answer is written without it; `validate` runs the same check again afterwards and
  reports it. Neither edits the answer, and neither checks the sentences the answer writes around
  its evidence.

The whole system, offline and online, and the loop's control flow at the level of the code's own
routing conditions are drawn node by node, with the decision records behind them, in
[`docs/architecture.md`](docs/architecture.md).

## Measured

Measured on 2026-09-07 (the two `v0.2.0-rc1` columns) and 2026-09-05 (`v0.1.0`) on Sonnet 4.6, the
former hosted default — before the catalogue path, the evidence gate and the card-only split (#29),
the re-chunk (#28) and the `reflect` change (#93), and not re-run since; seven releases, `v0.2.0` to
`v0.5.2`, have followed.

| Measurement | Core v0.2.0-rc1 (11 questions, 2,500 + gate) | Extended v0.1.0 | Extended v0.2.0-rc1 |
|---|---|---|---|
| Retriever window, single-book presence | 8/8 | 12/12 | 12/12 |
| Retriever window, multi-book full coverage | 2/2 | 3/5 | 3/5 |
| Agent eval, questions completed | 11/11 | 21/21 | 21/21 |
| Behavioural compliance (heuristic scorer: titles, refusal, clarify, drill-down) | 11/11 | 17/21 | 18/21 |
| Answer quality, correct / incorrect / incomplete ([how each run was graded](docs/evaluation.md)) | 10 / 0 / 1 | not scored | not scored |
| Quote provenance, validator v0.1 (before the gate and the card-only split): confirmed / unattributed / broken | 47 / 0 / 0 | 53 / 0 / 0 | 73 / 0 / 0 |
| Clarify where the golden requires it | 1/1 | 0/2 | 1/2 |
| Chapter drill-down where expected | not in set | 0/1 | 0/1 |
| Cost per question, mean (Sonnet 4.6 via OpenRouter, configured rates) | $0.049 | $0.027 | $0.043 |

Sources: Core v0.2.0-rc1 from
[`2026-09-07-v0.2.0-rc1-core.md`](docs/eval-results/2026-09-07-v0.2.0-rc1-core.md) and
[`2026-09-07-v0.2.0-rc1-retrieval-canary.md`](docs/eval-results/2026-09-07-v0.2.0-rc1-retrieval-canary.md);
Extended v0.1.0 from
[`2026-09-05-v0.1.0-extended.md`](docs/eval-results/2026-09-05-v0.1.0-extended.md); Extended
v0.2.0-rc1 from
[`2026-09-07-v0.2.0-rc1-extended.md`](docs/eval-results/2026-09-07-v0.2.0-rc1-extended.md) and the
same retrieval report. Since #29 (2026-09-16) a run's provenance triple reads `n / 0 / 0` by
construction, so the triples above are not comparable with a later one
([`docs/evaluation.md`](docs/evaluation.md)).

**Every number in this table was measured on the hosted configuration** (`LLM_BACKEND=openrouter`,
Sonnet 4.6), which is what the cost row prices. **It was measured before the hosted default
changed:** on 2026-09-18 the hosted default moved from Sonnet 4.6 to
`deepseek/deepseek-v4-flash-0731` with its thinking off, chosen on the core and catalogue sets in
[`docs/eval-results/2026-09-18-hosted-models.md`](docs/eval-results/2026-09-18-hosted-models.md);
this table has not been re-run on it yet. Graded by hand, the new hosted default is correct on
about 6 of 11 core questions per attempt against 9 for Sonnet 4.6
([`docs/eval-results/2026-09-19-hosted-default-quality.md`](docs/eval-results/2026-09-19-hosted-default-quality.md),
[`docs/known-limits.md`](docs/known-limits.md)). The **default configuration is local and free** —
a different answering model, so a different system, and none of these numbers describes it.
Measure your own model before trusting it: `uv run eval/run_agent_eval.py` names the backend it
ran with in every report's fingerprint.

Quote provenance is not faithfulness, and not correctness: a green row says every quote is
verbatim in the passage it cites, not that the answer reasons well from it. Single runs on tagged
trees, what the green numbers do not prove, the ablation that separates the loop from the model's
own memory, and the catalogue set: [`docs/evaluation.md`](docs/evaluation.md). The reports
themselves are in [`docs/eval-results/`](docs/eval-results/).

## Privacy and cost

- **Do you need an API key?** No. The default configuration answers on a local model through
  Ollama and embeds locally: no account, no key, nothing to pay, and the cost lines read $0.0000.
  A hosted answering model (`LLM_BACKEND=openrouter`) is an option, not a requirement; choose it
  and it needs a key and costs what [`docs/cost.md`](docs/cost.md) works out —
  [`docs/configuration.md`](docs/configuration.md).
- **Is that free default as accurate as the hosted model? No** — and this project's own check is
  what caught it: on 2026-09-10 the shipped local default left **1 unattributed and 2 broken
  quotes of the 61** it was checked on, where the tagged hosted runs in the table above left none
  of either. The three are named in the report, which is published. Three numbers under that
  verdict:
  - **3 bad quotes of 61.** Quote provenance is plain code, so this number is not a model's
    opinion of a model. Since 2026-09-16 the same check is a gate before the answer is written
    (#29), and on `qwen2.5:14b` the two quotes it drops are those two broken ones: a repeated run
    under it (`--repeat 3`) scored 9/11 on the research set and 10/10 on the catalogue set, the
    same as without it, with broken 2 → 0 ([`docs/known-limits.md`](docs/known-limits.md),
    [`docs/evaluation.md`](docs/evaluation.md)).
  - **18/20 behavioural compliance** for the default `qwen2.5:14b` (10/10 on the catalogue set,
    8/10 on the research set) against **19/20** for the smaller `qwen2.5:7b`, which is not the
    default because 14b grounds more heavily: 61 quotes checked against 39. Behavioural compliance
    is the harness's own heuristic — titles, refusal, clarify — not answer quality.
  - **0 local answers graded for correctness.** Nobody has read them against the golden notes, so
    everything above is what the project measures, not a verdict on whether the answers are right.

  The report's verdict is quoted rather than softened: "Neither model is good enough to advertise
  as a strong default: 19/20 and 18/20 with genuine unattributed and broken quotes in both."
  Single runs, and 14b's numbers describe the prompt as it stood before the last change to it. No
  hosted run is paired with these; the nearest ones, and what separates them, are in
  [`docs/known-limits.md`](docs/known-limits.md). The report itself:
  [`docs/eval-results/2026-09-10-local-models.md`](docs/eval-results/2026-09-10-local-models.md);
  the hosted path is `LLM_BACKEND=openrouter` ([`docs/configuration.md`](docs/configuration.md)).
- Run this on your own machine, over books you legally own.
- **By default nothing leaves the machine**: the answering model and the embeddings both run on
  this Ollama, and with tracing off there is no other path out **of the Python process that answers
  your question**. The test covers that path up to the first model call:
  `tests/test_egress_local.py` records every connection attempt of a real run with Ollama not
  running — the resolved configuration, the preflight, one embedding call and the planner's call,
  where the run ends — and asserts they all go to loopback on the configured Ollama port; the later
  nodes and `ayl add` do not run under it. It sees every network call made through Python's socket
  module; a native extension or a `ctypes` call that talks to libc directly is its blind spot, and
  a test asserts no such package is installed. It is not a claim about Ollama, which is a separate
  process, nor about the browser
  or the Chainlit server, which the test does not exercise; the scope is spelled out in
  [`docs/privacy-and-threat-model.md`](docs/privacy-and-threat-model.md).
- **Choose the hosted model and it does leave.** With `LLM_BACKEND=openrouter` the question **and
  the retrieved corpus fragments** go to that provider, and on to the model vendor.
- A question on the default local model costs **nothing**. On the hosted default (DeepSeek V4
  Flash with thinking off, since 18.09) it cost **under $0.001** on the core set in the run that
  chose it; on Sonnet 4.6, the hosted default before, it was **$0.04-0.05** at v0.2.0-rc1
  ([`docs/cost.md`](docs/cost.md)); `validate` is free in both, it is plain code.
- Designed for **localhost, single user**, not for internet exposure — the full text, the four injection layers and their limits: [`docs/privacy-and-threat-model.md`](docs/privacy-and-threat-model.md), [`docs/cost.md`](docs/cost.md).

## Docs

| Page | What is in it |
|---|---|
| [`docs/overview.md`](docs/overview.md) | What the project is, in full, and what it does |
| [`docs/quick-start.md`](docs/quick-start.md) | Install on any system, the demo corpus, the CLI, the web UI, the eval commands |
| [`docs/configuration.md`](docs/configuration.md) | Every environment variable, and the fully local, no-account setup |
| [`docs/add-your-own-books.md`](docs/add-your-own-books.md) | `ayl add`: book keys, chapters, what is skipped, per-book re-indexing and the ledger |
| [`docs/upgrading.md`](docs/upgrading.md) | What an upgrade may change, the mismatch policy, `ayl backup` / `ayl restore` and when a copy is safe |
| [`docs/evaluation.md`](docs/evaluation.md) | The harnesses, the golden sets, the measured runs and the ablation |
| [`docs/privacy-and-threat-model.md`](docs/privacy-and-threat-model.md) | Data flow, threat model, the four injection layers and their limits |

Everything else is under [`docs/`](docs/): the architecture and its decision records, what a
question costs, the known limits, two end-to-end example traces, every eval report verbatim, the
backlog and the changelog.

## Status and licence

**This is a reference implementation you can run and read, not a daily tool.** It answers real
questions over real books and every number on this page was measured, but it is a single-user
localhost demo with a published list of what it does not do
([`docs/known-limits.md`](docs/known-limits.md)) — read it the way you would read a worked
example, not the way you would adopt a product.

`v0.5.2` is the second patch of `v0.5.0`: the search loop no longer runs a search it already ran
nor keeps a quote twice, and shows `observe` fewer book cards; the EPUB reader keeps text it used
to lose and caps a book's text as the PDF reader does, and both readers cut a label at 500
characters; the macOS installer builds on a Python the locked wheels cover; and the locked
dependencies move past the open advisories.
`v0.5.1` is a patch of `v0.5.0`: a credential in an endpoint's URL is kept out of the failure text
the CLI, the web chat, the books ledger and the eval reports carry (#107), and an interrupted
index rebuild no longer loses the only complete copy of a table (ADR-031). `v0.5.0`: installable
in one command (`uv tool install`, then `ayl init`), with the reader's own EPUB and PDF books
imported by `ayl add`, everything built on the machine kept in `AYL_HOME`, and
an index stamped with what built it and checked against it. Since `v0.3.0` the shipped default
answers on a local model through Ollama, with no account and nothing to pay; the hosted path is
opt-in (`LLM_BACKEND=openrouter`). The release history is in [`docs/CHANGELOG.md`](docs/CHANGELOG.md)
and the open gaps in [`docs/backlog.md`](docs/backlog.md).

The code and the project's own files are under Apache-2.0 (`LICENSE`, attribution in
[`NOTICE`](NOTICE)). Two kinds of file in the tree are not the project's alone: Chainlit's own
`src/ask_your_library/ui/translations/en-US.json`, Apache-2.0, copied here with seven strings
changed, which [`NOTICE`](NOTICE) and
[`src/ask_your_library/ui/translations/README.md`](src/ask_your_library/ui/translations/README.md)
record; and the book cards and chapter lists of the engineer's shelf, below.

The demo corpus is built from Project Gutenberg texts and LibriVox recordings, public domain in the
United States by their sources' own statements; what that means for a given edition or translation
in your country, and what exactly is committed here (machine transcripts, book cards, tables of
contents, two synthetic canaries), is in [`corpus/README.md`](corpus/README.md).

The engineer's shelf, the second demo corpus, commits no text of its thirteen works: they are
fetched from their publishers at build time. What it does commit carries the works' own licences,
not Apache-2.0 alone: the chapter list of every work (`corpus-tech/toc/`); a structure card for
each of the three CC BY-NC-ND works — title, chapter list and the publishing site's own
description, reproduced verbatim and attributed, with no summary; and a model-written card for each
of the other ten, an adaptation under that work's licence (CC BY 4.0, MIT, and CC BY-SA 4.0 for
the OWASP card), which each card states in its front matter. The licence of every work, where it
states it and what is committed of it are in [`corpus-tech/README.md`](corpus-tech/README.md).

If this project helps your work, please credit
[Ievgen Borysenko](https://www.linkedin.com/in/ievgen-borysenko) and link to this repository.
