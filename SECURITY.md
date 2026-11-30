# Security

## Scope

Ask Your Library is a local, single-user tool. The CLI runs on your machine. The web UI is meant
to run on loopback: `ayl ui` and every launch command in `docs/quick-start.md` and
`docs/configuration.md` pass `--host 127.0.0.1`, because Chainlit's own default binds to all
interfaces and the UI does not override it; it asks for a password and is not designed to be
exposed to a network or run for several users. Loopback is not by itself a boundary against the
browser on the same machine, so `src/ask_your_library/ui/app.py` also refuses every `Host`
header other than `localhost` and `127.0.0.1` (Starlette's `TrustedHostMiddleware`) and sets its
login cookie to
`SameSite=strict` on Chainlit's cookie module, `CHAINLIT_COOKIE_SAMESITE` being already read by
the time `chainlit run` loads it; see "Threat model" in `docs/privacy-and-threat-model.md`.
Prompts, retrieved passages and answers leave the machine only as calls to the providers you
configure: the answering model
(`LLM_BACKEND`), the embedding model (`EMBED_BACKEND`) and, if a LangSmith key and tracing flag
are in the environment (either the `LANGCHAIN_` or the `LANGSMITH_` prefix), tracing. **The
shipped configuration configures none of them**: `LLM_BACKEND` and `EMBED_BACKEND` both default to
a local Ollama on `OLLAMA_URL`, and no tracing key is set, so nothing leaves the machine unless
you move one of the three. Moving the answering model to OpenRouter (`LLM_BACKEND=openrouter`)
sends it the question and the retrieved passages; a shell that already exports a tracing flag or
a LangSmith key is the third path, and `LANGSMITH_TRACING_V2=false` plus
`LANGCHAIN_TRACING_V2=false` close it whatever was inherited. See "Privacy and data flow" and
"Threat model" in `docs/privacy-and-threat-model.md` for what is protected and what is not.

**A credential in an endpoint's URL is kept out of failure text** (#107, fixed in 0.5.1). Every
failure line the CLI prints, the web chat shows and stores, the books ledger records and the eval
reports carry goes through one function (`failure_text` in `src/ask_your_library/dataflow.py`)
that reduces any URL to its scheme, host and port, and withholds an HTTP or model library's text
entirely while a configured URL carries a credential; the embedders word their own errors. A
Python traceback, a library's log lines and failure text stored before 0.5.1 are outside it:
`docs/known-limits.md` says which. A credential kept out of the URL (for OpenRouter,
`OPENROUTER_API_KEY`) is still the safer configuration.

**The books are untrusted input.** `ayl add` parses files nobody here wrote, and two of its formats
are containers: an EPUB is a zip archive of XML and XHTML, a PDF a compressed object graph. An
EPUB is read with the standard library, in memory, never extracted to disk, and refused before it
is opened when its archive is over the limits (10,000 members, a 16 MiB directory, 64 MiB per
member, 512 MiB in all, any ZIP64); an absolute or `..` member path, an XML entity declaration in
a package file and DRM are refused too (ADR-029). A PDF is read by `pypdf` in a separate child
process that the parent bounds from outside: stopped past 60 s or 1 GiB of resident memory, after
a 256 MiB file cap and a 5,000-page cap; an encrypted PDF is refused and no password is tried
(ADR-030). On macOS the memory bound is sampled, not a kernel limit, so a file that allocates as
fast as the machine can is stopped a few hundred MiB past it; on Linux the child also caps its own
address space. A refused EPUB or PDF is named in one line, never quoted, and the rest of the
folder is indexed. That holds for those two formats: a `.txt` or `.md` that cannot be opened at
all (one that is not UTF-8 is skipped), or an embedding call that fails, stops the run. What comes
out is text, and from then on it is corpus text like any other book's: the injection layers in
`docs/privacy-and-threat-model.md` apply to it the same way. Every limit and
refusal: `docs/add-your-own-books.md`.

**The text of the reader's books is not written inside a git work tree** (#200, ADR-032 in
`docs/adr/README.md`). The index, the scratchpads, the web chat's database and auth secret, a
backup's destination, a restore's targets, the demo library, `config.env` and the local cards are
each refused, before anything is written, when their path resolves inside one — whatever named the
path: a default under `AYL_HOME`, a variable or a flag. `AYL_ALLOW_WORK_TREE=1` is the one override,
for a work tree kept on purpose, and every command that uses it says so on stderr; a local card
stays refused inside this repository's own tree whatever it says (the licence boundary of the
NoDerivatives works). The check looks for a `.git` in the path or above it, after resolving
symlinks; a bare-repository setup that tracks a home folder without one there is not detected
(`docs/privacy-and-threat-model.md`).

One environment knob loads and runs code by design, and it is a test seam, not a feature:
`AYL_UI_FAKE_BACKEND` names a Python file that `src/ask_your_library/ui/app.py` executes at
startup, which is how `tests/ui/test_ui_smoke.py` drives a real server with no model and no index
(`src/ask_your_library/fake_backend.py`). It does nothing unless `AYL_UI_FAKE_BACKEND_CONFIRM`
also reads exactly `this-server-answers-from-a-script`; set alone it stops the server from coming
up, rather than letting one serve scripted answers that look real. The pair raises no privilege —
anything that can set variables in the server's environment can already run code as the server —
so the guard is against accident, not against an attacker. With neither set, which is every
ordinary start, nothing is loaded and nothing is patched.

