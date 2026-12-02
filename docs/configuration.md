# Configuration

Every setting, and how the hosted answering model is switched on if you want one.

The shipped default is fully local: `LLM_BACKEND=ollama` and `EMBED_BACKEND=ollama`, so a fresh
install answers with no account, no key and nothing to pay. Nothing below has to be set for that;
the [Fully local, no account](#fully-local-no-account) section is what that default does, and
[Cost](cost.md) is about the hosted alternative.

All settings are environment variables, read from three places, highest first, the same for
every command ([ADR-027](adr/README.md#adr-027-one-precedence-for-every-command-exported-then-the-projects-env-then-ayl_homeconfigenv)):

1. a variable **exported** in your shell;
2. the **`.env` of the project you are in**: the working directory's, or a parent's up to the
   nearest folder holding a `.git` or a `pyproject.toml` — so from anywhere inside the clone,
   the clone's `.env` — and never one above that folder; outside any project, only the working
   directory's own `.env`;
3. **`$AYL_HOME/config.env`** (`~/AskYourLibrary/config.env` by default), the file `ayl init`
   writes. An `AYL_HOME` line in it is not read: the file cannot move the folder it lives in.
   `ayl init` does not write it when a `.env` above it already sets `LLM_BACKEND` or
   `EMBED_BACKEND`, or when it exists. Write it as plain `NAME=value` lines: a line with no `=`
   or with a `${...}` in it is refused, by every command and by the installer, with the same
   line. A configuration file that cannot be read (its permissions, or not UTF-8) stops every
   command at its start with one line naming it (exit 2); the installer refuses it before it
   installs anything.

A name none of the three sets takes the default in the table below. In a clone, `.env.example`
**is** the default configuration — copy it to `.env` and edit from there; the hosted lines ship
commented out with what they cost written beside them. A tool install has no `.env.example`:
`ayl init` writes `config.env`, and this page is the list of what else it may hold. `ayl init --print-env-resolution` prints, for every
setting that decides where your data goes, its value and which of the three places it came from. `scripts/install-mac.sh` reads the same three layers, in the same order, when it judges a
configuration before installing anything. Neither prints a URL-valued setting as written: only
its `scheme://host[:port]`, with "(path not shown)" when a path or query followed, and for a value
with an `@` anywhere, or one that is not a plain URL, the words
`<not shown: the value carries a credential or is not a plain URL>`. A variable named like a
credential (`KEY`, `TOKEN`, `SECRET` or `PASS` in its name, in any case: `PASSWORD`, `PASSWD`,
`PASSPHRASE`, `my_service_password` included) is shown as `<set, N chars>`, and
`ayl init` replaces any line that holds its value — anywhere in what the line prints or in the raw
value of a setting it was made from, whatever the value's length — by one naming only the setting.
The same rule names a configuration file that cannot be read by its role (`$AYL_HOME/config.env`,
`the project's .env`) when its path holds such a value, and a refusal of a path inside a git work
tree, or the line `AYL_ALLOW_WORK_TREE=1` prints, by the kind of file and its setting alone when the
path, `AYL_HOME` or that setting holds one. The lines of `ayl doctor`, `ayl books`, `ayl init`, `ayl
add`, `ayl backup`, `ayl restore` and `--help` that name an index, a backup, a chat database or a
configuration file say
`(path not shown: it holds the value of a protected setting)` in place of such a path, which a
copied command then fails to parse. The cost is accepted: a one- to
three-character credential turns up in many lines by chance — a letter of a folder's name, a digit
of a port — and hides every one of them, which hides rows and never prints a value. A value of
whitespace alone holds nothing printable and hides nothing. Only a variable's name exempts it:
`TOKENIZERS_PARALLELISM`, `HF_HUB_DISABLE_IMPLICIT_TOKEN`, zsh's `KEYTIMEOUT` and this project's
`AYL_ALLOW_START_WITHOUT_KEY` are switches,
not credentials; any other variable named like a credential is one, whatever its value looks
like, `false` and `1` included. Nothing a server sends
back — an error, an error body, a progress stage — is printed either: `ayl init` says in its own
words that the server reported an error, with the HTTP status, and points to Ollama's own log.

| Variable | Default | Purpose |
|---|---|---|
| `LIBRARY_DB_PATH` | `$AYL_HOME/index` | LanceDB with `cards_<backend>` / `transcripts_<backend>`, the `books` ledger and the `_index_meta` stamps. **Set, it is used exactly as written** — no notice; write it absolute, since a `~` is expanded by LanceDB but not by a restore's file moves, and both places are judged — and, like every path of your books' text, refused when it resolves inside a git work tree unless `AYL_ALLOW_WORK_TREE=1` ([ADR-032](adr/README.md#adr-032-every-write-sink-is-refused-inside-a-git-work-tree-with-one-override)); so is an index named on the command line (`ayl add <folder> --db <dir>`, and the same flag of `ayl doctor`, `ayl backup` and `ayl restore`). **Unset**, the index is `$AYL_HOME/index`, created by the first write, unless the working directory holds an index built before that default moved: a `data/lancedb` with a `transcripts_<EMBED_BACKEND>` table in it is read where it is, with one line on stderr per process naming the move, until 0.6.0, when it becomes an error ([upgrading](upgrading.md#the-index-moved-to-ayl_homeindex)); inside a git work tree, which a checkout is, it is refused already, the refusal carrying the move. `ayl doctor` prints which of the three applied and why. It is a directory, so a backup of it is a file copy — `ayl backup <dir>` is the one that says when a copy is safe ([upgrading](upgrading.md)). While an ingest runs it holds an `flock` on `.ayl-ingest-<name>.lock` BESIDE this directory (`$AYL_HOME/.ayl-ingest-index.lock` for the default); a second `ayl add`, a backup or a restore is refused until it finishes. The lock is the operating system's, so it is released the moment the holder ends, however it ends — there is nothing to clear by hand |
| `AYL_HOME` | `~/AskYourLibrary` | The reader's own folder, the home of everything built on this machine ([ADR-026](adr/README.md#adr-026-ayl_home-is-the-home-of-everything-built-on-this-machine-the-index-the-scratchpads-the-chat-database-the-private-shelf)): the index (`$AYL_HOME/index`), the demo library `ayl init --demo` builds (`$AYL_HOME/demo/index`, apart from your index; asked by setting `LIBRARY_DB_PATH` to it) and its downloads and prepared texts (`$AYL_HOME/demo/cache`; the build writes nothing into the clone), the configuration `ayl init` writes (`$AYL_HOME/config.env`), the scratchpads (`$AYL_HOME/scratch`), the web chat's app root and chat database (`$AYL_HOME/ui`), and the engineer's shelf's local cards (`$AYL_HOME/cards/tech/`, [corpus-tech](../corpus-tech/README.md#local-cards-and-ayl_home)); your own books are the index, and the files `ayl add` read stay where they are. A `~` is expanded; blank means the default. Everything here is refused when it resolves inside a git work tree — `.gitignore` is not a boundary — and so is anything its own variable puts inside one ([ADR-032](adr/README.md#adr-032-every-write-sink-is-refused-inside-a-git-work-tree-with-one-override)); a refusal names that variable (`LIBRARY_DB_PATH`, `ASK_SCRATCH_DIR`, `AYL_CHAINLIT_DIR`), the one-line way to keep one kind of file elsewhere, and `AYL_ALLOW_WORK_TREE` |
| `AYL_ALLOW_WORK_TREE` | (unset) | The one override of every refusal above: exactly `1`, the raw value (` 1`, `1 `, `true`, `0` and blank are unset) lets the index, the scratchpads, the web chat's database, a backup or a restore target, the demo library, `config.env` and the local cards be written inside a git work tree on purpose (a local card never inside this repository, its tree or any other work tree of it: that boundary is the NoDerivatives licence's, not yours to waive). Each command then says so once per kind of file on stderr, naming the path and the work tree; nothing is said at `--help` or `--version`. Read per call, through the usual precedence; `ayl init --print-env-resolution` shows only its state (`1 (set)` or `ignored: not 1`), never the value. A symlink at a private file's own name is still refused. Nothing but you then stops a `git add` from committing your books' text ([upgrading](upgrading.md#from-05x-to-060)) |
| `EMBED_BACKEND` | `ollama` | `ollama` (local bge-m3) or `openrouter`; also selects the table suffix |
| `OLLAMA_URL` | `http://localhost:11434` | Local Ollama endpoint |
| `OLLAMA_EMBED_MODEL` | `bge-m3` | Embedding model, 1024 dims, multilingual |
| `OPENROUTER_EMBED_MODEL` | `openai/text-embedding-3-small` | Embeddings when `EMBED_BACKEND=openrouter`, 1536 dims |
| `LLM_BACKEND` | `ollama` | The default: every agent node runs on a local model through Ollama's OpenAI-compatible endpoint — no account, no key, no cost. `openrouter` sends the question and the retrieved passages to OpenRouter instead, and then a key is required |
| `OLLAMA_LLM_MODEL` | `qwen2.5:14b` | Local model for the agent nodes when `LLM_BACKEND=ollama` (must be pulled; preflight checks). In that mode the answering model runs at `OLLAMA_URL/v1`; `ORCHESTRATOR_MODEL` and `PRICE_*` are not applied; `OLLAMA_PRICE_IN_PER_MTOK` / `OLLAMA_PRICE_OUT_PER_MTOK` (default 0) price the local model if you want to |
| `OPENROUTER_API_KEY` | (unset) | Required when the answering model or the embeddings come from OpenRouter; not needed with `LLM_BACKEND=ollama` and the default local embeddings |
| `OPENROUTER_BASE_URL` | `https://openrouter.ai/api/v1` | Any OpenAI-compatible endpoint works; serves the answering model when `LLM_BACKEND=openrouter` and the embeddings when `EMBED_BACKEND=openrouter` |
| `OPENROUTER_ENV_FILE` | (unset) | Opt-in file scanned for the key; never read unless set |
| `ORCHESTRATOR_MODEL` | `deepseek/deepseek-v4-flash-0731` | Model for all agent nodes **when `LLM_BACKEND=openrouter`**; not applied in the default local mode, where `OLLAMA_LLM_MODEL` decides. `anthropic/claude-sonnet-4.6` until 2026-09-18; the documented backup is `google/gemini-3.8-flash` with `PRICE_IN_PER_MTOK=0.75` / `PRICE_OUT_PER_MTOK=3.75` and `LLM_REASONING=provider`, the way it was measured ([the comparison](eval-results/2026-09-18-hosted-models.md)) |
| `LLM_REASONING` | `off` | Thinking of the hosted model, **`LLM_BACKEND=openrouter` only**: `off` sends OpenRouter's `reasoning: {"enabled": false}` (the default model was measured that way; with thinking on it was about three times slower, 2.8× on the core set: [measurement](eval-results/2026-09-19-hosted-default-quality.md)), `provider` sends nothing and leaves the model's own default — **set `provider` when you choose your own `ORCHESTRATOR_MODEL`**, unless you measured it with thinking off: some models refuse the switch, and on others it changes the answers. Any other value (case-sensitive) refuses to start, on either backend, like `LLM_BACKEND`; the local backend otherwise ignores it and keeps its own switch |
| `MAX_OUTPUT_TOKENS` | `2048` | Hard output cap per call; without it the provider pre-authorizes the model maximum |
| `SEARCH_HIT_CHARS` | `2500` | Characters of each search hit that `observe` sees (and the quote check compares against); 1,200 until 0.1.0. Since #28 the chunker packs transcript chunks to 2,400, under this number, so a hit arrives whole: raising it reveals nothing (there is no chunk tail behind it) and lowering it cuts a chunk the retriever ranked whole — the two are one decision ([ADR-025](adr/README.md)) |
| `CHAPTER_HIT_CHARS` | `12000` | Characters of a chapter read that `observe` sees; every cut is marked in-band. When the read names what it is looking for, this budget is spent as a window around the best lexical match instead of on the head of the chapter, and both ends say what they left out |
| `CHAPTER_SCAN_CHARS` | `120000` | How much of a chapter that window may be chosen from. A scan budget, not an observation budget: the model still sees `CHAPTER_HIT_CHARS`. Must be at least `CHAPTER_HIT_CHARS`, or startup refuses. 120,000 covers 1,242 of the demo corpus's 1,245 sections whole |
| `MAX_STEPS` | `4` | Search or chapter-read steps per question; the eval fingerprint names it |
| `MAX_EMPTY_STREAK` | `2` | CRAG gate: the loop stops after this many dry steps in a row |
| `MAX_DROPPED_STREAK` | `2` | The ceiling on consecutive steps that lose every quote to the provenance gate: the step that reaches this count is itself counted dry, so at the default of `2` it is the second such step in a row. A step whose passages were retrieved but never quoted verbatim is not silence from the library, so the ones under the cap do not advance the CRAG gate above; any other step — a dry one included — resets the count. Bounds what a model that keeps retrieving and never copying may spend |
| `MAX_CLARIFY_CANDIDATES` | `5` | Longest list of books a clarify question offers; at most 5, the ordinals the reply resolver understands |
| `LLM_TIMEOUT_S` | `600` (the default backend is local; `120` with `LLM_BACKEND=openrouter`) | Per-attempt read/write timeout of one model call (the SDK's default was 600 s; connect stays 5 s) |
| `LLM_MAX_RETRIES` | `2` | Extra attempts on a timeout or a transient provider error, made by `llm_invoke`'s own loop with the SDK's retries switched off, so every attempt is re-bounded by what is left of the question; an uncapped call then takes up to timeout x (1 + retries) plus backoff, a capped one stops when the budget does (see [Known limits](known-limits.md): a slowly streaming response is not bounded) |
| `QUESTION_DEADLINE_S` | `1200` (the default backend is local; `300` with `LLM_BACKEND=openrouter`) | Time budget per question, checked before each next decision: the loop stops searching and answers from what it found, stop reason shown; a model call that runs out of time inside the budget ends the loop the same way, not the run; clarify waiting time excluded; `0` = none; `ayl ask --deadline` overrides it for a run. Like `LLM_TIMEOUT_S` this is `config.py`'s default and a copied `.env` overrides it — `.env.example` and `scripts/install-mac.sh` write the same `1200` for the local mode and `300` for the hosted one |
| `PRICE_IN_PER_MTOK` / `PRICE_OUT_PER_MTOK` | `0.06` / `0.12` (`3.0` / `15.0` until 2026-09-18) | USD per 1M tokens, for the cost estimate; read only when `LLM_BACKEND=openrouter`. The default local backend prices at `OLLAMA_PRICE_*` (0), so its cost lines read $0.0000 |
| `ASK_LANG` | `en` | UI language: `en` or `ua` |
| `ASK_SCRATCH_DIR` | `$AYL_HOME/scratch` | Where raw-hit scratchpads are written (a human-readable log; `validate` does not read it), by `ayl ask` and by the server `ayl ui` starts alike. `~` is expanded and the path made absolute, so neither writes the passages beside the caller's working directory — which the CLI's old default, a relative `.scratch`, did. Refused inside a git work tree, before the first question (`ayl ask`) or at the web chat's start, and again where each question's scratchpad lands, unless `AYL_ALLOW_WORK_TREE=1`: a scratchpad holds the retrieved passages word for word |
| `GOLDEN_PATH` | `eval/golden/en-demo.yaml` | Golden set used by both eval harnesses |
| `EVAL_RESULTS_DIR` | `eval/results` | Eval reports and per-question scratchpads |
| `AYL_STRICT_HIT_ID` | `1` | Evidence must name the `hit_id` it was copied from or it is dropped; `0` resolves a missing id by finding the hit that contains the quote (still evidence-based) |
| `LANGCHAIN_API_KEY` / `LANGCHAIN_PROJECT` | (unset) / `ask-your-library` | Setting the key enables LangSmith tracing (`build_graph` sets `LANGCHAIN_TRACING_V2=true`); the SDK also reads `LANGSMITH_API_KEY` with `LANGSMITH_TRACING[_V2]=true` |
| `LANGCHAIN_TRACING_V2` / `LANGSMITH_TRACING_V2` | (unset) | Set both to `false` to keep tracing off whatever the environment inherited: `LANGSMITH_TRACING_V2` is read first, then `LANGCHAIN_TRACING_V2`, then the legacy `*_TRACING` flags |
| `CHAINLIT_USERNAME` / `CHAINLIT_PASSWORD` | `admin` / `change-me` | Web UI login |
| `CHAINLIT_AUTH_SECRET` | generated | Signs login tokens; persisted to `auth-secret` in the directory below, minted at 0600 and never read through a link or a second name at it (the web chat stops instead) |
| `CHAINLIT_HOST` / `CHAINLIT_PORT` | `127.0.0.1` / `8000` | Where the web chat listens. The host is an IPv4 address or a DNS name, lowercased, and it is added to the server's `Host` check so the name it was told to serve is a name it answers; an IPv6 literal is refused, because that check reads the host as everything before the first `:` and cannot match the `[::1]:8000` a browser sends. Chainlit's own two names; `ayl ui` reads them as the defaults of its `--host` and `--port`, because it always passes both to `chainlit run` — and the port it ends up with is the one written into the generated `allow_origins`, so a page served on another port cannot read this server's threads. A `CHAINLIT_PORT` that is not a port number is refused at startup rather than rounded |
| `AYL_CHAINLIT_DIR` | `$AYL_HOME/ui/.chainlit/` | Where the UI writes its chat db and auth secret. Unset, the checkout the package runs from (not the working directory), when its `.chainlit/` already holds a `chat.db` from before that default moved, keeps it there, with one line when the web chat starts, until 0.6.0 ([upgrading](upgrading.md#the-index-moved-to-ayl_homeindex)). `~` is expanded and the path resolved, once, in one place (`ui/launcher.py`), so the web chat and `ayl backup` / `ayl restore` cannot end up at two different directories — never the working directory, which anyone can prepare a `.chainlit/auth-secret` in; tests and the canary point it at a temp dir. It also decides the **Chainlit app root** `ayl ui` prepares — the directory above it — into which the launcher writes `chainlit_config.toml` and the translation on every start; unset, that root is `$AYL_HOME/ui`. `ayl backup` / `ayl restore` read the same variable to find `chat.db` (and `--chat-db <path>` overrides it). Refused inside a git work tree — set, defaulted or the checkout's old one — before the web chat writes anything, and as a restore target, unless `AYL_ALLOW_WORK_TREE=1` |
| `AYL_ALLOW_DEFAULT_LOGIN` | (unset) | `1` allows the placeholder password (local demo only) |
| `AYL_ALLOW_START_WITHOUT_KEY` | (unset) | `1` lets `src/ask_your_library/ui/app.py` be imported without an OpenRouter key (tests, the injection canary). The gate it bypasses only exists when a key is needed at all, so it does nothing in the default local configuration; with a hosted answering model or hosted embeddings the server otherwise refuses to start, before anyone can log in |
| `AYL_CLARIFY_TIMEOUT_S` | `300` | How long the web UI's ask-back waits for the reader before the agent goes on without an answer. The default is five minutes, for a person reading a numbered list; `tests/ui` shortens it so a test can watch one expire. A value that is not a whole number above 0 is refused at startup rather than rounded |
| `AYL_UI_FAKE_BACKEND` | (unset) | **Tests only, and it is not enough on its own.** Path of a Python file that replaces the model, the library readers and the preflight of a web chat process (`src/ask_your_library/fake_backend.py`), so `tests/ui/test_ui_smoke.py` can drive the real server in a real browser with no Ollama, no key and no index. The file is EXECUTED at startup. Set alone, the server refuses to start; unset — every ordinary start — the seam reads two variables, finds nothing and returns before importing or patching anything |
| `AYL_UI_FAKE_BACKEND_CONFIRM` | (unset) | The second half of the pair above: it must read exactly `this-server-answers-from-a-script`, spelled out rather than `1` so nobody sets it by habit. On its own it names no script and does nothing. **Neither of these two may live in a `.env`**: Chainlit loads `<cwd>/.env` at its own import, before the web chat runs at all, so a file there would arm the seam as surely as an exported variable — which is why the seam refuses to start when either name is a key in that file or in the nearest `.env` above it. Export them for the one command instead; see [Security](../SECURITY.md) |
| `ASK_DEBUG` | (unset) | `1` re-raises CLI errors instead of printing a message |

`ayl ask --help` and `ayl ask --version` need none of it: they print and exit before
the preflight, so they work in a fresh clone with no key and no index.

Changing `EMBED_BACKEND` or `OLLAMA_EMBED_MODEL` after an index is built points the agent at
vectors another model produced: the index is stamped with the model that made it, and the CLI and
the web UI **refuse to start** against a mismatch rather than answering from a search that means
nothing. Changing the code's chunker does not refuse a read — it warns, once per table, and shows
the same line as a startup notice, because differently-cut text still retrieves; the refusal there
is on the next `ayl add`. Either way the remedy is a rebuild — `ayl add <folder> --rebuild
--backup <dir>`, which takes the copy first — and a rebuild discards what it replaces:
[`docs/upgrading.md`](upgrading.md) is what each case costs.

The web UI's `chat.db` is checked the same way and never migrated: `CREATE TABLE IF NOT EXISTS`
leaves an older file's columns alone, so at every start the columns the schema declares are
compared with the ones that are there and the difference is warned about by name.

### Exit codes

The preflight runs before every question and prints each problem with its remedy. The status it
exits with names the one to fix first, so a script wrapping `ayl ask` does not have to match
on translated prose:

| Code | Meaning |
|---|---|
| `0` | an answer |
| `1` | the environment is not ready for a reason with no remedy of its own (an index built by another embedding model; an index, or `ayl ask`'s scratchpads, inside a git work tree, which names the variable that moves it and `AYL_ALLOW_WORK_TREE`), or the run itself failed |
| `2` | a bad command line (argparse's own) |
| `3` | no index yet — run `ayl add`, build the demo library (`ayl init --demo`), or point `LIBRARY_DB_PATH` at one |
| `4` | a hosted backend is configured and has no key |
| `5` | Ollama is not reachable, does not answer as Ollama, or a configured model is not pulled |

`3` and `5` are the two ordinary ways a fresh install fails, and both messages carry the commands
that fix them — `ayl init` for the models (from a clone, the not-pulled message names
`bash scripts/install-mac.sh` instead, and on a Mac the not-running message offers that script next
to `ayl init`) — in the form this install types them. Before the first `ayl add`, `ayl doctor` prints `3` as a
state ("index: empty — no books added yet") rather than under "The environment is not ready". `ayl init` exits with the same numbers
(5 when Ollama does not answer; 2 when `LLM_BACKEND` or `EMBED_BACKEND` is neither `ollama` nor
`openrouter`, when an exported one contradicts the local mode it would write, when a local
mode would send something off this machine, or when `--demo` is asked for while a URL-valued
setting is anything but a plain URL with no path beyond `/v1` or `/api/v1` — the demo build's
error output could print it, issue #107 — and
the installer refuses the same, before step 3),
and with 0 when the only things left are yours to do: adding books, and a key the configuration
needs. A refused folder for your index is 1 even when a demo library was built. `--dry-run` ends on
the same status wherever that can be told without a request, and names what it did not check.

## Fully local, no account

This is the shipped default, not a mode to opt into: it is what a clone does with no `.env` and
nothing exported. Where this section says "this README" it means the project
[README](../README.md), and the numbers it means are the ones in that page's
[Measured](../README.md#measured) table — measured on the hosted configuration, not on this one.

Indexing needs no account either: `ayl add` chunks locally and embeds with Ollama's `bge-m3`.
So the whole system runs on this machine, and there is nothing to set:

```bash
ayl init                                  # pulls the default models and writes the local config.env
ayl ask "..."                             # no key, cost lines read $0.0000
ayl ui                                    # the web chat (the `ui` extra); its key gate is off in this mode
```

Installed as a tool, as shown; from a clone, each after `uv run` (`uv run --extra ui ayl ui` for
the web chat).

`ayl init` pulls `OLLAMA_LLM_MODEL` and `OLLAMA_EMBED_MODEL` (`ollama pull` each by hand is the
same thing) and writes `$AYL_HOME/config.env`; `bash scripts/install-mac.sh` writes a `.env` in
the clone instead and then runs `ayl init`. Nothing in any of these commands names a backend, because the local one is the default; `LLM_BACKEND=openrouter` is how
you leave it.

**Check the loaded context, and pin `num_ctx` for any model with a large trained context.** Ollama
decides the context length, not this project: the local backend speaks to it through the
OpenAI-compatible `/v1` endpoint, where an `options` block is accepted and ignored, so there is no
context size to configure here. Ollama 0.34's server picks the window adaptively from the memory
available, and most published tags — `mistral-small3.2:24b` among them — pin no `num_ctx` of their
own, so the same tag can load at very different sizes on two machines. `ollama ps` reports what is
loaded right now, in its `CONTEXT` column; `ollama show <model>` separates the *architecture's*
context length (the trained maximum, 131072 for that model) from any `num_ctx` parameter the tag
actually carries. When the window comes out large, the model can need tens of gigabytes of weights
plus KV cache, spill onto the CPU, and take minutes per call — and what you see then is a question
deadline running out inside a model call, not an out-of-memory error. On one M3 Pro / 36 GB that tag
loaded at `num_ctx 131072` and a single question spent its whole 1,200 s budget. Fix it before measuring anything: derive a model with an explicit window and point
`OLLAMA_LLM_MODEL` at it. `ollama create` takes a Modelfile **path** (`-f` is not a `-`-reading
flag), so write the two lines to a file first:

```
# Modelfile
FROM mistral-small3.2:24b
PARAMETER num_ctx 20480
```

```sh
ollama create mistral-small3.2:24b-ctx20k -f Modelfile
```

That is the derived model measured below, on Ollama 0.34. Setting `OLLAMA_CONTEXT_LENGTH` on the
Ollama server is the other way, and it applies to every model that server loads rather than to
one. The shipped default `qwen2.5:14b` needs none of this.
Measured on 2026-09-16
([`eval-results/2026-09-16-local-models-repeat3.md`](eval-results/2026-09-16-local-models-repeat3.md)).

`OLLAMA_LLM_MODEL` picks the model; preflight fails early if it is not pulled (a model pulled as
`name:latest` counts as `name`), and so does `OLLAMA_EMBED_MODEL` whenever embeddings are local —
otherwise a reachable Ollama without `bge-m3` passes every check and fails on the first search.
Preflight also separates the two ways `OLLAMA_URL` can disappoint: nothing answered at all
("Ollama is not running at ..." — nothing is listening, or the request timed out; the message's
second line is the action for the platform it runs on — open the Ollama app, or `brew install
ollama` and `brew services run ollama`, on macOS; install from ollama.com/download or `ollama serve`
elsewhere — then `ayl init`,
and its third names `OLLAMA_URL` and `LLM_BACKEND=openrouter` as the ways around a local Ollama)
versus something that answered but did not answer as `/api/tags` — an
HTTP 4xx/5xx, a body that is not JSON, or an unexpected shape — which usually means something other
than Ollama is on that port, and the message names the status it got. The reply is read whenever
anything runs on Ollama, embeddings included, so a hosted-model setup gets the same early
failure. Everything else is
unchanged: the same graph, the same provenance check, the same eval harness (every report names
the model AND the backend in its fingerprint). What is not the same is quality: every number in
that README was measured on the hosted configuration (`anthropic/claude-sonnet-4.6` via
OpenRouter), and the agent nodes
expect strict JSON, which small local models return less reliably. A malformed reply is retried
once with the parse error shown to the model; if it fails again, `observe` keeps no evidence from
that step, `reflect` stops the loop ("no usable decision") and `plan` searches the raw question
as its one query and says so in the plan step and in the eval report. What the shipped default
model does score, and the report that says neither local candidate is good enough to advertise as
a strong default, are in [Known limits](known-limits.md). Measure your model on the
core set before trusting it: `LLM_BACKEND=ollama uv run eval/run_agent_eval.py`. In this mode the answering model is configured by the `OLLAMA_*`
variables only (`OLLAMA_LLM_MODEL`, `OLLAMA_URL`, optional `OLLAMA_PRICE_*`): `ORCHESTRATOR_MODEL`
and the OpenRouter prices in a copied `.env` are OpenRouter settings and are not applied, so
nothing goes to OpenRouter by accident; `OPENROUTER_BASE_URL` keeps serving `EMBED_BACKEND=openrouter`
if you use it. An unknown `LLM_BACKEND` value refuses to start rather than falling back to
either backend. "Nothing leaves the machine" holds with the defaults as shipped — `LLM_BACKEND=ollama`,
`EMBED_BACKEND=ollama`, an `OLLAMA_URL` that points at this machine — and no LangSmith tracing; it is
asserted for the package's own answering path by `tests/test_egress_local.py`, whose scope (this
Python process, not Ollama's, not the browser's, not Chainlit's) is stated in
[Privacy](privacy-and-threat-model.md). Tracing is switched on by the environment, and the
SDK reads two prefixes: `build_graph` sets `LANGCHAIN_TRACING_V2=true` whenever `LANGCHAIN_API_KEY` is
present and that variable is unset, and the SDK itself honours `LANGSMITH_TRACING` /
`LANGSMITH_TRACING_V2` with `LANGSMITH_API_KEY`, which another project's shell may have exported. To
keep tracing off whatever the environment inherited, set both `LANGSMITH_TRACING_V2=false` and
`LANGCHAIN_TRACING_V2=false` (the `*_TRACING_V2` variables take precedence over the legacy
`*_TRACING` ones, and the `LANGSMITH_` prefix over `LANGCHAIN_`; `tests/test_tracing_recipe.py` pins
this against the installed SDK). Prompts and retrieved text would otherwise go to LangSmith.