**A `.env` in the directory the server is started from is part of that environment**, and earlier
than it looks: `chainlit`'s own import calls `load_dotenv(<cwd>/.env)` before the web chat runs a
line of its own, so a `.env` carrying both names would arm the seam without anyone typing them —
the operator chooses the working directory, not just the exported variables. Because of that,
`install_fake_backend()` refuses outright when either name appears as a key in `<cwd>/.env` or in
the nearest `.env` above it, whatever the value there: these two are exported for one command by
the person starting the server, or they are not set at all. Neither belongs in a `.env`, a shell
profile or a deployment unit.

## Reporting a vulnerability

Please use GitHub's private vulnerability reporting for this repository (the **Security** tab,
"Report a vulnerability") rather than a public issue. Expect an acknowledgement within a week.
Out of scope: findings that require exposing the UI to a network, running it for untrusted users,
or enabling features the shipped configuration keeps off (MCP, file uploads, sharing, audio).

## Automated checks

`.github/workflows/security.yml` runs two scanners on every pull request, on every push to `main`
and once a week. gitleaks (a release binary verified against a pinned SHA-256, not the action
wrapper) scans an explicit range: on a pull request every commit between its merge base with the
target branch and its head, merged branches included; on a push to `main` the pushed range; on the
weekly run, and on the one push that has no "before" commit, every commit reachable from any ref.
That push is the first one of `main` itself, at the creation of the repository: `main` is the
only branch the workflow reacts to, so no other branch ever arrives here without a "before". Each
merge commit's own diff against its first parent is read as well, and it has to be asked for by
name — `git log -p`, which is what gitleaks parses, prints nothing at all for a merge unless it
is told to. A merge can introduce content no side branch holds, a conflict resolved by writing a
key into the file being reconciled being the plain case, and such a key sat in no commit's patch
but the merge's: the range still counted its commits, so the scan passed without ever reading
them. At the time of this change, that was fourteen of the fifty commits the history then held.
The range is resolved before the scan, in its own assignment, and a range git cannot resolve now
fails the step. Inside the `echo` that reported the commit count it did not, because a command
substitution in an argument of a succeeding command discards its exit status: gitleaks then
logged "Invalid revision range", scanned nothing and exited 0. A range that resolves but holds no
commit fails the step too, for the same reason: a scan of zero commits is not a pass. Both
failures describe a force-push of `main`, and both are meant: one that moves the branch backwards
leaves a range of no commits, one whose "before" the repository no longer holds leaves a range
git cannot resolve, and neither of them is a scan.
OSV-Scanner runs over `uv.lock`, the resolved dependency set CI installs from. A secret, or an
advisory without a recorded exception, fails the job — and so does a scanner that cannot run, which
is why neither job is marked `continue-on-error`. A failed job blocks the merge: this repository is
public, and the ruleset on `main` — "Protection rule for main" — lists eight checks as required
(`test (openrouter)`, `test (ollama)`, `test-ui (openrouter)`, `test-ui (ollama)`, `install-script`,
`workflows`, `secrets`, `dependencies`), requires code scanning results from `CodeQL` — no security alert of high
severity or above, and no other alert at error level — requires the branch to be up to date with
`main` before it merges, and refuses force-pushes and deletion of the branch, with no bypass for
anyone. CodeQL itself runs from GitHub's default setup rather than from a workflow in this
repository, which is why its two analyses (`Analyze (python)`, `Analyze (actions)`) are not in the
list above: what the ruleset requires is the result of the scan, not the job that produced it. An
exception is an `[[IgnoredVulns]]` entry in `osv-scanner.toml` naming the advisory, the mitigation
that keeps it out of this repository, an owner and a review date after which the scanner reports it
again.
Both workflows pin every third-party action to a commit SHA
with its version in a comment; the pin covers the action's code, not the container image the
OSV action fetches at run time by version. `.github/dependabot.yml` proposes those
bumps weekly, one grouped pull request per ecosystem for version updates and one for security
updates. CI holds no credentials — no API key, no provider account, and
the tests never make a paid call — so a pull request from a fork has nothing to steal: it runs
with the same read-only token as any other.

## Known dependency advisories

Open: none, as of the evening of 08.09, when the lockfile moved httpx2 to 2.12.0. The weekly OSV
job, not this paragraph, is the current state, because an unchanged lockfile can go red when the
advisory database moves: three advisories against httpx2 2.10.0 were published on 08.09 at about
20:45 UTC, between two green runs, and the bump that closed them was committed the same evening. No
advisory carries an exception: `osv-scanner.toml` holds no `[[IgnoredVulns]]` entry. Chainlit
2.11.1 carried two advisories about its MCP transports (command injection over stdio, SSRF over
HTTP/SSE); this repository never enabled MCP, and the upgrade to Chainlit 2.12.0 closed both. MCP
stays disabled (`[features.mcp] enabled = false` in
`src/ask_your_library/ui/chainlit_config.toml`, the configuration `ayl ui` writes into the
Chainlit app root on every start — which is what makes every transport unreachable;
user-connected servers are off as well; `tests/test_ui_launcher.py` reads the written file and
fails if either goes back on). Enabling MCP is a deliberate change that starts with re-reading
this file. The OSV-Scanner job in `.github/workflows/security.yml` reports any new advisory.
