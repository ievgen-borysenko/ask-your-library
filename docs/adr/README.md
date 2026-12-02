# Architecture decision records

An ADR here records one decision that shaped the system: what was decided, what it replaced, and
what it was measured to buy. They were written from the code rather than ahead of it, so they
describe the system as built; where a variant was tried and dropped, the rejected variant is part
of the record, because it is usually the more useful half.

Thirty-two decisions, in the order they were taken. ADR-016 is written out as a file of its own
because it changed the planner's contract and added a node to the graph; the rest are summarised
here. ADR-017 to ADR-023 were recorded on 2026-09-16, after the fact: a review of this tree found
seven decisions the code had made and no record named. The four that constrain what may be built
next are written out below; the other three are reserved as stubs — number, title, one sentence —
to be written when the code they describe is next touched, so that the numbering is taken and the
decision is not forgotten. ADR-024 and ADR-025 were taken on 2026-09-17, ADR-026 on 2026-09-25, ADR-027 to ADR-029 on 2026-10-02, ADR-030 on 2026-10-03, ADR-031 on 2026-10-05 and ADR-032 on
2026-11-30, each written out with the code it describes. The measurements are not repeated in full: the reports under
[`docs/eval-results/`][reports] are the primary record, and each entry below names the one that
carries its numbers. Reports of
intermediate development runs were not exported with this repository; where a decision was measured
only by such a run, the entry says so.

## ADR-001: LangGraph StateGraph with an explicit bounded loop

Status: accepted (July 2026, confirmed on 2026-09-05).

One `StateGraph` with seven nodes and two routers (the catalogue node of ADR-016 later made it
eight); the state is a `TypedDict` in which `hits_log` grows through an append reducer; a
`MemorySaver` checkpointer holds it, `interrupt()` carries the clarify pause, and every question
runs under its own thread id, deleted when the run ends. The alternatives were a hand-rolled loop
over the model SDK, which has no interrupt or resume without custom state plumbing, and a role
framework of the CrewAI or AutoGen kind, which hides the control flow this project exists to show.

The graph is therefore the architecture diagram — the one [`architecture.md`](../architecture.md)
draws — the eval harness
drives the same graph, and clarify is one node rather than a mode. The price is state discipline:
every node returns only its deltas, and the reducer on `hits_log` became necessary the moment the
passages themselves moved into state. A persistent checkpointer is worth adding only if resuming a
question across processes ever becomes a requirement.

## ADR-002: Two corpora — book cards and chapter-aware transcripts — in one LanceDB

Status: accepted.

`cards_<backend>` holds a distilled card per book (summary, plot, characters, themes, takeaways,
generated once per book and grounded by a CI test on titles); `transcripts_<backend>` holds
chapter-aware chunks of the text, target 4,000 characters with 400 of overlap, keyed by note,
section and chunk number, with part-aware section names. Both tables carry an `index_meta`
fingerprint that is checked the first time a table is opened in a process. The alternative was one
corpus of raw chunks, which answers
"which book was it" badly: an identify question needs a whole-book summary, a detail question needs
the text.

Identify mode works from the cards and detail mode from the text, and the two kinds of evidence
stay distinguishable by their `corpus` field. The ablation later measured each corpus on its own
(ADR-014). Cards are an AI-generated secondary source, and the interfaces still do not label
evidence by source type — an open item in [`docs/backlog.md`][backlog].

## ADR-003: Hybrid retrieval with hand-written RRF, no reranker

Status: accepted.

`library.search` runs a vector search (bge-m3 through Ollama, 1024 dimensions) and a BM25/FTS
search, twenty candidates each, and fuses the two lists with Reciprocal Rank Fusion written out in
`library.py` (`RRF_K = 60`); `search_both` gives the agent four transcript hits per step and,
since 2026-11-09, two card hits, four in an `identify` run (four always before; ADR-005's
amendment of that date), and a broken FTS
index degrades to vector-only with a warning. LanceDB's built-in hybrid
reranker was less code but ties the scoring to the library's API; a cross-encoder reranker was left
out because nothing had measured ranking as the weak link.

Fed the raw golden question, the retriever window holds the expected book in 9/9 single-book
questions of the twelve-question core with multi-book coverage 2/2 (8/8 at `v0.2.0-rc1`, where the
reader had removed one question and nothing else changed), and in 12/12 single-book questions of
the extended set with multi-book coverage 3/5
([`2026-09-07-v0.2.0-rc1-retrieval-canary.md`][rc1-retrieval]). The known misses are in what the
agent queries and in what it sees of a hit, not in the ranking, which is why no reranker was added.

## ADR-004: Quote provenance checked in code against the passage the quote was pinned to

Status: accepted (rewritten in the release pass of 2026-09-05; amended twice on 2026-09-16, see
below: the card split, then the move of the check to the evidence gate; amended again on
2026-09-17 (#29) and 2026-11-01 (#163)).

`act` gives every retrieved passage a stable id (`s<step>h<n>`) and stores it in `state.hits_log`
exactly as `observe` will see it; `observe` must name the id a quote was copied from; the book and
section on an evidence item are taken from that passage's record, never from the model; `validate`
requires the whole quote, normalized, to be a contiguous whole-token run inside one segment of the
cited passage, and partitions the checked evidence into confirmed, unattributed and broken. Until
this decision the badge came from substring-matching a Markdown scratchpad — a parser and its data
sharing one text stream, where a fabricated short sentence, a wrong section or service text from
the log could all confirm. An LLM judge was the other candidate and was rejected:
non-deterministic, priced per call, and it grades prose rather than provenance.

The badge now means what it says, and so do the eval totals: 46 confirmed / 0 unattributed / 0
broken on the v0.1.0 core run ([`2026-09-05-v0.1.0-core.md`][v010-core]) and 47/0/0 on `v0.2.0-rc1`
([`2026-09-07-v0.2.0-rc1-core.md`][rc1-core]), with no evidence lost to strict hit-id mode. The
guarantee is narrow, and [`architecture.md`](../architecture.md) states it as such: this is the
provenance of the evidence, not
the correctness of the answer.

**Amended 2026-09-16: the triple is about the books' own text, and a book card is not the book.**
A retrieved passage is either a book's own text or a **book card** — a per-book summary written by
one model call at ingest time — and until this amendment `validate` treated the two alike, so a
quote copied verbatim out of a model's summary counted as `confirmed` and the badge said it was
traced to its source. That was ADR-002's recorded consequence ("interfaces still do not label
evidence by source type") showing up in the arithmetic rather than only in the labels.
`confirmed / unattributed / broken` now partition the retrieved **book text** alone; a quote whose
only verbatim match is a card is a fourth outcome, `card_only`, which is never counted as traced;
the denominator every interface and the eval harness show is `checked_book_text`
(= `checked - card_only`); and each evidence item carries `source_kind` ("book_text" / "card"), the
corpus of the passage it is pinned to, so the CLI, the web chat and the harness label evidence off
one record. A hit logged without a `corpus` is counted as book text — the conservative reading, the
only one that cannot invent a card — but is labelled with nothing, because that is what its record
says. **The totals quoted in the paragraph above, and every report under
[`../eval-results/`](../eval-results/), were produced before this amendment and count card matches
inside the triple.** They are correct for what they measured and are not comparable, quote for
quote, with a run made after it; nothing was re-run to change a published number
([`../evaluation.md`](../evaluation.md), [`../known-limits.md`](../known-limits.md)).

**Amended 2026-09-16 (second amendment of the day): the check runs at the evidence gate, before the
answer is written; the post-synthesis check stays as the report (#29).** Until this amendment
`validate` was the last node of the graph, so a quote in no retrieved passage reached the reader
inside the answer and was counted underneath it — a warning about a sentence the reader had already
read. The same check now runs inside `_valid_evidence`, at the `observe` gate, over the step's own
passages cut exactly as the prompt cut them: **confirmed** is kept, **card_only** is kept and stays
outside every traced count, **unattributed** is re-pinned to the passage that holds the quote (so
the citation stops naming the wrong one), and **broken** is dropped and never reaches `synthesize`.
Counters travel with the run — `dropped_unverified`, the same number split by the rule that refused
each quote (`dropped_by_reason`: `no_hit`, `cross_book`, `short`, `not_found`), and `repinned` —
through the `observe` event, `RunResult`, the provenance report, the badge, the CLI line and the
harness. **Every** refusal of a well-formed quote is in the headline number, whichever rule made it;
the breakdown sums to it and is telemetry under it, never an outcome beside it. One quote that did
not reach the answer is one quote that did not reach the answer.

**A re-pin may correct a citation; it may not write a new one.** Three limits, all because the book
on an evidence item is the book the ANSWER cites. A quote is re-pinned only inside the cited hit's
own book — and the search is ordered **book before corpus**: the cited passage, then that book's
other text, then that book's cards, and only then anything else, whose holders exist to classify a
drop and never to receive a re-pin. Corpus-before-book was the first version of this and it was
wrong twice over: it let a transcript of an unrelated work outrank the cited book's own card, so
valid same-book evidence was dropped as cross-book. A quote whose only holder really does belong to
another work IS dropped, counted in `dropped_unverified` under `cross_book`: moving it would replace
a wrong citation with a confident wrong one, which is worse than refusing it, and taking the first
holder in retrieval order did exactly that. The second limit is length: a quote that has to FIND its
passage must be at least `MIN_REPIN_TOKENS` (4) normalized words, because "the sea" or "he said" is
inside almost any book and a match that short is a coincidence, not a provenance. The third governs
`AYL_STRICT_HIT_ID=0`, where an item may carry no usable hit id at all: the model's own `book` field
is then the one thing narrowing the search, resolved canonically by `catalog.resolve_title` — the
resolver that answers "do I have X" — and the quote must sit in exactly one passage of exactly that
one retrieved book. A name matching nothing, a name matching two books and a quote two passages hold
are all citations nobody could write down, and are dropped rather than guessed at. A quote that is
in the passage it cited is measured against none of this; nothing is being invented there.

**The cited passage is read before the rest of the run, and that changed one verdict.** A quote
inside the book card it cites is `card_only`, even where a chapter also holds those words; before
#29 the book text was searched first and such an item came back `unattributed` — "not in the cited
passage, found in another" — about a quote that *is* in the passage it cites. It is now true, and it
is the only reading the two gates can share: the gate sees one step and `validate` sees the run, so
a card quote from step 1 whose words step 2 retrieves as book text would otherwise get one verdict
at the gate and another in the report. The cost is stated rather than hidden — where a chapter does
say it too, the count credits the card and not the book, which is the conservative direction and the
house rule for cards.

Measured 2026-09-17 on two local models, each run under the gate on `c79018a` and compared with the
same model's pre-gate run on `169b511`, both golden sets at `--repeat 3`
([`../eval-results/2026-09-16-local-models-repeat3.md`](../eval-results/2026-09-16-local-models-repeat3.md))
— **and the two do not agree, which is why the acceptance is recorded per model.** `qwen2.5:14b`
kept its behaviour item for item (9/11 and 10/10), `broken` went 2 → 0 with
`confirmed == checked_book_text` at 34/34 over the same 34 quotes, `dropped_unverified` was 2 per
attempt (`not_found` 2; `no_hit` / `cross_book` / `short` 0; `repinned` 0) from the two questions
that had carried the broken quotes, and the LLM calls (79) and the steps distribution did not move.
`mistral-small3.2:24b-ctx20k` went `broken` 8–9 → 0 with `confirmed == checked_book_text` at 50/50
and 10–11 dropped per attempt (`not_found` 26, `no_hit` 6 over three attempts), and **lost one
behavioural PASS on two attempts of three** — `c03` with `titles 0/1`, its surviving evidence
carrying no citation once a second quote was refused. `cross_book` and `short` fired on neither
model, so the conservative re-pin limits above cost nothing measured so far; the hold on a
fully-dropped step did cost 6 LLM calls and 502 s on that model, on two items that still pass.
`qwen2.5:32b` has not been run under the gate.

The two gates run **one** function over one index of the run's passages (`classify_quote`,
`passage_index`), and `validate`'s own classification was rewritten onto it. That is the decision,
not an implementation detail: a second reading of "is this quote inside that passage" is exactly how
the entry check and the badge would come to disagree about the same quote, and a report that can
disagree with the gate it reports on is worth less than either. The consequence is an invariant
rather than a hope — on evidence that went through the gate, `confirmed == checked_book_text` and
`broken == 0` **by construction** — so the published triple stops being a measurement of the model's
quoting honesty and becomes a proof that the gate held. What it still does not cover is unchanged
and stated in the same words as before: the quotations the ANSWER writes are not evidence and
nothing checks them. #29's second half — citation by evidence id, checked against the answer's
sentences — is not built.

The arithmetic costs one normalization pass per step instead of one per run, on a loop whose
cheapest node is about seven seconds, and no model call. The risk was never that: it was **control
flow**, and the system design review of 16.09 §3(a) is the only document that named it. A step whose
every item is dropped would have become a dry step, and two dry steps end a run at the CRAG gate —
#29 would have improved provenance by shortening the search. The owner's decision of the same day
settles it and the code implements it: "dropped" is counted apart and is never a dry step. Such a
step neither advances the empty streak (its passages *were* retrieved, so the library is not silent
on the question) nor resets it (it proved nothing about the library either); the loop goes on to the
next query, and `reflect` is told how many quotes were dropped, in a line added to its context only
when there is one to add. No new stop reason was needed, because a dropped step never ends the loop
by that rule; when the loop ends by another one the reason names that rule and the counters say what
the gate spent, the honest refusal included.

**Amended 2026-09-17: the hold is bounded, and a refused quote is told to the model that wrote it
(#29).** Two of the three changes here answer the measurement above rather than revise its
reasoning. *First*, `MAX_DROPPED_STREAK` (2) caps the hold: the paragraph above stands for the first
all-dropped step, and `dropped_streak` counts CONSECUTIVE ones — any other step resets it, a dry
step included, because a dry step is the library being silent and says nothing about the model's
quoting. The `MAX_DROPPED_STREAK`th such step in a row (the second, at the default of 2) is itself
the one that counts as dry, so the CRAG gate may end the run there. The hold was decided so that a model's
bad quoting would not be read as the library's silence; a *run* of such steps is no longer about the
library at all — it says the model cannot copy — and each one costs a search plus an `observe` and a
`reflect` call, which is the cost the paragraph after the next already priced at four extra calls.
The cap bounds that price without touching the case the hold was decided for. *Second*, the gate now
returns its refusals in words beside the counters (`EvidenceGate.dropped`: the quote as the model
wrote it, cut at 120 characters, the book it named, the rule that stopped it), the last six travel on
the state as `dropped_quotes`, and the next `observe` prompt carries them in a
`<quotes_dropped_earlier>` block — untrusted, because these sentences are the model's and not a
book's. The gate refused 10-11 quotes per run on `mistral-small3.2:24b-ctx20k` and said so to nobody
who could act on it: the model paraphrased, was refused, and paraphrased again. The counters are
unchanged and still sum; this channel is never read by a report. *Third*, `SYNTHESIZE_RULES` asks the
answer to name the book in its own text and not only in the `[book, chapter]` label, which is the
one behavioural regression the measurement found (`c03`, `titles 0/1`, on the model whose evidence
thinned). All three are additive, and the claim that goes with that word is narrower than it looks:
the USER message of an `observe` step that lost nothing is byte for byte what it was, and so is its
update, but the SYSTEM message changed for every run — `OBSERVE_RULES` and `SYNTHESIZE_RULES` are
where the new sentences live. No run of this release is prompt-identical to one made before it.
`PLAN_RULES` did not change, so the plan recordings still replay. **Measured 2026-09-18**
([report][rechunk-feedback], part B), on the re-chunked index and with **one attempt per model**.
`mistral-small3.2:24b-ctx20k` is 10/11 with 0 broken of 32 checked, and `c03` is back — PASS at
`titles 1/1`, on six evidence items where the attempts it failed on had nine, so the naming rule did
its work on evidence thinner than the evidence that defeated it. Said exactly: the baseline is
11/11, 10/11, 10/11 over three attempts, so the branch run matches two of the three and is one item
below the best of them. `qwen2.5:14b`, against the same index, goes 9/11 → 10/11 and is below its
baseline on no item; that pair is the closest on the page but is not a one-change pair either, since
`#29` is only in the branch column and `#71` is only in the other. **One attempt is not three**: the
baseline page found low observed variability on both models — identical answers across attempts on
the 14b, four varying items on mistral, `c03` among them — and low variability is not determinism,
so a single run cannot reproduce the 11/11 ↔ 10/11 spread or say which side of it these numbers sit
on. Two things the run says that the reasoning above did not anticipate. **The failure moved**: `c05-quixote-windmills` passed three baseline attempts
and now fails, with five quotes refused and no evidence at all surviving — and `synthesize` returns
the fixed refusal by code when `evidence` is empty, so `SYNTHESIZE_RULES` is never sent and the
naming rule cannot reach the answer that needs a name most. **The cap is not visible in the data**:
`MAX_DROPPED_STREAK` is configured in both runs, `c05` stops in a way consistent with it firing, and
no artifact records `dropped_streak` or the per-step refusal counts, so whether it fired is
undecidable from a report. A counter in the item header would close that. **Closed for runs made
with the harness change of #77**: the eval's item header and sidecar carry the question's peak
`dropped_streak` and whether the cap fired, and the sidecar carries the distilled / kept / dropped
counts of every step. The measurement above predates them and stays undecidable.

**What the hold decision really costs, said as a number — in the shipped configuration.** Take a
model that retrieves passages and quotes none of them verbatim, so every step drops everything.
At the defaults (`MAX_EMPTY_STREAK` 2, `MAX_DROPPED_STREAK` 2) the sequence is: **step 1 is held**
(`dropped_streak` 1, the empty streak untouched — this is the case the hold was decided for);
**step 2 is the `MAX_DROPPED_STREAK`th in a row and counts dry** (`empty_streak` 1); **step 3 counts
dry too** (`empty_streak` 2) **and the CRAG gate ends the run there**. Three steps, not four: one
plan call, three `observe` calls and the `reflect` calls between them — and no `synthesize` call at
all when no evidence survived, because `synthesize` writes the honest refusal itself in that case.
Against the two steps such a run took before `#65`, the hold costs one extra step and its calls.

**The nine-call figure is the pre-17.09 behaviour and is kept here for the history.** Between `#65`
and the amendment above, a dropped step neither advanced nor reset the empty streak, so a run like
this reached `MAX_STEPS` (4) — roughly the difference between a question of five model calls and one
of nine. The cap is what removed the fourth step; the first held step, which is what the decision was
about, is untouched by it. (One caution, from the measurement: `c05-quixote-windmills` on
`mistral-small3.2:24b-ctx20k` stops at 3 steps on the CRAG gate in exactly this shape, but no
artifact records `dropped_streak` per step, so that run is consistent with the sequence above and
does not confirm it — [the report][rechunk-feedback] says so, and a counter in the item header is
what would settle it. Since #77 the harness writes exactly that counter, so the next run of such a
question settles it; that one, made before, cannot be settled after the fact.) The price is still
paid exactly by the runs that produce the least, which is why the acceptance below is about
behaviour at repeat and not only about the quote counts.

**A second coupling, not decided here: the coverage gate (ADR-013).** `coverage._uncovered_books` is
the hits of the run minus the books the *evidence* names, so evidence the gate thinned makes a book
look uncovered and the one probe of a run fires where it would not have before. That is arguably
right — a book whose only quotes were dropped genuinely is not covered — and it costs a step from
the same budget the paragraph above already stretches. No code changed for it. It was to be reported
as the coverage-probe firing count beside the baseline's, and **that turned out not to be
measurable**: the probe has no counter in the sidecar and leaves no marker in `steps_log`, so neither
the baseline nor either gate run says how often it fired. Recording it is in `../backlog.md`.

**Measured 2026-09-17, per model** (`../eval-results/2026-09-16-local-models-repeat3.md`; each model
run under the gate on `c79018a` against its own pre-gate run on `169b511`, both golden sets at
`--repeat 3`). Conditions 1 and 2 — a confirmed ratio of 1.0 by construction on evidence, and a
published drop rate with its breakdown by reason and the re-pin count — are met on both models.
Condition 3, behaviour at `--repeat` not below the baseline, is **met on `qwen2.5:14b`** (9/11 and
10/10, item for item, with the same steps and calls) and **not met on
`mistral-small3.2:24b-ctx20k`**, which goes 11/11 → 10/11 on two attempts of three: `c03` with
`titles 0/1`, its surviving evidence carrying no citation once a second quote is refused. The
options are listed in `../backlog.md` and none is adopted here.

**Still unmeasured:** the coverage-probe firing count (no counter to read), `qwen2.5:32b` under the
gate, and every hosted model under it.

**Amended 2026-11-01: a quote the evidence already holds is not progress (#163).** After the gate and
the clarify filter, `observe` drops a new item whose book, section and quote (compared by the gate's
own `_normalize`) the evidence already holds, or that came earlier in the same step, and keeps the
first copy; `duplicates_skipped` counts them as a run total. A step whose quotes were all such copies
and that dropped nothing counts as dry, like a step with no quote: before this, a quote taken again
from a passage retrieved again reset the empty streak, and the CRAG gate never fired on a run that
had stopped learning. A step that also dropped a quote is decided by the hold and its cap above,
unchanged — a copy never makes a step drier than its dropped quotes do.

## ADR-005: `observe` sees a fixed budget of each hit; the rest of the loop sees only evidence

Status: accepted; the size of the budget was revised by ADR-012 and its MEANING by ADR-025
(2026-09-17), 2026-09-16 added one number to what `reflect` sees, 2026-10-02 replaced the
note `reflect` decided on with the verified quote, 2026-11-09 showed `reflect` the searches
the run already made, and a second amendment of 2026-11-09 set how many book cards `observe` is
shown, in what order and how often (see below). The per-hit budget's two numbers are unchanged;
since the same amendment a step gets one of them by its action, not by how many hits it returned.

Raw hits never reach `plan`, `reflect` or `synthesize`. `observe` receives one `<result>` block
per hit, carrying that hit's id, book and section, with the text cut to `SEARCH_HIT_CHARS`
(`CHAPTER_HIT_CHARS` for a chapter read), and returns quotes with a `why`; `reflect` decided on
book / section / why lines until 2026-10-02, and decides on book / section / quote lines since
(amendment below). The alternative, passing the retrieved text down the loop, pays input
tokens at every node and widens the surface an injected instruction can reach.

What this buys is cost control, the pinning of ADR-004, and an injection blast radius that stops at
`observe`. The cut is also the mechanism behind two published failures: at 1,200 characters c03
named only one of the two women its question asks about, which ADR-012 fixed, while c06's answering
passage is not in the window at any size — a retrieval problem, traced in
[`docs/examples/c06-fogg-missing-day.md`][c06-trace]. That `reflect` decided on a thin summary,
with no quotes (until the 2026-10-02 amendment) and no candidate set, is the mechanism behind
"identify rarely clarifies", which ADR-013 addressed.

Amended 2026-09-17 (#28, ADR-025): **the budget is the same number and it is no longer a cut.** A
transcript chunk is packed to 2,400 characters, under `SEARCH_HIT_CHARS`, so a search hit arrives
whole — for two years' worth of this record's life the budget quietly discarded a third of the
median chunk after the retriever had ranked all of it. A chapter read still gets a budget, and
where the request says what it is looking for the budget is spent around the match instead of at
the head. What this ADR decides — a FIXED budget, applied once in `act`, with only evidence
travelling on — is unchanged, and it is what makes the window safe to move: `observe` sees the
string `act` stored, never a second computation of it.

Amended 2026-09-16 (#29): the budget is the same and no passage text moved, but `reflect` now sees
one more thing — **a count**, how many quotes the provenance gate dropped before they became
evidence. It is a number the code produced, not corpus text, so the blast radius this ADR buys is
unchanged; the reason it is there is that without it "evidence so far: (none)" after a step that
retrieved plenty reads to the planner as a silent library, and the next query would be chosen on
that misreading. The line is added only when the count is non-zero, so a run that drops nothing
sends the prompt it has always sent.

Amended 2026-10-02 (#93): **`reflect` decides from the verified quotes, not from `observe`'s notes
on them.** Its evidence line was `- book (section): why`, and `why` is the model's own one-line
paraphrase, which nothing checks. On the extended set h14 (Beatrice Cenci: why the public sympathy,
and did it save her?) stopped after one step on 22.09 and read the chapter on 19.09, on the same hits and,
in one attempt, the same two quotes: only the second note's wording differed, and the 22.09 note
asserted an outcome ("though it did not ultimately save her") its quote does not carry. The line is
now `- book (section): "quote"`, the quote that passed the provenance gate (ADR-004), shown as
`synthesize` shows it, and `REFLECT_RULES` gains one sentence under the `enough` bullet: "enough"
is justified only when the quotes themselves cover every part of the question. `why` still goes to
the scratchpad log and reaches no prompt.

**This widens what an injection reaches past `observe`, and the frame above has to say so.**
`reflect` now receives the same verified spans `synthesize` receives — book text, up to
`MAX_QUOTE_CHARS` each (the hit budget) — where the note it read before was model text capped at
300 characters. An instruction inside a quoted span can therefore steer the decision: stop early,
read a chapter, pick the next query. The sinks of that decision are bounded in code: the decision
itself is an enum read through `str_field`; `next_query` goes only to the local search, and a
reserved action marker in it is rejected; book, section and `looking_for` reach `act` only through
`chapter_marker`; the clarify candidates are built by code from the evidence and `hits_log`. The
clarify question is model text shown to the reader, as it was before this change, and stays
covered by the canary and the UI's neutralization (ADR-008).

Measured offline before it was written, on the decision only: `reflect` replayed on stored states
with everything but the evidence line and the rule byte-identical, `deepseek/deepseek-v4-flash-0731`
through OpenRouter, reasoning off, temperature 0, 149 calls (about $0.007). With the shipped rules
the replay reproduced 47 of the 48 stored decisions. Three arms: shipped, quote plus note (with a
sentence saying a note is not evidence), and quotes only.

| states | shipped | quote + note | quotes only |
|---|---|---|---|
| h14, six stored step-1 states (two runs × three attempts), n=5: continued | 16/30 | 23/30 | 30/30 |
| c03 attempt 3 after step 3, facts incomplete, n=3: continued | 0/6 | 6/6 | 6/6 |
| controls where stopping was right (h15, h16, c05 ×2), n=3: `enough` | 12/12 | 12/12 | 12/12 |

With the note beside the quote the note still decided (the 22.09 attempt-1 state stayed `enough`
5/5); without notes, four of the six h14 states became byte-identical prompts. Cost per `reflect`
call, prompt / completion tokens: 613 / 19.9 shipped, 700 / 34.2 quotes only (a chapter read is a
longer reply than `enough`).

The replay named two side effects for the eval run to read out: chapter reads aimed less
precisely (in 12 of 28 h14 reads `looking_for` was only "Beatrice") and more malformed book keys
(the section folded into the title, 6 of 28 reads against 1 of 16). The limits of the replay: n=5
and n=3, a queue rebuilt by replaying `plan`, four easy controls, and a hosted model that is not
deterministic at temperature 0.

**The eval run (2026-10-02), with a same-index control.** Core ×3 and extended ×3, the same model
and command line, three runs: the 22.09 baseline on the index of 18.09, a control (`main` before
this change) on today's index, rebuilt after #97, and the fix on today's index. The control is
what the fix is compared with, because the index changed in between. No report of these three
runs, the 22.09 baseline included, is under [`docs/eval-results/`][reports]; the numbers below are
recorded here only.

| per attempt | baseline 22.09 | control | fix |
|---|---|---|---|
| behaviour PASS, core / extended | 10/10/11, 18/18/18 | 11/11/11, 17/18/18 | 11/11/11, 18/18/17 |
| hand grade, core, correct of 11 | 6/6/8 | 7/6/8 | 8–9/9/6 |
| step-limit stops, core + extended | 0 | 1 | 3 |

Fix against control: about +0.7 to +1.0 correct answers per core attempt by hand grade, carried by
c06 (its chapter read 3/3 against 0/3) and offset by one c07 attempt that read the wrong scene —
one grader, n=3, inside the attempt-to-attempt spread on record. Behaviour is neutral (33 vs 33
passes on core, 53 vs 53 on extended). Steps per question +8%, set cost +10–14%, step-limit stops
1 → 3, two of them a repeated identical query.

For h14 the decision is fixed and the answer is not complete: the chapter is read in 3 of 3
attempts (control 2/3, baseline 0/3), every `looking_for` names the open part of the question, and
every answer says the sympathy did not save her, but `beheaded` is still not reached — the windows
end about 700 characters before it, and the control's one wider window held it and `observe` kept
nothing. That remainder is window reach and `observe`'s selection, #81's classes, not `reflect`.
Neither side effect from the replay appeared: malformed book keys 0 of 35 reads (control 1 of 28);
a `looking_for` that is only a name about 7 of 35 (control about 10 of 28).

**The one risk found: a two-book identify question answered without a clarify.** h22 skipped the
clarify in 1 of 3 attempts, where the shipped rules clarified in 9 of 9 attempts across three runs.
It fits the mechanism: with quotes from only one of the two books, the quotes do "cover" the
question. Watched, not fixed here.

Amended 2026-11-09 (#179): **`reflect` also sees the searches the run already made**, in a block of
their own, each normalised query with the book it was limited to (`searches_run`, recorded by
`act` since #163). The rules ask for a new search only when it looks for something those could not
have found, and otherwise for "enough": the loop had stopped repeating a search exactly but kept
paraphrasing one up to the step limit, never shown what had run. The queries are model text that a
passage may have steered, so the block is treated as a passage is — instruction-like lines redacted
by `sanitize_context`, then `data_block`'s neutralization — and its sinks are the ones above: a
proposal still goes through `str_field`, the marker guard and the repeat check of #163.

Amended 2026-11-09 (#32's scope, cost and latency): **`observe` sees at most two book cards per
step, transcripts first, and a card once per run unless a quote of its book was refused.**
`observe`'s time is its input, and every search step showed four cards and four transcript chunks,
cards first: the cards at rank 3-4 were a large share of that input and almost never the evidence
kept, the same card came back step after step, and a step whose cards already answered left its
own book text unquoted. Three changes, all in `act`, before the hit ids are given: `search_both`
takes a card budget (`cards_k`) and the agent asks for `CARD_SLOTS` = 2 cards and 4 transcripts on
a search step and on a coverage probe, `IDENTIFY_CARD_SLOTS` = 4 cards when the plan's mode is
`identify` (the answer is a book, and with two cards a clarify lost its second candidate); a
search step orders its passages transcripts first (stable inside each corpus; the clarify top-up
of ADR-006 still reads each step's cards first); and a card whose book, section and text an
earlier step already showed
(`hits_log`, compared on the text as it stores it) is withheld. The exemption is #29's retry rule
applied to cards: a card of a book named in the refusals `observe` is shown (`dropped_quotes`,
exactly or as a bare title) comes back, so a paraphrased card line can be copied the next time.
One reset, at a clarify the reader answered with a book: retrieval is limited to that book from
then on (ADR-013), and a candidate offered from the retrieval window (ADR-006) may have had its card
shown only before the choice, among the other candidates' cards. A card of the chosen book counts
as shown only from the steps after the answer, so the first step after the resume shows it again,
and from then on it is shown once like any card. The boundary is one integer, `clarify_step` (the
`steps_taken` at which the question was asked), written by the `clarify` node on the resume, so
its event carries that one key more; a state without it (a run checkpointed before the node wrote
it) counts every card, as the rule did before the reset.
One floor: a step whose retrieval returned only cards already shown withholds nothing and shows
them, as every step did before the rule. A cards-only step (the ablation's `cards-only`
condition, a search inside a book whose only row is its card) would otherwise turn a retrieval
that found something into an empty observation, advance the dry streak and could stop the run.
And the budget follows the action: `act` gave a step of exactly one hit `CHAPTER_HIT_CHARS`, so a
search left with one passage after its shown card was withheld had its budget lifted from
`SEARCH_HIT_CHARS` to `CHAPTER_HIT_CHARS` (a 4,000-character chunk of an index built before ADR-025
reached `observe` whole). `act` and `observe` now take the budget from one function of the step's
`current_query` (`nodes.step_hit_limit`): `CHAPTER_HIT_CHARS` for a chapter read and
`SEARCH_HIT_CHARS` for a search or a coverage probe of any number of hits, one included. A card
comes only from the latter, so `hits_log` holds every card at `SEARCH_HIT_CHARS`, and the card
comparison above is made on that much text.
A known limit: "shown" means written to `hits_log`, not read, so a card shown on a step whose
`observe` returned no usable JSON (nothing kept from that step) is withheld on every later step
all the same; measured on one question (c06), where it cost the second half of the answer.
Transcripts are never withheld. What this ADR decides is unchanged: the per-hit budget, applied
once in `act`, the gate reading the hits of the step, and only evidence travelling on. No new text
reaches any prompt (`observe` sees a subset of what it saw, in another order), and the one decision
model text now drives, which already-shown card comes back, can only bring back a passage the run
has already retrieved and shown. The withheld cards are named in the scratchpad and in no state
channel or event (`clarify_step` records when the reader answered, not which cards were withheld).
One consequence outside `observe`: ADR-013's coverage gate counts and orders the uncovered books
by their passages in `hits_log`, which now holds fewer cards, no repeated ones and transcripts
first, so which uncovered named book it probes first can change. The retrieval eval measures the same window (top-2 cards + top-4 transcripts;
top-4 cards for a golden `identify` question).

## ADR-006: Clarify as an interrupt with a candidate list and a code resolver

Status: accepted; extended by ADR-013, which limits retrieval to the chosen book.

`reflect` may ask once per run; the question carries a numbered list of at most five candidates
(the books in the evidence first, then every book in `hits_log`); the reply is resolved in code —
full key, whole-word title, ordinal in English or Ukrainian, negations ignored, longest title
wins — to exactly one book key or to nothing; the key reaches the planner as the reader's choice,
evidence for rejected books is dropped, and an unrecognized reply keeps everything and says so.
Letting a model read the reply was the alternative; the transport, the list and the resolver are
deterministic and unit-tested instead.

The clarify interrupt is one of the two things the ablation credits the loop with (ADR-014). Its
weakness is upstream: a candidate the retriever never returned cannot be offered. The eval's
`--clarify-pick second` mode measures whether the choice is honoured, and on `v0.2.0-rc1` it
reports `applied` on both clarify items, with the answer drawn from the chosen book
([`2026-09-07-v0.2.0-rc1-core.md`][rc1-core] for c09,
[`2026-09-07-v0.2.0-rc1-extended.md`][rc1-extended] for h22).

## ADR-007: Chapter drill-down with an honest read status

Status: accepted.

`reflect` may ask to read one chapter; `get_chapter` resolves the book by its exact index key and
then, for a bare title, by a query narrowed to keys containing it, joins the chunks in order and
cuts at `CHAPTER_HIT_CHARS` with an in-band marker; `read_chapters` entries carry a status —
complete, partial or empty — an empty read produces no hit at all, and a second request for the
same chapter stops the loop. The alternative, counting any attempt as a read, let the loop believe
it had read a chapter that was not in the index, and let the prompts say "read" where "attempted"
was the truth.

The detail question about the windmills is answered from the chapter in the tagged runs, and both
interfaces show the real stop reason. There is no continuation cursor, so a chapter longer than the
budget is read once and cut. The book travels in the database filter as an expression rather than
being resolved in Python afterwards, and a bare title shared by two authors is refused as ambiguous
instead of settled by row order; the 1,000-row cap and the missing scalar index on `book` and
`section` are open items in [`docs/backlog.md`][backlog].

## ADR-008: Injection defence in layers, stated exactly

Status: accepted.

Rules live in the system message and data in the user message, wrapped in XML-like blocks with
every untrusted `<` neutralized; `sanitize_context` redacts a small English/Ukrainian set of
instruction patterns and counts the redactions as telemetry; the agent holds no mutating tool; the
web UI escapes HTML and removes image references; a canary reports BLOCKED, CONTAINED or FAILED.
The option not taken was to present the delimiters as a security boundary — nothing enforces them,
and [`privacy-and-threat-model.md`](../privacy-and-threat-model.md) says so in as many words.

An injection can steer evidence selection, the reflect decision, the clarify question and the
answer; what it cannot do is forge a source, because provenance is checked against the stored
passage (ADR-004). The canary's deterministic stages run for free in CI, and its single live call
is reported with the tagged runs ([`2026-09-07-v0.2.0-rc1-retrieval-canary.md`][rc1-retrieval]).
Coverage is one injection, not a suite, and live resistance is measured for `observe` only.

## ADR-009: One runner, three interfaces, events as the contract

Status: accepted; corrected 2026-09-07, amended 2026-09-16 (the correction is closed).

`runner.run_question(...)` is the execution path of the CLI and the web UI: it emits events and
calls back for a clarify reply, and per-question metrics accumulate in a `ContextVar` that is reset
per question, so concurrent web sessions do not mix their numbers. The correction: the eval harness
shares the initial state but drives the graph with its own loop, so it is not on the runner. Moving
it there, or extracting a shared result contract, is an open technical item and was not treated as
a release blocker.

One behaviour in every interface, and UI features cost nothing in the agent. The weak spot was that
the event contract lived in a docstring and drifted twice in one week; it is pinned by tests now —
a fake graph for the events, and end-to-end scenarios of the compiled graph driven by a scripted
model.

Amended 2026-09-16: **one execution path, and a result instead of the state.** The correction above
is closed. `run_question` returns a `RunResult` — the answer, the evidence and its provenance, the
clarify and catalogue fields, the usage snapshot, the wall clock and the failure if there was one —
and the CLI, the web UI and the eval harness read that instead of reaching into the graph's state.
The harness (`eval/run_agent_eval.py:run_one`) no longer drives `graph.stream`: it passes an event
collector and its own `--clarify-pick` reply policy into the runner, which owns the stream loop, the
interrupt, the per-question usage reset and the scratchpad. What is measured and what is shipped are
now the same code, which is the point: every behaviour number this project publishes is produced
through the interface a reader uses.

Two consequences of the same change. **A question that fails is still accounted for:** the metrics
event was emitted after the `try`, so a run that raised reported nothing at all and the calls it had
already paid for were invisible; it is emitted in a `finally` now, and the failure comes back on the
result (exception class and a message with local paths redacted) rather than as an exception through
every interface. The event contract itself is unchanged — same events, same order, same payloads —
except that `by_role` gained `seconds`. Delivery is the consumer's business and stays there: an
`on_event` that raises on the final metrics event is recorded on the result (`metrics_failure`) and
neither replaces the run's own outcome nor turns an answered question into an exception. **Wall clock per node role** is accumulated where tokens are
not: in a `finally` around the model call, so a call that timed out or exhausted its retries still
reports the time the question spent on it. Locally the cost of a question is $0, and a latency
budget that is not measured per node cannot be argued at all (#32); the harness report line and the
JSON sidecar carry it per question.

## ADR-010: Evaluation as a first-class deliverable, correctness kept separate

Status: accepted.

Two golden sets — a reader-verified core (twelve questions until 2026-09-06, eleven since) and an
exploratory extended set of twenty-one — and three harnesses: retrieval without a model call, agent
behaviour with a heuristic scorer, and the injection canary. Every report carries a run fingerprint
(the code revision with a dirty marker, the golden and manifest checksums, the model, the index
rows and build time, the strict and pick modes), a release run must be made on a clean tree
(`--require-clean`), and the artifacts are committed. The alternative, a single headline score, was
rejected in favour of three rows that cannot be confused: behavioural compliance, human-reviewed
correctness, and quote provenance.

Every number is therefore attributable to a run, and the published failure trace is the most
instructive artifact in the repository ([`docs/examples/c06-fogg-missing-day.md`][c06-trace]). The
costs are
recorded as honestly: runs are single, the hosted model varies, and the scorer is heuristic — an
LLM judge stays out until human verdicts exist. A catalogue set of ten questions joined the two in
September (ADR-016).

Amended 2026-09-15: a fourth deterministic row. Every golden item whose answer has content carries
`expected_facts`, one to four short checkable strings taken from its own notes and the book cards,
and the harness reports `facts_found`/`facts_expected` per question and in the totals, `facts_ok`
when all of them occur in the answer text — folded, whitespace-normalised substring presence,
nothing fuzzy. It is reported beside the verdict and never inside it: the rejection of a single
headline score stands, the rows still cannot be confused, and there is still no LLM judge. What it
buys is the first step of the manual correctness read done deterministically — the report names the
answers that do not carry what the golden item says they must, instead of leaving all of them to be
read from the top — at the cost of a check that cannot tell a fact in a right sentence from the
same fact in a wrong one, which is why it decides nothing. The shape of the golden files is pinned
by a schema test from the same change (`tests/test_golden_schema.py`).

Amended 2026-09-15: a run may be repeated, and the report carries the spread. Every run also
writes a JSON sidecar beside the Markdown one (`answers-<ts>.json`): the fingerprint as fields
rather than as one line, and every attempt of every question with its full answer and the score
dict computed from it — the machine-readable record this decision always implied and never had, so
comparing two runs no longer means scraping numbers back out of prose. `--repeat N` runs each item
N times; scoring stays per attempt, and the aggregation counts the boolean rows (how many attempts
of N passed, never an average of true and false) and ranges the numbers (min / median / max of
cost, seconds and tokens). The "runs are single" position above is therefore **superseded for any
number that gets published**: such a run states its N in the fingerprint (`N attempts per item`
rather than `single run`), its headline is a range with the per-attempt mean beside it, and
`--min-pass` is a floor on the weakest attempt. What is not superseded is everything else in this
record — the three rows that cannot be confused, the fourth deterministic row beside them, no LLM
judge, `--require-clean` for published numbers. A run at `--repeat 1` writes the Markdown report
byte for byte as before (pinned by a test), so every artifact committed under
`docs/eval-results/` and the summary tool that reads them are unaffected. No repeated run had been
made when this was written and no published number changed here; the first repeated runs followed
on 2026-09-16 ([`2026-09-16-local-models-repeat3.md`][repeat3]).

Amended 2026-09-15: a FOURTH harness, and the first one whose runs are free. `plan()` is one model
call followed by a hundred lines of deterministic post-processing, and until now the only way to
reach that code with a real planner reply was a paid run of a golden set — so it was usually not
measured at all. `eval/run_agent_eval.py --record-plans` keeps every `role="plan"` request/response
pair of a run that was happening anyway, and `eval/run_plan_eval.py` replays them through the real
node and the real routing, scoring the route, the catalogue operation, the named-book filter, the
fallbacks and the query count. The recording is committed (`eval/recordings/`, unlike
`eval/results/`) because it is the *input* a replayed number came from, and this record's
"every number is attributable to a run" means nothing if the input is on one machine. The seams
are a passive observer in `llm.py` and two rebound names; `nodes.py` is untouched, which keeps the
measured code the shipped code. **What it deliberately does not do is grade a prompt change**: the
recorded replies answer the `PLAN_RULES` of the tree they were recorded on, so the recording
carries that prompt's checksum next to the golden file's and the harness refuses to replay when
either has moved, stamping the report when it is told to anyway. A prompt change needs a new
recording and therefore a paid run — the cost this decision has always accepted for anything that
gets published, moved to the one place where it is unavoidable. The three rows that cannot be
confused, the fourth deterministic row, no LLM judge and `--require-clean` all stand; no number
here changed, and no recording of a real golden set had been made when this was written. The first
were committed on 2026-09-16, with the runs of [`2026-09-16-local-models-repeat3.md`][repeat3]
(`eval/recordings/`).

## ADR-011: Publishing by allowlist into a fresh repository, fail-closed tooling

Status: accepted; superseded on 2026-09-08 — see the note below.

The development repository stays the source of truth, and the public tree is produced from an
explicit file allowlist by an export tool that refuses to run on anything it does not recognise: an
output directory without its own marker, a symlinked output or one inside a repository or a home
directory, an allowlisted path that is missing, a missing secret scanner. That tool is private and
is not part of this repository; "Where the measured code lives" in
[`evaluation.md`](../evaluation.md) says what it does and how this tree relates to the measured
one. The alternative, publishing the development repository
with its history rewritten, would have left every intermediate artifact and every private note one
`git log` away.

The export is a command plus a manual push, and it was verified on a dry run before anything was
made public. The price, decided with the approach, is that later public updates are snapshots
rather than history.

**2026-09-08.** The export above ran once, to produce this repository from the development one;
no second export has followed it. Recorded here from the archived repository, which is private
(`ievgen-borysenko/ask-your-library-dev`) and not something a reader of this tree can check
directly: its final commit is `ef92368` (2026-09-08), and that commit's own subject says the
repository became the archive. What this repository does let a reader check: its first commit,
`945e549` (2026-09-08, `git log --reverse` to find it), is the export. Since that date this
repository is developed directly: every change lands as a pull request against `main`, gated by
the checks the branch ruleset requires ("Automated checks" in [`SECURITY.md`](../../SECURITY.md)),
and no allowlist is maintained for a file added after 2026-09-08 — a new path ships because a
reviewer and the ruleset's checks let it, not because an earlier list named it. What remains true:
CI's secret scan on every pull request and push to `main`, and the audit of the built tree —
commit identity, notices, resolvable links, no AI names — run against a fresh clone before any
change to this repository's visibility. What the fail-closed export tool no longer guards: the
marker-file, symlink and repo/home refusals and the check that every allowlisted path still exists
ran once, at that export, and do not run again for anything added since — nothing in this
repository's own checks re-derives or verifies an allowlist, so a new file's presence is gated by
review and the ruleset, not by that tool.

## ADR-012: Widen what `observe` sees — 1,200 to 2,500 characters per search hit

Status: **superseded by [ADR-025](#adr-025-the-chunk-is-the-observation-window-and-a-chapter-read-reads-around-the-match) (2026-09-17)**; accepted, measured and merged on 2026-09-06.
The number it chose is still the number (`SEARCH_HIT_CHARS` = 2,500) and the measurements below
still stand; what is superseded is the decision's *shape*. This record treated the window as a
knob over a chunk it could not reach, and named the alternative it did not build — "a window
centred on the matching span instead of the head of the chunk". #28 measured the consequence:
90.3% of transcript chunks were longer than this window, so the retriever was ranking text the
model never read, and widening the knob could not fix what the chunker had already cut. The
chunker and the window became one decision instead, and the alternative this record declined is
what a chapter read now does.

`SEARCH_HIT_CHARS` becomes a configuration knob and its default rises from 1,200 to 2,500
characters. Measured on the core set at 1,200 / 2,500 / 4,000, one run each: provenance clean at
all three, behaviour 12/12 at 1,200 and 2,500, mean cost per question +9% at 2,500 and +32% at
4,000, where the behaviour row read 11/12 because of a scorer artefact, not a changed answer. The
alternative that stayed unbuilt was a
window centred on the matching span instead of the head of the chunk, which needs the hit offsets
from both retrievers; at +9% for the simple constant it was not worth the machinery.

Against the acceptance the decision was written with: c03 names both Madame Coquenard and Madame de
Chevreuse from 2,500 characters up — met; c06 is not a window problem, its answering passage is in
no window at any size, and it moved to the coverage and drill-down track — not met. The three
window runs stay in the development history and are not among the exported reports; what the change
does is visible in the tagged pair, [`2026-09-05-v0.1.0-core.md`][v010-core] at 1,200 characters
and [`2026-09-07-v0.2.0-rc1-core.md`][rc1-core] at 2,500, where it is measured together with
ADR-013.

## ADR-013: A book filter after clarify and a deterministic coverage gate

Status: accepted in its second variant (2026-09-06); the first variant was measured and rejected;
amended 2026-11-01 (#163).

`library.search` takes a `book` filter, so that after a resolved clarify the retrieval itself is
limited to the chosen book, and `reflect` spends one extra search before it may stop with evidence
for at most one book: in identify mode the planner's next queued query, in answer mode a look
inside a second book the question names. The gate is spent after any clarify. The first variant
probed the most-hit book of the window that the evidence had never touched; measured, it fired four
times and picked a noise book every time, for a structural reason — a book the window never held
cannot be offered by anything derived from the window. Prompt-only tuning had already been measured
with no effect.

Against the acceptance: c09 and h22 offer the right second candidate and honour the reader's
choice — met; q06 still never asks, and the other side of h17 is retrieved by no query at all —
not met, and both stay in [`docs/backlog.md`][backlog]. The gate costs a step where it fires:
+24% per core question and +21% per extended question over the 2,500-character baseline in the
runs of 2026-09-06, and, measured together with ADR-012 on the `v0.2.0-rc1` tag, +39% per core
question and +57% per extended question against v0.1.0
([`2026-09-07-v0.2.0-rc1-core.md`][rc1-core], [`2026-09-07-v0.2.0-rc1-extended.md`][rc1-extended]).
The four runs that measured the gate on its own stay in the development history.

**Amended 2026-11-01 (#163):** the gate also gets its one chance when the model asks for a search the
run already made and no unrun query is queued to take its place, and a candidate whose search the
run already made (the same query in the same book) is passed over for the next one: the next queued
query in identify mode, the next uncovered named book in answer mode, so a book the plan named and
the first step already searched does not cost the comparison's other side its probe. With no
candidate left the gate has nothing to force, and the loop stops with "no new query" rather than
repeating a search.

## ADR-014: A small ablation on the core set

Status: accepted (measured on 2026-09-05, the harness merged on 2026-09-06).

Run the twelve core questions under five conditions — the model with no library at all, one
retrieval followed by one answer, the loop restricted to cards, the loop restricted to transcripts,
and the shipped loop — once each, scored by the unchanged agent-eval harness, and publish one
table. The guard written into the decision was to keep it that comparison and not let it grow into
a matrix over every question and every knob.

The result is the most uncomfortable number in the project: on answer content the full loop is not
better than the model's own memory for these twelve famous classics — 9 correct / 1 incorrect / 2
incomplete in both conditions, by an AI pre-check of every answer against the golden notes, not by
the reader, whose per-question checkboxes in the report are unticked — while behavioural
compliance goes from 6/12 to 12/12, the refusal holds where the memory condition narrates a book the
library does not have, and the clarify
interrupt exists only in the loop, at roughly 6.8 times the cost of answering from memory.
Provenance comes from the extraction-and-validation contract, which this run did not separate from
the loop. The consequence for how the project describes itself is in the README: grounded, refuses,
verifiable — not more correct. Full table and per-question reading:
[`2026-09-05-ablation-core.md`][ablation].

## ADR-015: Generic local ingest — `ayl-add <folder>`

Status: accepted (2026-09-06, with two rounds of fixes).

A folder of `.txt` / `.md` files becomes a queryable index without editing Python: the book key
from front matter, a standalone first title line or the file name; chapters from Markdown headings
or the prose heuristic; then the demo pipeline's own chunking, embedding, staged publish, FTS
rebuild and index stamp, so a private library is indexed exactly like the demo corpus. The
alternative was to document the table contract and leave the ingest to the reader, which would have
left "your own library" a claim the repository did not support.

Acceptance was met on a smoke test: two files, local embeddings, one paid question answered with
its quotes confirmed. The review rounds are the more useful part of the record — symlinks are never
followed, a table with no fingerprint is refused rather than stamped after the fact, a row key
carries a digest of the book key so two titles that reduce to the same ASCII slug stay two books,
an update is a staged rebuild with a single publish, and a missing cards table became a supported
shape with a visible notice instead of a silent degradation.

Two of those are **partly superseded by ADR-024** (2026-09-17). An update is no longer a staged
rebuild with a single publish: it is a per-book delete-and-append keyed by a minted `book_id`, and
the staged publish survives only for the first build of a table and for the demo corpus. And the
row key's digest is no longer what a re-ingest matches on. The digest still does the job it was
added for — two titles that reduce to the same ASCII slug stay two row keys — but a key derived
from title and author is exactly what a correction changes, so identity moved to the ledger.

A later audit closed two more defects in the splitter: duplicate section names, and short real chapters and the text before the first
heading disappearing without a word. One limitation is documented rather than fixed — a `CHAPTER I`
that repeats across volumes in one file is read as a contents line and merged into the section
above it, reported, never lost.

## ADR-016: The catalogue path — what the library holds is answered by code

Status: accepted (2026-09-08). Written out in full in [`016-catalog-path.md`](016-catalog-path.md).

`plan` gains a third mode in which it only names an operation (`count`, `list`, `has` a title,
`by_author`); code reads the distinct book keys of the index tables, validates the operation,
resolves a title or an author against that list and formats the answer, so the number in an answer
is the length of the list under it and nothing can be listed that is not in the index. The question
that forced the decision was the owner's first question to the web UI: fourteen titles under a
heading that said seventeen, of thirty-three, after four searches and ten model calls, with every
"quote" confirmed — a green badge over an incomplete answer. A prompt-only fix leaves the count
with the model; a regex router before the model is brittle across two languages and follow-ups.

Catalogue questions now cost one model call and no search step, and the answer is exhaustive by
construction for what the index holds. The catalogue set scores 10/10, its six catalogue items
costing $0.0136 together ([`2026-09-09-catalogue-set.md`][catalogue-set]), and a core run on the
same commit leaves the research loop where it was: 11/11 behaviour, 48/0/0 quotes, $0.0519 mean per
question against $0.0488 on `v0.2.0-rc1` ([`2026-09-09-catalogue-branch-core.md`][catalogue-core]).
Exhaustive content questions ("which of my books mention London?") are explicitly not covered by
this path and stay best-effort in the research loop.

## ADR-017: One passive observer of every JSON model call

Status: accepted; recorded 2026-09-16, after the fact (the seam itself landed on 2026-09-15 with the
plan-replay harness, ADR-010's fourth amendment).

`llm.JSON_CALL_OBSERVER` (`llm.py:442`) is one optional module-level hook that `ask_json` hands a
finished record of every attempt: the role, the attempt number, the system and user messages, the
raw reply, and the reason it was not JSON. Every attempt, not every successful one — the malformed
first reply of a retry is recorded (`llm.py:501-503`), and so is a call that never came back at all,
from the exception path before the bare `raise` (`:492`), because a timed-out planner that leaves no
record cannot be told from an item nobody ran. It cannot change what a call returns: it is given a
dict and nothing reads what it gives back, and `_observe_json_call` (`:451-459`) logs its own
failure instead of raising, since a recorder must never turn a paid run into a failed one. Nothing
in the application installs one; only the eval harness does, saving and restoring the previous value
around a run (`eval/plan_recording.py:381-382`, `:399`). A plain global rather than a `ContextVar`:
the only installer runs one question at a time in one thread, and the web UI, which serves
concurrent sessions, never installs one.

The alternatives were to thread a recorder argument through the nodes, which stops the measured code
from being the shipped code — the one thing the replay harness exists to guarantee; to keep a copy
of the node under `eval/`, which is a hundred lines of post-processing drifting away from the
original; and to monkeypatch `llm.ask_json` from the harness, which works but leaves the patch
re-implementing the parse, so a replayed reply would be read by code the live run never ran.
`json_object` (`llm.py:408-426`) is split out of `ask_json` for that same reason: a replay parses a
recorded reply with exactly the function that parsed it live.

What it buys is observing shipped code without forking it — the seam the free plan replay rests on.
What it costs is a rule that is easy to break silently: **a model call is recordable only if it goes
through `ask_json`**. `plan`, `observe` and `reflect` do (`nodes.py:147, 443, 506`); `synthesize`
calls `llm_invoke` directly (`:641`) and is in no recording, and any node added later that reaches
the model another way will be missing from every recording without anything saying so. One observer,
one installer, no chain: a second consumer needs a registry or a `ContextVar`, and that is a
decision to take then, not a shape to build now.

## ADR-018: A scripted backend behind a two-variable, refuse-loudly gate

Status: reserved, 2026-09-16 — to be written when the code is next touched.

The web UI's test seam installs a scripted backend only when a script path and a spelled-out
confirmation are both set, refuses outright when either name is a key in a `.env` file Chainlit has
already loaded, exits rather than half-installing, and prints a banner to stderr when it is armed
(`fake_backend.py`, called at `src/ask_your_library/ui/app.py:53` before the imports it replaces):
two variables reduce
accidental activation and the dotenv check rejects the one activation path nobody chose, but the
gate reads `os.environ` and cannot tell an exported variable from an inherited one — a process that
inherits both is armed (the environment is read at `fake_backend.py:123`), and anything able to set
them in the server's environment can already run code as the server (`:26-28`).

## ADR-019: The egress claim is enforced by an audit hook in the test process

Status: reserved, 2026-09-16 — to be written when the code is next touched.

"Nothing leaves the machine" is a claim about connection attempts, so the test process installs
`sys.addaudithook` as its floor — patches on `socket` miss `_socket`, by-value imports and UDP —
with one transport layer above it on both installed httpx distributions and every attempt recorded,
loopback included (`tests/egress_guard.py`), which keeps `src/` exactly as it ships.

## ADR-020: `_index_meta` fingerprints the embedder and nothing else

Status: accepted; recorded 2026-09-16, after the fact (the stamp is as old as ADR-002, the refusal
came with ADR-015).

`_index_meta` holds one row per index table with five fields — `table`, `backend`, `model`, `dims`,
`created` (`index_meta.py:21-29`), the first of them the key the row is looked up and replaced by —
written by ingest and checked the first time a table is opened in a process. `check_index`
(`:46-63`) compares the configured embedder against the vector width first and the stamped model
second, and the two cases it distinguishes are not treated alike.

A **stamp that is absent** is accepted: the dims match, an info-level line is logged, the search
proceeds (`:55-59`), because indexes built before fingerprints existed must keep working. A
**stamped model or a width that disagrees** with the configured embedder is fatal on read, not a
warning: `library.open_table` raises on it, once per table per process (`library.py:57-65`), and
preflight reports the same string as an `index_mismatch` problem before an interface starts
(`preflight.py:214-216`). On the write side `ayl-add` refuses both — the mismatch and the missing
stamp (`add_folder.py:348-378`) — because an unstamped table would let a partial write mix two
embedding models and then stamp the whole of it with the model that wrote only some of it; the
refusal names the three ways out (stamp it, rebuild it, or point `LIBRARY_DB_PATH` elsewhere).

No fingerprint at all was the state before ADR-002 and is the failure this exists to prevent:
another model of the same width degrades retrieval silently, with nothing to see. Checking dims
alone is the cheap half of that — 1024 is bge-m3 and several other models. A full manifest of
everything that shaped a table — chunker, splitter version, schema, source digests — was rejected as
more than could be kept truthful at the time, and it is still the direction.

So the row answered exactly one question, "which embedder built this table", and answered it before
a search rather than after a bad answer. It could not answer which chunker or which schema: after a
re-chunk (#28) a half-rebuilt index is a mixed index nothing can detect, and nothing recorded which
files were requested at all. #27 was to extend the row with `chunker` and `schema_version`, and the
policy decided for it — recorded here before the change, so the change would start from it — was
*warn on read, refuse on write*: a chunker or schema that disagrees degrades retrieval rather than
breaking it, and refusing on read would invalidate an index that took about half an hour to build,
while a write that mixes two chunkers cannot be undone at all. That is deliberately **not** the
embedder's rule above, which is fatal on read and stays so. `created` is there for a human reading
the table; no code routes on it.

**Amended 2026-09-17 (#27): the policy above is implemented, in these words.**
ADR-024 added the two fields; this is what now acts on them.

*What counts as a mismatch* (`index_meta.version_mismatch`): a stamped chunker that differs from
the one belonging to that table's KIND — `chunking.CHUNKER_VERSION` for a transcripts table,
`CARD_CHUNKER_VERSION` for a cards table, because a card is cut on its `## section` headings and
never by the sentence packer, and one constant for both would make the packer's next bump refuse
card writes over a change that did not touch cards — or a stamped `schema_version` HIGHER than
this code's, an index written by a newer release. Two things deliberately do not: an **older** stamped schema, which is
the migration this project actually performs (ADR-024 added `book_id`/`book_rev` to existing tables
in place, and the next `ayl-add` migrates and re-stamps), and would otherwise warn every reader of
every index built before the last release about something the next ingest fixes; and an **absent**
chunker — empty, or the ledger's `legacy` — which means nobody recorded it, and inventing a
disagreement out of an absence is what `legacy` exists to avoid.

*On read*, one warning line naming both values and the way out, logged once per table per process
in `library.open_table` and shown by preflight as a **notice**, not a problem: the interfaces
start, the index answers from the chunks it holds. *On write*, `ayl-add` refuses before it embeds
or deletes anything — and before it RECOVERS anything: both checks are reads (`read_index_meta`
never recovers, and takes a staged fingerprint table read-only), so they run ahead of
`recover_staging` and a refused run promotes and drops nothing on its way to saying no (`refuse_chunker_mismatch`, beside the embedder's refusal), and so does the
demo corpus's `--book` upsert — but **not** its full rebuild, which replaces every row and is
therefore the repair rather than a mix. `--doctor` reads every stamp out whether or not it
disagrees, because it is where somebody looks *before* an upgrade, and exits non-zero on a
mismatch.

*And the half a refusal cannot supply*: a refusal that names no way out is a dead end, and a plain
`ayl-add <folder>` over a mismatched index hits the same refusal again — which left deleting the
index directory by hand as the only remedy, mentioned nowhere. So `ayl-add <folder> --rebuild`
drops the table and re-indexes: the one write that is not a mix, and the only one a refusal can
honestly recommend. It keeps the `books` ledger, because re-minting the ids would turn every book
into a new book — the defect ADR-024 exists to prevent, arriving by the back door — and it names
the books it does not cover, whose rows went with the table, putting them back to `requested`.
Because a rebuild discards what it replaces, `--rebuild` requires `--backup <dir>` in the same
command or an explicit `--force`, and a failed backup stops it. `ayl-add --backup` copies the
index directory and the chat database with a manifest (the stamps, the row counts, a sha256 per
file), taking the ingest lock and finishing any staged rebuild first; `--restore` verifies that
manifest before it puts anything back. The remedy sentence is one constant, so the warning and
the refusal cannot drift into recommending two different things.

*The chat database got the same pair* (#27's second bullet): a `schema_version` row written into
`chat.db` itself, and a startup check of the columns the web chat's schema declares against the
columns that are there. `CREATE TABLE IF NOT EXISTS` leaves an older table exactly as it was, so the
failure it prevents is an insert naming a column that does not exist, mid-question, as an SQLite
error in a log. A warning, not a refusal, and for a reason the index policy does not have: the
remedy is to move the file aside, and that throws away every past conversation.
See [`docs/upgrading.md`](../upgrading.md).

## ADR-021: The action channel is a reserved string marker in `current_query`

Status: accepted; recorded 2026-09-16, after the fact. The typed channel is deferred: it was
#25's, and is now issue #111, with ADR-022's records for `history`.

One state field carries both "search this" and "do this". `reflect` may write three reserved markers
into `current_query` — `__chapter__|book|section` (`nodes.py:547`), `__book__|key|query`, the
coverage probe of ADR-013 (`coverage.py:70`), and `__clarify__` (`nodes.py:564`) — and `act`
dispatches on them by prefix and arity: `is_loop_marker` is "starts with `__`" (`state.py:6-11`),
the marker is split into exactly three parts, and one with fewer is acted on by nobody — no hits, a
note in the scratchpad, and the dry step counted (`nodes.py:321-371`). The same strings are read by
the router (`route_after_reflect`, `:601`) and rendered as steps by the CLI (`cli.py:101-107`), and
the contract is written out in the runner's docstring (`runner.py:29-30`). Only `reflect` writes
one, and it does so from a decision read against a schema — `read_chapter` with a `book` and a
`section` that are both strings, or the read is downgraded to "enough" (`nodes.py:523-547`): model
output driving an action is the design, not a leak. What the guard prevents is narrower and worth
stating exactly: a *planner query* that looks like a marker is dropped before it can be run
(`is_loop_marker`, `nodes.py:210`), and the fallback strips leading underscores from the reader's
own question (`:213`), so no marker string can be injected into the channel by planner output or by
raw user text.

Amended 2026-09-17 (#28, ADR-025). The channel gained the one thing this record says a lexical
convention is bad at: a FOURTH action, `__chapter_q__|what to look for|book|section`, the same
chapter read carrying what the model is looking for. Two rules came out of building it, and they
are the cost this record predicted, paid. **A new field cannot be recognised after the section**,
because a section name is the book's own words and any trailing sentinel can be spelled by a
heading — a chapter called `Weird|q=evil query` would otherwise have handed `act` a read query
nobody wrote and a section the index does not hold. So the presence of a query is carried by the
marker NAME, which nothing but `bookkey.chapter_marker` writes. And **every component is escaped**
(`%` and `|` percent-encoded, decoded once in `act`), because a book key may contain the separator
too and a split would have moved half the book into the section, looking the chapter up in a book
the catalogue does not have. The parse moved into `bookkey` beside the construction, which is
where the typed channel will replace both.

A typed channel — a second state field holding `{"kind": ..., "book": ..., "section": ...}`, or an
enum beside the query — was the alternative, and the reason it was not taken is that the marker was
the cheapest way to add an action to a loop whose one conditional edge already routed on this field
and whose every consumer (the graph, the runner, both interfaces, the eval harness) already read it.
Keeping the string but validating it against an enum of prefixes was considered and is half a
decision: it catches a typo, not the arity.

The cost is a lexical convention doing a type system's work. The guard in `plan` exists only because
the channel is untyped; the parse is a `split("|", 2)` in one node and a `startswith` in four files;
a fourth action means one more prefix and one more arity to remember in all of them; and a question
that genuinely begins with `__` is quietly rewritten before it is searched for. None of that buys or
costs behaviour, which is why the change is deferred rather than scheduled: the typed channel goes
in with the next change to `reflect`, and this record exists so that change starts from a decision
instead of a discovery.

## ADR-022: Conversation memory and the scratchpad are free text

Status: accepted; recorded 2026-09-16, after the fact. Deliberate for the scratchpad, accidental for
`history` and kept. The open half — `history` as records — is issue #111, with ADR-021's typed
channel.

`history` is a `list[str]`, one string per turn, `"Q: … A: …"` with the answer cut at 500 characters
(`runner.py:88-99`); it enters the state as text (`state.py:16`, `runner.py:72-86`) and the planner
and `synthesize` read it as text. The one exception is the shape ADR-016 forced: a catalogue answer
is kept as its operation and counts, never as the titles. The web UI does not hold that list across
a restart — `on_chat_resume` rebuilds it from Chainlit's persisted chat steps
(`src/ask_your_library/ui/app.py:658-706`), pairing a user message with the assistant message after it, skipping badge HTML by its `<div` prefix
and the welcome message by its first words, un-escaping what was escaped for rendering, and reading
the catalogue shape from the message's metadata. The scratchpad is a Markdown log written per step
(`nodes.py:412`) that no code parses, stated where it is written (`:400`): ADR-004 removed the
parser that used to confirm quote badges by substring-matching this file.

Records for both — a turn object for the memory, JSONL for the scratchpad — is the obvious
alternative, and it is right for one half and wrong for the other. For the scratchpad, free text
*is* the decision: a log a human reads and no code may depend on is exactly what ADR-004 bought by
taking the parser away, and a parsable scratchpad invites the coupling back. For `history` it is
worth doing and unbuilt. Persisting the runner's own history beside the chat thread was the other
candidate for the resume path and adds a second store to keep consistent with the one Chainlit
already keeps.

What the scratchpad decision buys is that nothing can quietly start depending on a debug log again.
What the `history` one costs: memory whose only structure is a prefix cannot be filtered, counted or
redacted by code, and the resume path reconstructs meaning from rendered output, so it is coupled to
how answers are drawn — a new message type that looks like an assistant answer joins the memory, and
the two exclusions are prefix rules a change in rendering breaks silently. Records for `history` are
deferred to the next change of the web resume, because that reconstruction is the reader that would
have to change with them. The 500-character truncation is a chosen number, not a measured one.

## ADR-023: Retry and timeout policy belongs to the application, not the SDK

Status: reserved, 2026-09-16 — to be written when the code is next touched.

The model client is built with `max_retries=0` and one client per attempt, so a deadline cap is
recomputed rather than sampled once and reused by every retry; what is retryable, how long the wait
is, and which regime a call runs under are decided once per call in `llm.py`, and `synthesize` is
never capped — dense reasoning that today is recorded only in docstrings.

## ADR-024: A book ledger with a minted id; `ayl-add` updates one book at a time

Status: accepted (2026-09-17). Partly supersedes ADR-015; completes half of what ADR-020 left to
#27.

A book was a derived string and its row key a digest of that string (`bookkey.slug`), so a
corrected `author:` indexed a second book and deleted nothing — ADR-015's own recorded
consequence. `ayl-add` published by staged full rebuild because LanceDB OSS has no rename; the FTS
index was rebuilt whole every time; `_index_meta` carried no chunker or schema version, so a
re-chunk (#28) would leave a mixed index nothing could detect; and nothing recorded which files
had been *requested*, so "which of my books did not make it in" had no answer at all.

**Decision.** A `books` ledger table beside the index tables: `book_id` minted once and never
derived, `key`, `title`, `author`, `source_ref`, `sha256`, `chunker`, `embedding_model`, `status`
(requested / indexed / failed), `error`, `requested_at`, `indexed_at`, `rows`, `fts_seconds`. Its
API is `resolve` / `begin` / `commit` / `fail` / `missing` / `diff`.

**Which book is this?** `resolve` adopts an existing id on two signals and refuses to on a third,
and the order is the part that had to be got right. (1) **The key.** `Title — Author` is what the
reader sees and what the agent cites, so a book that still answers to its key is that book,
whatever happened to its text. (2) **The source.** Failing the key, the file at the same path in
the same folder is the same book whose metadata was corrected — which is the case the derived row
key could never express, and the whole point of the issue. `source_ref` is
`local:<folder digest>:<path inside it>`: the folder is in the reference because one index can be
fed from several folders, and without it a `notes.md` in a second library would be the first
library's book — and, worse, `--prune` run on either folder would delete the other's. (3) **The
digest adopts nothing.** A sha256 match alone is reported and not acted on: a byte-identical copy
of a book under another title would otherwise take over the first book's id, and its next write
would delete the first book's rows — a loss the staged rebuild this replaces could not produce. The
digest is of the book's TEXT, taken after the front matter and any title line are off it, because
correcting `author:` rewrites the file and changes nothing about the book.

One edge is left deliberately unresolved and is tested as such: when the key comes from the FILE
NAME, renaming the file changes the key and the path at once, and nothing remains to tell "I
corrected the author" from "I added another copy". That is indexed as a second book and the first
is reported as vanished, which `--prune` clears — a visible extra book being much the better
failure than a silent takeover. `ayl-add` becomes a per-book
delete-then-append keyed by `book_id`, with the ledger row written before and after and a recovery
pass at the start of every run. Rows carry `book_id` **beside** `note` for one release, so every
chunk id stays byte-compatible. `_index_meta` gains `chunker` and `schema_version`; readers
tolerate their absence and nothing refuses on them here. The version is derived from the stamped
table's own columns rather than asserted, because a version is a claim about the rows and a stamp
that claims what the rows do not have is worse than no stamp — it is what the refusal added in #27
acts on (ADR-020, amended 2026-09-17).

**The alternatives.** *(A) The staged rebuild as it was* — crash-safe and simple, but it has no
identity at all, which is the actual defect; the cost argument for replacing it turned out to be
weak (see the measurements below), the correctness argument did not. *(B) Per-book upsert keyed by
the derived slug* — cheap, but a corrected author still orphans rows, and the delete-then-add is
not transactional either, so it buys the new failure mode without buying the identity. *(C)
Ledger + per-book upsert with recovery* — chosen: the ledger is what makes an interrupted upsert
recoverable, which is the argument for identity **before** incrementality. *(D) A separate SQLite
metadata store* — rejected: two stores to keep consistent, and everything else already reads
LanceDB.

**What it was measured to buy, and what it was not.** Two numbers were taken on the built demo
corpus (7,285 transcript rows, M3 Pro) because the backlog asked for them before anything was
replaced. The **FTS rebuild is 0.8 s** — about 0.1 ms a row — so it stays whole, and an
incremental merge (#33) is not worth its complexity at that price. The **staged full rebuild is
0.2 s**, against 0.01 s for a per-book delete-and-append of one 59-row book. So at demo scale the
publish was *never* the cost the review supposed it was, and the honest claim for the per-book
path is not speed: it is that a correction renames instead of duplicating, that an interruption is
visible, and that "which of my files did not index" has an answer. The cost argument returns only
at a library an order of magnitude larger, and it has not been measured there.

**Consequences.** Easier: re-ingest, correction, upgrade, and the folder diff (`--dry-run`), with
a vanished file reported and deleted only under `--prune`. One rule the whole change is held to:
**recovery is a write.** The fingerprint table gained a staged rebuild of its own here, and
recovering it happens at the start of an ingest and nowhere else — a reader that recovered would
race the ingest that is mid-widening, and `read_index_meta` runs before every search. Readers
tolerate the staged copy instead and read it where the live table is missing. It is the same rule
`doctor` is held to, from the other side. Harder: two writes per book that must
agree, so a **stale ledger is a new class of failure** — reconciled by `ayl-add --doctor`, which
reports six shapes of drift and repairs none of them, because a check that rewrites what it checks
is not evidence. The crash window moved rather than closed: between the delete and the append one
book is absent, which the recovery pass finds on the next run. What that pass may NOT do is infer completion from rows
being present: `begin` marks a book `requested` before its text is embedded, so a crash there
leaves a full set of perfectly good, perfectly stale rows. Each row therefore carries `book_rev`,
the revision of the book it was built from, and recovery compares it with the revision the ledger
recorded — equal, the append landed and only the ledger write was lost (one book is one
`table.add()`, committed as a unit); unequal, absent or mixed, the book is re-indexed or reported
`STALE`, never marked indexed.
The catalogue keeps reading the index tables and not the ledger, or ADR-016's "the count is the
length of that list" weakens into a history of ingests.

**The gate.** Book identity moved into one module (`bookkey.py`) in the same change, and the risk
of that move is silent: a `slug` that differs by one character makes a delete match nothing. So
the exact keys, row keys and chunk ids of both ingest paths were frozen from the code as it stood
before (`tests/fixtures/book_identity.json`, generated at `b2157cb`) and checked against the built
index: all 35 book keys and all 1,228 chapter-level chunk-id prefixes reproduce exactly.

*Re-scoped 2026-09-17 (ADR-025).* Half of that gate could not survive a re-chunk and was never
going to: a chunk id ends in the chunk's position inside its section, so packing to 2,400
characters instead of 4,000 renumbers ids that are already in an index. The fixture was
regenerated deliberately with the chunker bump, every `ayl-add` case going from 2 chunk ids to 3,
and the fixture now records the chunker that produced it — an id that moves without a version bump
fails the gate, which is the mixed index #27's policy refuses. The byte-compatibility CLAIM is
narrowed to what can hold: the book keys and the row keys, which are what a delete matches by, and
which are byte-for-byte what they were.

**Still open.** A book backfilled from a pre-ledger index records neither a digest nor a file, so the
first correction after that upgrade still mints a second id — `--doctor` reports the pair. The
cards table is joined to the transcripts table by the book key string alone; no card row carries a
`book_id`, and the ledger does not reconcile the two corpora — `--doctor` says so in its report
rather than leaving it to be discovered, and `--prune` keeps a card whose book it removes rather
than deleting from a table `ayl-add` never writes. And the per-book write is visible to a concurrent reader:
see `known-limits.md`.

## ADR-025: The chunk IS the observation window, and a chapter read reads around the match

Status: accepted (2026-09-17). **Supersedes ADR-012**; amends ADR-005's second paragraph.

Two numbers decided how much of a retrieved passage the model ever saw, and nothing related them.
The chunker packed transcript chunks to 4,000 characters; `observe` read `SEARCH_HIT_CHARS` =
2,500 of a hit. Measured on the demo corpus as it stands: **7,285 chunks, median 3,922, the
longest 10,778, and 90.3% of them longer than the window** — so the retriever ranked, and the RRF
fused, text that was then cut off before the model read it. The 10,778 came from raw Whisper
output, where a "sentence" the splitter cannot end is the whole of a passage of speech: the
longest in the corpus is 10,140 characters. One scale up, the same defect: a chapter read took the
first 12,000 characters of the chapter, and **62% of the corpus's 1,245 sections are longer than
that** (median 14,804, the longest 245,244), so a question about the end of a long chapter was
answered from its beginning.

**Decision, in two halves.**

*(A) For search, the chunk and the window become one decision.* `TRANSCRIPT_TARGET_CHARS` drops to
2,400 — under the window, with room for the sentence-level overlap a chunk carries from its
predecessor — a "sentence" with no punctuation in it is broken on whitespace at 2,000 characters
rather than packed whole, and the length the packer counts is the length of the string it returns,
joining spaces included (a chapter of one-word lines used to pack to a "target" of 2,400 and come
back a quarter longer). `CHUNKER_VERSION` becomes `sentence-pack-2`. Measured on the 35 prepared
demo texts: **11,282 chunks, median 2,304, the longest 2,400, 0% over the window**, at +55% rows.
`SEARCH_HIT_CHARS` stops being a knob worth turning: there is no chunk tail left behind it to
reveal, and lowering it would cut text out of a chunk the retriever ranked whole.

*(B) For `read_chapter`, the window is cut around the match.* `reflect` may say what it is opening
the chapter for (`looking_for`); `act` reads the chapter as far as `CHAPTER_SCAN_CHARS` (120,000 —
1,242 of the 1,245 sections whole) and cuts a `CHAPTER_HIT_CHARS` window around the best lexical
match inside it, scored by how many DISTINCT words of the query a run covers, then by its per-term
occurrence counts compared rarest-first, then by the shorter run, then by the earlier one. No
stop-word list: the library is not one language, and the key prices a common word rather than
banning it — one word out of several for coverage, and rarest-first so that its repetitions cannot
decide between runs that cover as much. A request that names no query, and a query whose
words the chapter does not carry, get the head of the chapter exactly as before — nothing is
invented in place of a missing field, and a window centred on the wrong words is worse than an
honest beginning. What the window leaves out is said in band at both ends, because a passage from
the middle of a chapter read as its opening is a new way to be wrong. The limit of a lexical aim,
measured on the 19.09 runs (#81): a passage that answers without spelling the query's word is not
a candidate at all (`cannibals` occurs three times in its section, none near the answer). Choosing
the window by the retriever instead — the section's own chunks ranked against the question, centred
on the top chunk or covering the top five — was measured on the same replay and rejected: 0 to 2 of
7 anchors against the lexical aim's 4, because inside one section the ranking itself puts the
answering chunk deep in the list (17th of 33 for the execution passage), which no window rule over
it can repair.

**Why B is not also the answer for search, and why A had to come first.** Reading around the
matching span at retrieval time needs the offsets of what matched, and neither retriever returns
them — LanceDB's vector search returns a distance and BM25 a score, not a span — so the span would
have to be recomputed in Python over every hit, with a heuristic, against a ranking that used
different text. Re-chunking costs a rebuild once and removes the problem instead of papering over
it. And A had to wait for #27: without a chunker stamped in the index, a re-chunk would have left
a mixed index nothing could detect (ADR-020, ADR-024).

**The constraint B is written under, which is the whole of its risk.** The window IS the
provenance haystack. ADR-004 guarantees that a quote is a contiguous run of the passage it is
pinned to, and that guarantee rests on `act` and `observe` cutting one string the same way
(`per_hit_limit` then, by hit count; since 2026-11-09 `step_hit_limit`, by the step's action, read
off the same `current_query` in both). So the window is computed ONCE, in `act`, and the text it produces is what goes
into `hits_log`, the scratchpad and the observe prompt; nothing downstream recomputes it. A window
recomputed in `observe` — or later in `validate`, over a chapter that has since been re-ingested —
would turn quotes honestly copied out of one window into quotes broken against another, which is
the exact failure the provenance check exists to report and would then be manufacturing.

**Alternatives.** *(A′) Leave the chunker and widen the window to 4,000* — measured for ADR-012:
+32% cost per question and no behaviour bought, and it leaves the audio chunks (10,778) outside a
window at any size anyone would pay for. *(B′) Return offsets from the retrievers* — not available
in the API, and a hand-rolled span over BM25's tokenizer would be a second, undocumented notion of
"where the match is". *(B″) Fall back to the question when the model names no query* — rejected:
the question is not what this chapter is being opened for, and a wrong centre is a silent
regression where a head cut is a known one. *(C) A cursor: read the next 12,000 characters on a
repeat request* — the repeat guard exists (`stop_chapter_again`) and this would need it to become
state; worth revisiting if reads start naming what they are looking for and still missing it.

**How the read query reaches `act`.** On a marker of its own,
`__chapter_q__|what to look for|book|section`, with every component percent-escaped and decoded
once in `act` — the rules and the two ways of getting this wrong are in ADR-021's amendment.

**What else the re-chunk moved.** Two numbers were sized for chunks that no longer exist.
`CHAPTER_ROW_CAP` is a length of text expressed in rows — 1,000 rows reached about 3.6M characters
of one section when a chunk advanced the text by 3,600; at 2,160 the same reach is 1,667, so the
cap is raised to 1,700 rather than left to tighten silently, and a query that comes back at it is
counted into the eval report instead of only logged. And the report itself now carries three counts
per question — chapter reads, reads that named what they were looking for, and reads whose window
moved off the head — because whether the model fills the optional field at all is otherwise
invisible, and a read path that never aims cannot be told from one that aims and misses.

**Consequences.** Every existing index is one release behind the chunker: it answers, warns on
every read and refuses the next write until `ayl-add <folder> --rebuild --backup <dir>`
([upgrading](../upgrading.md)). Chunk ids are renumbered by the re-chunk, which is deliberate and
recorded — `tests/fixtures/book_identity.json` was regenerated with the chunker that produced it
frozen beside it, and book keys and row keys are byte-for-byte unchanged. The row count grows by
about 55%, which moves a real library toward the ANN trigger #33 names. `reflect`'s prompt gains
one optional field. **Measured 2026-09-18** ([report][rechunk-feedback], part A): the corpus was
re-ingested at `sentence-pack-2` (11,282 rows, `--doctor` clean) and both golden sets re-run on
`qwen2.5:14b` at `--repeat 3` against the `#65` gate baseline. **It is a before/after over six
merges and not an isolated measurement of this decision** — `c79018a` → `c9e12bc` carries `#66`,
`#67`, `#68`, `#71` and `#74` alongside the re-chunk, `#67` and `#71` both touch the answer path,
and the report lists what is controlled for and what is not. What the pair shows: behaviour
unchanged item for item — 9/11 and 10/10, the same two failures, the same clarify, 10/12 titles and
10/24 facts on both sides — so nothing in that gap, the re-chunk included, moved an answer's verdict.
One row in it belongs to `#71` and not here: the items whose plan sets a retrieval book filter go
5 → 2, and a control run of `#71` on the *old* index shows the same 2. The optional field is filled
on every read (`chapter_reads_aimed` 7/7, five windows off the head), which was the first question
this record said the measurement had to answer.

**The acceptance.** Chunks over the window 90.3% -> 0 (met, on the prepared texts; the index the
re-run read holds exactly the 11,282 rows that measurement predicted, which ties the two together
without re-measuring the distribution). A free local core re-run with c03 intact, c06 reported as it
comes out, and behaviour not below the #66 gate baseline — **met**: c03 PASSES on both sides, c06
passes with `facts 0/3` on both sides and now reports a chapter read that aimed and kept the head,
and no item is below the baseline. What the re-run does not buy, and the report says it plainly:
evidence items rise 43 -> 50, which is eight more card matches (9 -> 17) against one fewer
book-text match (34 -> 33) — seven more in net, and none of it more of the books.

## ADR-026: AYL_HOME is the home of everything built on this machine: the index, the scratchpads, the chat database, the private shelf

Status: accepted (2026-09-25, #30). The number was reserved by #58 for "the private shelf", which
this record now covers as one case of a wider rule.

Until this, what the project builds for a reader had three defaults of three kinds. The index was
`data/lancedb`, **relative**: resolved against whatever directory the command was typed in, so
`ayl ask` from the clone and from `~` opened two indexes, and from `~` a fresh empty one that the
preflight then reported missing. The CLI's scratchpads were a relative `.scratch`, the same defect
with the retrieved passages in it. The web chat's database and auth secret defaulted to the
checkout's `.chainlit/`. #94 had already moved the web chat's app root and a wheel's fallback to
`$AYL_HOME/ui`, and the engineer's shelf's local cards were in `$AYL_HOME/cards/tech` since #58.
Both of those slices named the remaining three as one decision still to be made; this is it.

**Decision.** `AYL_HOME` (default `~/AskYourLibrary`) is where every default of what this machine
builds for the reader points, and nothing of it defaults into the working directory:

| What | Default | Explicit override | Refused inside a git work tree |
|---|---|---|---|
| the index | `$AYL_HOME/index` | `LIBRARY_DB_PATH` | yes, naming `LIBRARY_DB_PATH` |
| the scratchpads (CLI and web chat) | `$AYL_HOME/scratch` | `ASK_SCRATCH_DIR` | no |
| the web chat's app root, chat database, auth secret | `$AYL_HOME/ui`, `$AYL_HOME/ui/.chainlit` | `AYL_CHAINLIT_DIR` | no |
| local cards of the engineer's shelf | `$AYL_HOME/cards/tech` | — | yes |
| the private shelf: the reader's own books, as an index | `$AYL_HOME/index`, filled by `ayl add` from .txt, .md, .epub ([ADR-029](#adr-029-epub-is-read-with-the-standard-library-as-untrusted-input-and-drm-is-refused)) and .pdf ([ADR-030](#adr-030-pdf-is-read-through-its-text-layer-with-pypdf-in-a-child-process-bounded-from-outside-and-encryption-is-refused)); the files stay where they are, and no card is generated for them | `LIBRARY_DB_PATH` | yes, as the index |

*Amended 2026-11-30 by [ADR-032](#adr-032-every-write-sink-is-refused-inside-a-git-work-tree-with-one-override):* the last column no longer holds. Every row is
refused inside a git work tree whatever decided its path — the default, the explicit override in
the third column, or a flag — and so are a backup destination and the demo library;
`AYL_ALLOW_WORK_TREE=1` is the one override. The table is kept as the decision of 2026-09-25.

What is **not** moved by default: the demo corpus's downloads and prepared texts (`data/raw/`,
`data/prepared/`), which `scripts/ingest_demo_corpus.py` stages in the checkout when it is run
directly. The corpus pin job in CI and every developer checkout depend on that layout, and they
are derived inputs of the checkout's own manifest, not something built for the reader. *Amended
2026-10-02 (#30, ADR-028):* a demo build `ayl init --demo` starts passes `--cache-dir
$AYL_HOME/demo/cache`, and such a run keeps both there and writes nothing under the checkout —
the committed `corpus/toc/` included, which only a direct run regenerates. Nor the committed inputs — `corpus/`,
`corpus-tech/`, the golden sets — which are versioned with the code and pinned by checksum.

**The backward-compatibility rule, for the index**, in `config.resolve_db_path`, in this order:

1. `LIBRARY_DB_PATH` set → that path, as written, always. No `AYL_HOME`, no git-work-tree check,
   no notice. It is the developer's and CI's escape hatch, and the test suite's: `tests/conftest.py`
   pins it per process. (A blank value is unset; `Path("")` was the working directory itself.)
   *Amended 2026-11-30 by [ADR-032](#adr-032-every-write-sink-is-refused-inside-a-git-work-tree-with-one-override):* "no git-work-tree check" no longer holds. The
   path is still obeyed as written, and is then refused inside a work tree like the default, as an
   index named with `--db` is; clause 2's is too.
2. Unset, and `<cwd>/data/lancedb` holds `transcripts_<EMBED_BACKEND>` → that index, where it is,
   and one line on stderr per process: the new default, this path, and the move as the two
   commands `ayl backup <dir>` and `ayl restore <dir>/<timestamp> --db … --chat-db …`. A
   `data/lancedb` without that table is no index this configuration answers from and does not
   count.
3. Otherwise → `$AYL_HOME/index`, created by the first write.

The chat database has a second clause of its own (`ui.launcher.legacy_chat_db`), and it is not the
index's: it is keyed on the checkout **the package runs from** (`paths.REPO_ROOT`), not on the
working directory — a wheel has none, so it never applies there — and **any** `chat.db` file in
that checkout's `.chainlit/` counts, whatever it holds; a `.chainlit/` without one, which is what
importing Chainlit leaves behind, does not. `AYL_CHAINLIT_DIR` unset and that file present, it is
read where it is, with one line when the web chat starts. **Nothing is copied, moved or deleted by the
code.** An index of hundreds of megabytes, and a reader's chat history, are not things a startup
path relocates on its own; the supported move is `ayl backup` then `ayl restore`, which verify what they
copy. **Clause 2 has a sunset: it is honoured through 0.5.x, and from 0.6.0 finding an index or a
chat database at the old place is an error naming the same two commands** (`LEGACY_DB_SUNSET` in
`config.py`, printed in the notice). It said 0.5.0 until 2026-10-02 and was moved, before any
release carried it: 0.4.0 was never tagged, so a reader upgrading from 0.3.1 would have had no
release of warning at all, and 0.6.0 is where the two old command names go as well. Nothing compared
the number to the package version, so `tests/test_db_path.py` now fails once the version reaches it
while clause 2 still answers with a path. `ayl doctor` prints which clause applied and why.

**When it is said.** The resolution is pure and runs at import, so `config.DB_PATH` keeps its name
for every module that imports it; the notice and the refusal are not at import but in
`config.confirm_db_path`, called where a command first uses the configured index — the preflight
(`ayl ask`, `doctor`, `books`, the web chat), `ayl add` / `backup` / `restore`, the demo ingest —
and once per process. `--help` and `--version` answer before any of that runs, which is the rule
`cli.main` already stated: parsing precedes any environment touch.

**The git-work-tree refusal: kept for what may never be shared, with the override named.**
`home.private_dir` refuses a folder that resolves inside a git work tree (#58). The index holds the
full text of the books it was built from — the reader's own among them — so its default goes
through that refusal, and the message now names `LIBRARY_DB_PATH` rather than only "set `AYL_HOME`
elsewhere": a developer who keeps `AYL_HOME` inside a checkout on purpose, or a Codespace whose home
is under `/workspaces`, has one line to write. The scratchpads and the web chat's state resolve
through `home.ayl_home` without the refusal, as #94 decided for the app root: they are working
files of a run, and refusing to answer a question or to start the web chat because the home folder
is under version control would be the rule applied where it protects nothing the reader asked for.
The alternative — the refusal only for never-shared content and none for the index — was rejected
because the index is exactly that content once `ayl add` has run over a private folder.

The plan for this slice (#30, 22.09.2026) recommended the other way round: keep the refusal for
the index, the scratchpads and the chat state alike, with `LIBRARY_DB_PATH`, `ASK_SCRATCH_DIR`
and `AYL_CHAINLIT_DIR` as the explicit escapes. **That was declined for the scratchpads and the
chat state**, and followed for the index. They are working files of a run, written on every
question; refusing to answer — or to start the web chat — because the home folder is under
version control guards nothing the reader asked for, and it is the precedent #94 set for the web
chat's app root. The counter-argument is real and is recorded with it: a scratchpad holds the
retrieved passages verbatim, and a chat database holds answers that quote them, so a home folder
inside a checkout can put book text one `git add` away from a commit. Both stay outside the
checkout by default; what is not enforced is the case where the reader moved `AYL_HOME` into one.
Revisit if the private shelf makes those passages the reader's own books by default. *Note,
0.5.0:* that condition is now met — the demo library is opt-in (ADR-028) and `ayl add` reads the
reader's EPUB and PDF (ADR-029, ADR-030), so the index a first run builds is the reader's own
books — and the decision is unchanged in this release; the revisit is open. *Closed 2026-11-30
by [ADR-032](#adr-032-every-write-sink-is-refused-inside-a-git-work-tree-with-one-override),* which takes the plan's side for every sink.

When only a folder under `AYL_HOME` is a symlink into a checkout — `$AYL_HOME/index` linked into
one, `AYL_HOME` itself outside — the refusal names that folder and what it resolves to rather than
claiming `AYL_HOME` does. The known
blind spot stays: a bare-repository dotfiles setup leaves no `.git` in `$HOME` and is not detected.

**Consequences.** Once no old index is left in the working directory and `LIBRARY_DB_PATH` is
either unset or absolute, the same command opens the same index from any directory; clause 2 is
cwd-dependent by design until 0.6.0, and a relative `LIBRARY_DB_PATH` is still resolved against
the working directory, as it always was. An `.env` copied from
any earlier `.env.example` carries `LIBRARY_DB_PATH=data/lancedb`, which clause 1 obeys — silently,
by design — so the changelog and the upgrade page tell the reader to delete that line;
`.env.example` now ships it commented out. `scripts/install-mac.sh` can no longer read one default
out of `config.py` with `sed`, and applies the three clauses in bash instead. The test suite pins
`AYL_HOME` next to `LIBRARY_DB_PATH`, since an unpinned one would be the developer's own folder.

## ADR-027: One precedence for every command: exported, then the project's .env, then $AYL_HOME/config.env

Status: accepted (2026-10-02, #30, with `ayl init`).

`config.py` called `load_dotenv()` with no path. python-dotenv then searches upward from the
**calling file** — the package — unless it believes it is in a REPL, when it searches the working
directory. So a console script (`ayl`, `ask-library`) read the clone's `.env` from any directory
and, installed as a wheel, read none; a `python -c` over the same code read the working directory's;
and Chainlit, which `ayl ui` starts, loads `<cwd>/.env` at its own import. The comment above the call
said "cwd or parents". `ayl init` needed a place to write a configuration that every command would
read, and there was no rule to put it in.

**Decision.** Three layers, highest first, read the same way by every entry point:

1. a variable exported in the environment;
2. the `.env` of the project the command is typed in (`config.project_env`): the working
   directory's, or a parent's up to and including the nearest folder holding a `.git` or a
   `pyproject.toml` — never above it, and with no such folder above, the working directory's
   alone;
3. `$AYL_HOME/config.env`, read after `AYL_HOME` is decided — so an `AYL_HOME` line in it is
   ignored (it is not even put into the environment, where every child process would have read
   the other folder), and an `AYL_HOME` set in the `.env` decides which home file is read;

then the defaults in `config.py`. python-dotenv never overrides a name that is already set, so
loading the two files in that order is the whole rule. `config.setting_source(name)` says which
layer decided a name, and `ayl init --print-env-resolution` prints it.

`ayl init` writes the third layer, through `home.write_private` (mode 0600, refused inside a git
work tree, never written through a link), and only when no file already chooses the mode: a
`.env` that sets `LLM_BACKEND` or `EMBED_BACKEND` to a non-blank value, or an existing
`config.env`, is the reader's
and is never rewritten; a `.env` that sets neither is read above the file `ayl init` writes. A
`.env` outside the checkout is named as one wherever `ayl init` prints it. The `.env` stays the developer's layer —
`cp .env.example .env` in a clone works as before, from inside the clone — and the home file is
the reader's, which works from any directory and from an installed package.

**Why the search stops at the project.** `find_dotenv(usecwd=True)` walks to `/`, so a `.env`
in a home folder — another tool's, as likely as ours — overrode `config.env` for every command
typed anywhere below it, and made `ayl init` believe the machine was configured. The project
markers are the ones a clone and a project of the reader's own both carry.

**Alternatives.** Writing the clone's `.env`, as `scripts/install-mac.sh` does: it is read only
from inside the clone once the search is the working directory's, and it is a file in a checkout.
Keeping the old search and adding the home file under it: a wheel would then read the home file
and no `.env` at all, and the clone would keep reading its `.env` from anywhere, which is the
disagreement with `ayl ui` this record exists to end.

**Consequences.** A command run from outside the clone no longer reads the clone's `.env`; the
changelog says so. The installer still writes the clone's `.env` and judges it before installing
anything; a `config.env` left by an earlier `ayl init` sits under it and fills only the names the
`.env` does not set, and the installer's guard reads it as the same third layer.

**The working directory decides, and the local promise is checked when `ayl init` runs, not on
every command.** The project's `.env` is the one of whatever project the command is typed in. An
`ayl ask` typed inside another project whose `.env` sets, say, `LANGCHAIN_TRACING_V2=true` and a
LangSmith key reads both, above `config.env`, and the answer's prompts are traced to LangSmith —
`ayl init` held the local mode to "nothing leaves this machine" when it ran, in the directory it
ran in, and nothing re-checks that at question time. The check a reader can run, from the
directory they ask in: `ayl init --print-env-resolution`, which prints every setting that decides
where data goes and the file each came from. Accepted for now: a per-question re-check of the data
flow is a change to `ayl ask` and the web chat, not to the first run. The test suite already pins every
setting it depends on before the first import, and `tests/test_config_layers.py` holds the order
in fresh interpreters that look like a console script to python-dotenv.

## ADR-028: The demo library is opt-in and is an index of its own

Status: accepted (2026-10-02, #30, with `ayl init`). Supersedes the plan of 22.09.2026, which had
`ayl init` build the starter subset by default.

The first-run command has to leave a reader one command away from their own books
(`ayl add <folder>`) and a question. The plan of #30 had it build a starter subset of the demo
corpus by default, into the index every command reads. Two independent readings of that plan
before the code agreed on the cost: a reader who then ran `ayl add ~/books` started with their
own library mixed into six classics, which `ayl books` lists, the catalogue counts, and retrieval
ranks against — and nothing removes a manifest book from an index short of a rebuild. The two
kinds of book are distinguishable after the fact (the ledger's `source_ref` is `manifest:<id>`
for a demo book and a file reference for one `ayl add` indexed), but separable only by hand.

**Decision.** `ayl init` builds no demo library unless asked: `--demo` (the starter subset, the
manifest entries marked `starter: true`), `--demo --full` (the whole corpus), or a yes to the one
question it asks on a terminal, whose default is no; `--yes` and `--no-demo` ask nothing. The
demo library goes to `$AYL_HOME/demo/index`, never to the reader's index, and is asked by naming
it with `LIBRARY_DB_PATH` — the variable every command already obeys (ADR-026 clause 1), so the
whole mechanism is one documented line and no new flag on `ask`, `books` or `ui`. It is built by
`scripts/ingest_demo_corpus.py --starter` (or without it, for `--full`) run as a child with that
variable set: the same stages, checksums, staging tables and ingest lock as before, nothing
reimplemented. One constant, `init_cmd.BUILD_DEMO_BY_DEFAULT`, holds the default; flipping it
makes the question's default answer and `--yes` mean "build it".

**Where it writes.** Only under `AYL_HOME`: the index in `demo/index`, and the downloads and
prepared texts in `demo/cache`, which `ayl init` names to the script with `--cache-dir`. A run
given that option treats the checkout as read-only input — it reads the manifest, the committed
transcripts and cards, and verifies every source against the manifest's pins, but it does not
regenerate `corpus/toc/` and refuses `--stage checksums`, the stage that rewrites the manifest. So
a first `ayl init --demo` does not write into the clone, cannot be stopped by a read-only one,
and cannot rewrite a committed file. The cache is public-domain text, but it sits beside the demo
library and is refused inside a git work tree by the same check (`home.private_dir`), so one
refusal covers both. A direct run of the script keeps the checkout layout, for CI's pin job and a
developer's runbooks.

**Consequences.** The demo library needs a clone: the script and `corpus/` ship with it and not
with the package, and `ayl init --demo` outside one refuses with the two ways on. A reader who
wants the classics and their own books in one index can still point `ayl add` at the demo
library's path; the default never does it for them. An old index found by ADR-026's clause 2, or
in the clone when `ayl init` runs elsewhere, is not built beside: the move is printed (and, when
every book in it came from the manifest, the demo location is offered as its destination).

## ADR-029: EPUB is read with the standard library, as untrusted input, and DRM is refused

Status: accepted (2026-10-02, #34, with `ayl add` reading `.epub`).

The 0.5.0 release criterion is a reader importing their own EPUB or PDF. EPUB came first, and three
decisions came with it.

**The standard library, not an EPUB library.** The common Python EPUB libraries are AGPL-licensed,
and this project is Apache-2.0: depending on one would change what anyone redistributing it may
do. What `ayl add` needs from an EPUB is small — the container, the package's metadata, manifest
and spine, the navigation document or the NCX, the text of the XHTML documents — and `zipfile`,
`xml.etree.ElementTree` and `html.parser` read all of it. The reader is one module,
`src/ask_your_library/ingest/epub.py`, and it returns what a text book gives `add_folder`: a
title, an author and `[(section, text)]`, so the ledger, chunker, embedding and provenance are the
text path's, unchanged. Chapters come from the book's structure — one spine document a section,
named by the first contents entry pointing at it; an unnamed document continues the section before
it; with no usable contents, `Section N` — and never from headings guessed out of the text, the
heuristic the `.txt` path cannot avoid and an EPUB does not need.

**An EPUB is untrusted input.** It is the first input `ayl add` takes that is a container rather
than text, and its bounds are stated in the module and enforced before anything is read (the text
cap alone as the spine is read): members
are read by name into memory and never extracted, so a member path is never a file path; an
absolute or `..` member name refuses the file all the same, since nothing legitimate needs one;
member count, per-member and total uncompressed size are capped by three constants, and every read
is cut off at the per-member cap whatever the archive's header claims; a reference that resolves
outside the archive root is ignored. The text is capped on its own, at 20 million characters a
book, the figure ADR-030 sets for a PDF (#124): the byte caps bound the archive, and at one
character a byte the spine could otherwise yield about 27 times that, every character of it to
embed. The total is kept as each spine document is extracted, so the file is refused at the
document that takes it over and the rest of the spine is not read; it counts two characters for
every document read, the blank line that may join it to the one before in a section, so what the
reader returns stays within it. Labels are not text and are bounded apart: the title, the author
line and each name in it, and every contents entry are cut to 500 characters
(`labels.shorten_label`, which the PDF reader shares), not refused, since the chunker copies them
into every chunk — the section title into its id, the title, author and section in front of the
text it embeds — and a label the file made 64 MiB long was paid once a chunk. A cut label is its
first 490 characters (a space at their end dropped), `… ` and eight hex characters of a SHA-256
of the whole label: without the digest, two volumes whose long titles differ only past the cut
would be one book key, and `ayl add` stops on two files that resolve to the same book. A ZIP64
archive is refused before `zipfile` opens it, rather
than parsed: an EPUB never needs one, and its end record's variable-length sector is a format
detail a bound should not depend on. XML is parsed by ElementTree, which never fetches an external
entity, and a package file that declares any entity is refused before a parser sees it — a
literal check over the whole decoded document, so no DOCTYPE shape hides one. Content documents
are read by `html.parser`, which never expands a declared entity, so a DTD there is dropped, not
refused. Every document is decoded strictly in the encoding it declares, and UTF-7 (which can spell
a lone surrogate) is not accepted. The text extraction is linear however the markup nests or fails
to close, and anything the module did not foresee costs that one file: `add_folder` logs it by
exception class, never by its text, and indexes the rest. XHTML is read with
`html.parser`, not a regular expression, and only the spine documents with an XHTML/HTML media
type are opened. A refusal is one line: the file's path inside the folder and a reason written by
the module, never an exception's text or a line of the book.

**DRM is refused, not worked around.** An `encryption.xml` entry with any algorithm other than the
IDPF or Adobe font obfuscation means encrypted content, and the file is refused with one line
saying it is protected. Font obfuscation alone is accepted: it mangles an embedded font and touches
no text. Decrypting anything would circumvent DRM, which this project does not do whatever is
technically possible.

**Consequences.** A file that holds several chapters is one section named after the first (the
contents' links into the middle of a file do not split it); footnotes stay where the markup puts
them; fixed-layout books are read as if they reflowed; MOBI and AZW are not read. Each is in
[Known limits](../known-limits.md), and splitting at contents anchors is the obvious next step if
real books show the need.

## ADR-030: PDF is read through its text layer with pypdf, in a child process bounded from outside, and encryption is refused

Status: accepted (2026-10-03, #34, with `ayl add` reading `.pdf`); amended 2026-10-21 (#159),
2026-10-27 (#161) and 2026-11-02 (#165), see below.

The second half of the 0.5.0 criterion: a reader's own PDF, imported on a clean install. Three
decisions again, and the first is the one the EPUB did not need.

**A library, and which one.** A PDF's text is not stored as text. A page is a program of drawing
instructions in a compressed stream; the characters it shows are codes in a font's encoding, mapped
to Unicode through a `/ToUnicode` table, a standard encoding with differences, or the encoding
inside an embedded font program; where a word ends is a matter of glyph positions, not spaces.
Reading that with the standard library means writing a PDF object parser, the stream filters, a
content-stream interpreter, the CMap and font-encoding machinery and the text-positioning
arithmetic: a project of its own, larger than this one's ingest, and one more untrusted-input
parser to get right. So a library it is, under three constraints: a permissive licence (this
project is Apache-2.0; PyMuPDF and borb are AGPL), no native code or external program on the read
path, and maintained. **`pypdf` 6.19.0** (2026-09-16; BSD-3-Clause, recorded in its package
metadata and its `LICENSE` file) meets all three: pure Python, no dependency of its own on Python
3.11 and later, text extraction and the outline and metadata in its public API, and — the deciding
point — a configuration of resource limits (inflated stream size per filter, page-tree and outline
size and depth, form invocations) that the reader can tighten. `pdfminer.six` (MIT) extracts text
as well, with better layout analysis, but brings `charset-normalizer` and `cryptography` with it and
has no such limits; `pypdfium2` (Apache-2.0/BSD) wraps PDFium, a C++ renderer, which is the attack
surface this decision avoids. It is a main dependency, not an extra: the criterion is a clean
install that imports a PDF, and `pyproject.toml` bounds it below at the version verified, as the
others are, and above at the next major version, unlike them: the reader sets every field of the
library's configuration and replaces one method of its reader (below), which a major version may
rename. It is a dependency installed beside this project under its own licence, not
redistributed in it, so `NOTICE`, which records third-party material this tree carries, does not
change — as for every other dependency.

**A PDF is untrusted input, and the bound is a process boundary.** `read_pdf` does not read the
file. It starts a child Python process (`python -I -m ask_your_library.ingest.pdf --child <path>`;
`-I` so that nothing in the working directory or the environment can stand in for a module of this
package), which reads it and prints one JSON document — title, author, sections, notes, or a
refusal's reason, or the class of an unexpected error — and exits with a known status; its stderr
is discarded unread, and its stdout is checked for shape before it is believed. The child runs in
a session of its own, and at 60 s (`MAX_SECONDS_PER_FILE`), or on any abnormal end, the parent
kills its whole process group: the child never forks, and if a `fork` happened anyway the
descendant goes with it. Memory is bounded three ways, past 1 GiB (`MAX_CHILD_RSS_BYTES`):

- *From outside*: every 20 ms the parent reads the child's resident memory —
  `proc_pidinfo(PROC_PIDTASKINFO)` from `libproc` through `ctypes` on macOS, `/proc/<pid>/statm` on
  Linux — and kills the process group past the cap. A different process, so a C call that holds
  the child's interpreter lock cannot keep it from looking: a child's own watcher thread could
  not run while `bytearray(2 GiB)` zero-filled its memory, and the child reached 2,068 MiB under a
  256 MiB cap before it was ended. On a platform with neither reading, or when the reading fails
  while the child runs, the file is refused. The sampling is the loop that already reads the
  child's output; the parent runs no thread, handles no signal and starts no program but the child.
- *The kernel, on Linux*: the child limits its own address space (`RLIMIT_AS`) at start-up to the
  cap plus a fixed 768 MiB of headroom — address space is not resident memory, and the
  interpreter maps shared libraries and allocator arenas it never touches, so a multiple of a
  small cap is less than the interpreter's own mappings. That limit is exact. macOS has none a process can set on itself: `setrlimit`
  refuses `RLIMIT_AS`, `RLIMIT_DATA` and `RLIMIT_RSS` there ("current limit exceeds maximum
  limit", even keeping the hard value), and a 600 MiB allocation goes through.
- *In the child*: a watcher thread reads the high-water mark — `ru_maxrss` on macOS, `VmHWM` in
  `/proc/self/status` on Linux, where `ru_maxrss` survives `execve` and a child of a parent that
  once held 400 MiB reports 400 MiB before it has done anything — every 20 ms and once more before the result is printed, and ends the process with an exact
  reason. The mark only rises, so an allocation made and freed between two looks is still seen —
  the earlier sampling through `ps` accepted a child that touched 256 MiB under a 16 MiB cap — but
  the thread cannot run while a C call holds the lock. A watcher that cannot start or read the
  mark ends the child with a refusal, and so does a child the parent cannot start: a file is
  never read unwatched.

**The residual, on macOS.** The merge gate asked for a hard limit that does not depend on the
child's interpreter lock, and for PDFs to be refused where the platform has none. The first half
holds on Linux; the second is not followed, deliberately: macOS is the project's primary
platform, and refusing every PDF there would remove the format from the release whose criterion it
is. What macOS gets is the parent's sampled bound, and its residual is stated: what the machine
faults in between two samples. Measured on an Apple M-series machine, a child zero-filling 2 GiB
as fast as it could, under a 256 MiB cap, peaked at 263 to 696 MiB over ten runs before it was
killed (the description of PR #110 gives the range as 263 to 707 MiB; the ten runs have no report
under [`docs/eval-results/`][reports]); the cap plus a few hundred MiB is the ceiling, and the
60 s deadline bounds how long. A check costs about half a microsecond in the child and one system
call in the parent; a 400-page
book reads in 0.55 s, and starting the child costs about 50 ms a file.

This replaced a first version that bounded the library from inside, by counting at three names
inside it (the stream decoder, the content-stream parser, the font builder) for the length of a
read. Each review found one more allocation those counters did not see: forms drawn hundreds of
times, a one-line CMap range that stands for 65,536 entries rebuilt for every page, and finally a
font `/Differences` array of five million names in a 15 KB file, 630 MiB of resident memory before
any counter ran. The library is free to allocate in ways no caller can enumerate; a process
boundary bounds all of them at once, and the counters, the replaced names and the check that they
still engaged were dropped with it.

Inside the child, a first line gives a precise reason fast where the library lets a caller bound
its work: every field of its configuration is set explicitly, and a test fails when a version adds
one (each inflated stream at 16 MiB, 4 filters a stream and 128 MiB of decoding work for it,
2,000,000 tokens in one page's instructions, 100,000 elements in one array and 100,000 entries in
one dictionary, the page-tree walk at twice the page cap or 64 levels or 2,000,000 entries copied
into its pages, the outline, and the
form-field walk that is never made, at 10,000 entries or 32 levels, 200 form draws a page, the
XMP size and element count, the recovery of a damaged stream, `jbig2dec` never called), and the
module caps the file at 256 MiB, the pages at 5,000, the text at 100,000 characters a page — the
bytes a page shows counted per instruction through the library's public extraction callback, the characters they made after the page — and 20 million a book. The
title, the author line and each outline entry are cut to 500 characters, ending in a digest of
the whole label, as an EPUB's labels are (ADR-029, #124). The
refusals are the EPUB's convention: one line, the file's path inside the folder and a fixed
reason, never a quote; anything the library raises is named by its class only. Its own log lines
and warnings are silenced while it reads, because they quote the file (an outline node it could
not read is logged verbatim): the handler lists of the `pypdf` loggers are replaced, not added
to, `logging.lastResort` with them, and all of it is restored afterwards — process-global state,
which the child, reading one file, is free to change. No JavaScript is run, no action followed,
no attachment read, no page rendered, no image decoded.

**Encryption is refused, and nothing is tried.** `PdfReader` tries the empty password on any
encrypted file as it opens it, which opens a file that has only an owner password — restrictions
on printing or copying, a form of DRM. The reader replaces that attempt with the refusal (and
checks `is_encrypted` again afterwards), so no password is tried and nothing is decrypted, for the
same reason ADR-029 refuses DRM.

**Sections from structure, as for an EPUB.** The outline's top-level entries open sections, each
running to the page before the next (the level under a single root entry when that is all the top
level holds); without an outline every page with text is `Page N`. Nothing is inferred from the
text: no heading detection, no header or footer removal, no de-hyphenation. A scanned PDF — fewer
than 200 characters on its first 10 pages — is refused rather than indexed empty; OCR is not in
0.5.0.

**Consequences.** Running headers and page numbers are indexed as text, a word broken at a line end
stays broken, two-column pages come out in drawing order, a chapter that starts mid-page takes the
whole of that page (and the end of the chapter before it), and an owner-password-only PDF that any
viewer opens is refused. A scan behind a text-layer cover passes the ten-page rule and is indexed
with what it has, named in one line when fewer than half its pages have text. Each is in
[Known limits](../known-limits.md). Every PDF costs one process start, and a hostile one costs at
most a minute and a gigabyte before its line is written.

**Amended 2026-10-21 (#159): the floor is 6.20.1, and the configuration has two more caps.** pypdf
6.19.0 carries four advisories (GHSA-39mj-jf6j-2qj3, GHSA-7mh2-4gg2-979f, GHSA-9mx8-4j7g-633p,
GHSA-qfv9-64jg-mh7p), fixed in 6.20.0 and 6.20.1, and 6.20.0 added three fields to its
configuration, so `pyproject.toml` now bounds it below at 6.20.1, the version verified to have
every field the reader sets; the 6.19.0 above is the version this decision was taken on. The new
fields are set as the others are: one stream chains at most 4 filters (`MAX_STREAM_FILTERS`; the
library allows 16), the bytes its decoding passes through, each filter's input and output summed,
are capped at 128 MiB (`MAX_STREAM_DECODING_BYTES`, 2 x 4 x 16 MiB; the library allows 300 MB),
and a Brotli stream (PDF 2.0) inflates to at most 16 MiB like every other. Brotli's decoder is a
native extension and is not installed, so such a stream is still refused, now as
`DependencyError` rather than `NotImplementedError`. Measurement: tests that a stream chaining
four `/FlateDecode` filters is read and one chaining five is refused, in the process and the
child, and that a lowered decoding-work cap refuses the same way; no eval report.

**Amended 2026-10-27 (#161): the floor is 6.21.2, and the configuration has five more caps.**
pypdf 6.20.1 still carries seven advisories, three of them High (GHSA-6c7f-9265-g8fw,
GHSA-gmh7-3g9r-mjh5, GHSA-jr96-gvgh-j3r4: long runtimes on repeated references to a missing
object and on malformed cross-reference tables), all fixed by 6.21.2; three of the others are the
memory the library could spend parsing a content stream, an array or a dictionary, and walking
form fields (GHSA-cgf9-327m-v77c, GHSA-f54x-cmq8-qg57, GHSA-6vvc-x485-93v7), and 6.21.0 fixed
them with five new configuration fields. `pyproject.toml` now bounds the library below at 6.21.2,
the version verified to have every field the reader sets; the lockfile resolves 6.21.3. The new
fields are set as the others are. One page's instructions may hold 2,000,000 tokens, operands,
operators and the elements of their arrays and dictionaries counted alike (`MAX_STREAM_TOKENS`,
20 x `MAX_PAGE_CHARS`): a page at the text cap written a glyph at a time, each glyph positioned
and shown by an instruction of its own, needs five to nine tokens a character, and the rest is
room for the drawing around the text. One array may hold 100,000 elements and one dictionary
100,000 entries (`MAX_ARRAY_ELEMENTS`, `MAX_DICTIONARY_ENTRIES`), wherever the library reads one:
the largest real arrays are a CJK font's widths and the name-tree leaf of a book with many links,
tens of thousands at most, and a real dictionary holds a few dozen keys. All three are the
library's own values, written out; a lower one would refuse real books for no bound the process
boundary does not already give. What the token cap refuses that a book can hold is a vector figure
drawn in a page's own instructions with more than about 650,000 segments, some 10 MiB; the same
figure drawn as a form is skipped and the page read. The cap is kept at the value the library's
fix chose rather than raised to what the 16 MiB stream cap allows: a book read for its text
rarely draws such a figure inline. The form-field walk is never made here (nothing on the read path
asks for a form's fields), and is capped at 10,000 fields and 32 levels like the outline, the
other tree a book carries (the library allows 100,000 and 100). Two refusals follow. The merge
gate's `/Differences` fixture above, five million names in a 15 KB file, is now refused by the
array cap, in the process and the child, before the 630 MiB is spent, as `could not be read
(LimitReachedError)`; the memory caps still bound what no configuration field reaches (a font's
maps, a CMap range, a form drawn many times). Walking the page tree or the outline reads other
objects too (the catalogue, the named destinations, every object an object stream packs with a
page), so a cap met there is not the tree's: the page tree's reason and the outline's note are
given only for their own caps, told apart by the start of the library's message (matched, never
shown), and any other cap is `could not be read (LimitReachedError)` for the pages and `its outline
could not be read (LimitReachedError)` for the outline, which is also what a book without an
outline gets when its named destinations are over a cap. A later version that rewords those
messages falls back to the general reasons. 6.21.3 also bounds the entries of a cross-reference
stream (`xref_stream_maximum_entries`, a constructor argument, 2,000,000 by default); it is left at
the library's value, so that 6.21.2 stays a floor the reader runs on. Faster refusals showed a race
in the parent's sampling: on macOS a child on its way out can no longer be read and is not yet
reaped, and such a child was refused as unmeasured; the parent now waits one sample (20 ms) for it
before refusing a child it cannot read. The
replacement of `PdfReader._handle_encryption` was checked against 6.21.3: the reader still calls
it, with the password, on any encrypted file as it opens it. Measurement: tests that the fixture
is refused that way in the process and the child, quickly and with the parent's memory flat, that
a lowered token cap refuses an ordinary page, that a page holding an array or a dictionary of
twenty is read under the production caps and refused with the cap lowered to ten while a book
without one still reads, that a cap other than the tree's met while the page tree or the outline
is read gives the general reason, and that each new field holds the value above; the race, 5
failures in 20 runs of the child-process tests before the wait and none in 20 after, on an Apple
M-series machine; no eval report.

**Amended 2026-11-02 (#165): the floor is 6.21.4, and the configuration has one more cap.** pypdf 6.21.3
carries three High advisories, all fixed by 6.21.4: an endless loop on a standard cross-reference
table that ends before its trailer (GHSA-5849-834g-hvw5), an endless loop cloning dictionaries
(GHSA-mfr5-77xh-9j7h; only page merging and writing clone, never this reader), and the memory spent
walking a page tree whose pages are named many times (GHSA-cggf-277g-3q54). The last is fixed with a
new configuration field, `page_tree_maximum_page_entries`: the library copies a page's entries, its
own and the ones it inherits, into the page it builds once for every reference to it, and the field
caps their sum. It is set as the others are, at the library's value written out
(`MAX_PAGE_TREE_PAGE_ENTRIES`, 2,000,000): a real page holds a dozen or two entries and inherits at
most four, so the cap is 400 a page at the page cap and 200 at the walk's 10,000 entries. A file of
0.9 MiB whose one page of 99,990 entries is named 400 times cost 2 GiB to count its pages with the
cap lifted; under this cap it is refused at the twenty-first reference, after some 120 MiB, and
5,000 pages of seventeen entries each count in 5 MiB (tracemalloc peaks, Apple M-series). The cap is
met while the page tree is walked, so its refusal is the page tree's (`its page tree is too deep or
too large to read`), told apart by the start of the library's message like the tree's other caps.
With the floor past 6.21.3, the bound on a cross-reference stream's entries left at the library's
value above is now passed by name too (`MAX_XREF_STREAM_ENTRIES`, 2,000,000, the same value), and a
test fails when a version adds a keyword bound to the reader's constructor. `pyproject.toml` bounds
the library below at 6.21.4, the version verified to have every field the reader sets; the lockfile
resolves 6.21.4. Nothing else the reader relies on changed between 6.21.3 and 6.21.4:
`PdfReader.__init__` and the `_handle_encryption` it calls on an encrypted file are unchanged.
Measurement: tests that one page named thirty times is read as thirty pages under the production cap
and refused with the page tree's reason under a cap of 100, that the new field and the constructor
bounds hold the values above; no eval report.

## ADR-031: Staging is never dropped while the live table cannot be opened

Status: accepted (2026-10-05, 0.5.1); amended 2026-10-20 (#147, see below).

LanceDB OSS has no rename, so a rebuild builds `<name>__staging`, drops the live table and copies
staging over (`ingest/publish.py`); `recover_staging` finishes the swap on the next write. Until
0.5.1 it decided by the table list alone: a listed live name meant "the staging build did not
finish", and staging was dropped. A publish copy interrupted part way (an exception from the
reader, a full disk, Ctrl-C, a kill) leaves exactly that: the live name listed, its directory
holding data files and no committed version, `open_table` failing. Recovery then dropped the only
complete copy of the table, and the same window was open inside recovery's own promote copy.

The rule now: a table counts as live only when it opens and counts its rows. Staging is dropped
only beside a live table that opens; a listed live name that does not open and holds no committed
version (data files only, what an interrupted copy leaves) is dropped and staging promoted; when
staging does not open either, or the live table was committed once and fails to open for another
reason, nothing is dropped and the run stops on one line. An interrupted copy drops its
partial target before re-raising, and staging is dropped only after the copy opens with the same
row count. `rebuild_table` no longer drops a leftover staging table on its way in; it hands it to
`recover_staging`. The write guards of `ayl add` (the embedding fingerprint and the chunker stamp)
judge the table recovery will publish, the staging copy when the live name is gone or unreadable,
so a write after a promotion is checked like any other.

A live table that opens is not always whole. A kill a few milliseconds into `drop_table` deletes
part of its version history, and what is left opens at an older version with fewer rows (598 of
600 in the review's reproduction). So a publish writes a marker, `.publish-<name>.json` in the
index directory with the staging name and its row count, by an atomic rename before the live
table is dropped, and removes it once the copy opens with every row, before staging is dropped.
While the marker is there, recovery promotes staging whatever state the live name is in, and
stops on one line, dropping nothing, when staging does not open or no longer holds the rows the
marker names; a marker with no staging beside it is removed. A copy that ends with fewer rows than
its source drops the short target, so the next recovery cannot take it for the live table. With
no live table and a staging copy that does not open (a build stopped before its first commit),
recovery drops nothing and stops on one line. The marker exists only for a local index: on a
remote URI none is written, and the older rule, a live table that opens is kept, decides.

The cost is one `open_table` and a row count per recovery and per guard, and one small file
written and removed per publish. Measurement: reproductions in the review of 2026-10-04 and of
its round 1 (an exception and a SIGKILL mid-copy, a SIGKILL inside the live table's drop, the
installed LanceDB, no network), no eval report.

**Amended 2026-10-20 (#147): two sentences above said more than the code did.** The first is that
the write guards judging the staged copy close the recovery edge. They judge it against the
`_index_meta` row of the live name, and `ayl add --rebuild` dropped the table and left that row in
place until the end of a run that succeeded: a rebuild interrupted in its publish copy left staging
holding the new model's rows under the old model's stamp, a plain `ayl add` with the old model was
accepted into it, and the table ended with two embedders under one stamp (a model of another width
was still caught, on the staged vectors). `drop_for_rebuild` now deletes the row right after the
drop (`index_meta.forget_index_meta`, whether or not a table was there), and the first-build path
deletes the row of a table that is not there before it publishes, which covers a stop between the
drop and the delete, two separate commits. The staging copy such a run leaves is unstamped: the
guards refuse it as having no fingerprint, and the refusal names `--rebuild`, which is the way out
of a first build interrupted in its publish copy as well (never stamped either). A run that
finishes stamps the table as before. The second is
"the run stops on one line": true of `ayl add`, while `ayl backup`, which recovers before it
copies, let the `RecoveryError` out as a traceback; it prints the same one line now. Not covered:
the demo build (`scripts/ingest_demo_corpus.py`) has no separate drop, its whole-table rebuild goes
through `rebuild_table` and is stamped at the end, so its `--book` upsert after such a rebuild,
interrupted with another model of the same width, is still judged against the old stamp. That gap,
and the reader side, which reads such an unstamped table on dims alone under an info line saying
it was built before stamps existed, are tracked separately in a follow-up issue, #157.
Measurement: the issue's case replayed as a test (a fake 4-dimension embedder whose vector sign
marks the model, the publish copy raising `KeyboardInterrupt`), no eval report.

## ADR-032: Every write sink is refused inside a git work tree, with one override

Status: accepted (2026-11-30, #200). Amends [ADR-026](#adr-026-ayl_home-is-the-home-of-everything-built-on-this-machine-the-index-the-scratchpads-the-chat-database-the-private-shelf),
whose revisit condition 0.5.0 met.

ADR-026 refused a git work tree for the DEFAULT index and for the folders `home.private_dir`
names, and obeyed every path a reader named: `LIBRARY_DB_PATH` "always, as written", `--db`, a
scratchpad folder, the chat database's folder, a backup destination. It recorded the
counter-argument and the condition to revisit: a scratchpad holds the retrieved passages verbatim,
a chat database answers that quote them, and once the private shelf makes those passages the
reader's own books by default, the split by path setting protects the wrong thing. 0.5.0 made it
so (ADR-028 to ADR-030): the index a first run builds is the reader's purchased books. The audit
of 2026-10-04 rated this the one architectural risk to settle before real books are indexed, and
the decision of 2026-10-05 was to refuse by content at every write sink, with one named override.

**Decision.** Every place this machine writes the reader's text is refused when its path resolves
inside a git work tree, whatever decided the path, before anything is created, moved or written.
One function does it (`home.refuse_in_work_tree(path, kind)`), and every sink calls it.

**Scope: the reader's sinks; the eval harness is #209.** #200 covers the sinks in the table
below: the index under any clause and `--db`, the scratchpads of `ayl ask` and the web chat, the
chat database, a backup and a restore, the demo build and its cache, the local cards, and
`config.env`. The eval harness's output — its reports and JSON sidecars, its scratchpads, the
plan recordings and the ablation's published artifact — is NOT covered yet: it is tracked in
[#209](https://github.com/ievgen-borysenko/ask-your-library/issues/209), whose design makes every
eval output a sink with no demo exemption. Until then the harness writes where it always has.

| Sink | Path decided by | Checked | Smaller way out the refusal names |
|---|---|---|---|
| the index | `LIBRARY_DB_PATH` (clause 1), the old `data/lancedb` (clause 2), `$AYL_HOME/index` (clause 3), `--db` | where a command first opens it: `config.confirm_db_path` (clauses 1-3), `preflight.check_environment` (with `--db` too), `ayl add` / `doctor` / `backup` / `restore`, `ayl init` step 5 (which never opens an old index it refuses, nor the clone's own one), the demo build, and the web chat's starters (`app.starter_catalogue`), which are read before any chat's preflight | `LIBRARY_DB_PATH`, or `--db` for one command; clause 2's refusal also carries the move as commands |
| the scratchpads | `ASK_SCRATCH_DIR`, else `$AYL_HOME/scratch` | `ayl ask` after its preflight, before the first question; the web chat at its start; then every question's scratchpad, where it lands: the folder when the file is created (`home.create_scratchpad`, which the CLI and the web chat share through the runner), and the file at each append, which writes only to the file the question created (`home.append_scratchpad`) | `ASK_SCRATCH_DIR` |
| the chat database and auth secret | `AYL_CHAINLIT_DIR`, else a checkout's old `.chainlit/chat.db`, else `$AYL_HOME/ui/.chainlit` | `ayl ui` before anything of the web chat is written (`launcher.refuse_work_tree`), and `app.py` at its import, before the folder, the secret or the database; the folder, and `chat.db` and its journal files resolved, since SQLite follows a link at the name | `AYL_CHAINLIT_DIR`; the old checkout file's refusal carries its move |
| a backup | the `ayl backup` destination, and the chat database it copies | the destination before the timestamped folder is created; the chat database (resolved) before it is opened, since it is opened read-write and a WAL checkpoint writes | another destination; `AYL_CHAINLIT_DIR` / `--chat-db` |
| a restore | `--db` / the configured index, `--chat-db` / the chat database's place | both, before anything is moved aside or written (the chat target only when the restore will write it: the backup holds a chat database, and there is none at the target or `--force` replaces it; one left alone does not stop the index): the index as it is opened and the folder its copy is staged, locked and swapped in (resolved; a dangling link at the target is refused), and the chat target's folder resolved, where the copy is staged and `os.replace`d over the name, plus the name resolved | `--db`, `--chat-db` |
| the demo library and its cache | `$AYL_HOME/demo/`, or the demo script's `--cache-dir` | `ayl init` before the build; the script itself for a named `--cache-dir`, the folder and its `raw/` and `prepared/` resolved, before the first write, then each file and folder it writes there, resolved, right before it; a Whisper transcript is staged in a private folder of the system's temp folder and published through `home.write_private` (without one, the checkout's own `data/` is the developer's layout, ADR-026) | `AYL_HOME`, another `--cache-dir` |
| `config.env` | `$AYL_HOME/config.env` | `ayl init` step 4, through `home.write_private` | `AYL_HOME` |
| the engineer's shelf's local cards | `$AYL_HOME/cards/tech/` | `scripts/fetch_tech_shelf.py`, folder and file; inside this repository refused whatever the override says (below) | `AYL_HOME` |
| (not yet) the eval harness's output | `EVAL_RESULTS_DIR`, else `eval/results/`; the plan recordings; the ablation's artifact | not checked: #209 (its scratchpads are created with `scratch_is_a_sink=False`, below) | — |

`home.write_private` keeps its two other guards unchanged: a symlink at the file's name is refused
whatever the override says, and the folder is checked again right before the rename, now with the
override honoured the same way as the first check. A symlink anywhere above is resolved first, as
before, so a link outside a checkout that points into one is inside it. A path is judged as its
writer opens it, and the check expands nothing itself: a command flag (`--db ~/x`) is expanded by
its command, while a `~` in `LIBRARY_DB_PATH` is kept literal, which a restore's file moves take as
`<cwd>/~/x` and LanceDB expands to `$HOME/x`, so both are judged. The consent is read on every call,
never remembered: only the clause-2 notice is said once per process.

**One override, `AYL_ALLOW_WORK_TREE=1`, and why exactly one.** A reader who keeps a work tree on
purpose (a private notes repository, a Codespace whose home is under `/workspaces`, a developer's
throwaway index) sets one variable, read through the usual precedence (ADR-027) and per call, never
at import. Exactly `1`, the raw value with nothing stripped; ` 1`, `true`, `0` and blank are unset,
so nothing a reader did not mean as consent reads as one. `ayl init --print-env-resolution` shows
its state (`1 (set)`, `ignored: not 1`), never its value, which a `.env` may interpolate from
anything, a key included. With it a write goes through, and one line on stderr per process and kind
names the path, the work tree and the variable; `--help` and `--version` say nothing, since nothing
is checked at import. That line, every refusal, and every other line this boundary prints about a
path go through one screen (`home.screened`): when the path, or the raw `AYL_HOME` or kind's
variable it was made from, holds a protected value (`protected.holds_protected`), a fixed line
names the kind of file and its setting instead. Both checks fail closed: a folder on the way that
cannot be searched, where a `.git` cannot be looked for, is refused as a folder that could not be
checked whatever the override says, and counts as this repository for the licence rule. One switch, because the consent is one thing — "my books' text may sit where
`git add` reaches it" — and a switch per sink would be seven decisions with the same answer and
seven chances to forget one; the smaller, per-sink change already exists and is better: the variable
that moves that one kind of file out of the tree, which every refusal names first.

**The one place the override does not reach.** A local card of the engineer's shelf is a
model-written card of a NoDerivatives work, and none is ever written inside this repository — its
tree, or any other work tree of the same repository (a `git worktree add` sibling, or the main
checkout seen from one), told apart by the git directory they share (`home.in_repository`, which
compares folders by device and inode, never by spelling: a path in another case on a
case-insensitive file system, or a symlinked alias, is still this repository) —
whatever its `cards:` says and whatever `AYL_ALLOW_WORK_TREE` says
(`fetch_tech_shelf.refuse_in_this_repository`, run before the shared check in `local_cards_dir`,
`card_path` and `write_card`, so a reader there is told this rule, not to set an override that would
not help). An index row holds a card's text as much as the card file does, so the cards stage of
`ingest_demo_corpus.py` judges the same rule at the index: no local card (`card_kind: local`, or any
card read from outside this repository, where local cards are kept) is ingested into an index inside
it, checked before the shared refusal and again before the write, in both folders a leading `~` of
`LIBRARY_DB_PATH` names. The override is the reader's consent about their own text in a work tree of their own;
the licence boundary is the repository, and that consent cannot be given for the work's licensor in
the project's public repository. In a work tree of any other repository the override lets a local
card through like every other sink. The writer makes the same check itself (`home.write_private` with `forbid_under`),
on the folder it opens and the path its descriptor holds, before the first byte and again right
before the rename, so a card folder link retargeted into the repository after the shelf's own check
is refused there too.

**Read commands are refused too.** `ayl ask`, `ayl doctor` and `ayl books` only read the index, and
the preflight reports an index inside a work tree as a problem for them (status 1), as it did for a
default there. The text is already one `git add` from a commit when a command reads it, and a reader
who only ever asks would otherwise never hear about it; and a command that "only reads" writes as
well (the scratchpad of every question, the staging recovery a backup runs). The cost lands on the
move: `ayl backup` opens the index it copies, so
a 0.5.x index inside a work tree is copied out with the override on that one command, which is how
the refusal of clause 2 and the upgrade page spell it.

**What is not detected.** A `.git` directory or file in the path or above it is what marks a work
tree. A bare-repository setup whose work tree is elsewhere (`git --git-dir=~/.dotfiles
--work-tree=~`), a `GIT_DIR` / `core.worktree` pointing from outside, another version-control system,
and a synced folder are not detected, and a folder that becomes a work tree after a command checked
it is caught only by the next command (or, for a `write_private` file, by its re-check, and for a
scratchpad by the next question or append). With a bare
repository tracking the home folder, point `AYL_HOME` at a folder it does not track.

**What is not a sink.** The demo corpus's downloads and prepared texts (`data/raw/`,
`data/prepared/`, public-domain sources pinned by the manifest) and the committed inputs are not
checked: they are derived from the repository's own inputs, not the reader's books. The eval
harness's output is not checked either, but not because it is safe: a run over a library of the
reader's writes that library's passages into `EVAL_RESULTS_DIR`, in the checkout by default. It
is out of this decision's scope and tracked in #209. One hook keeps it where it was before the
runner judged every scratchpad: `runner.run_question(..., scratch_is_a_sink=False)`, which only
`eval/run_agent_eval.py` passes, leaves its scratchpads out of the per-question check
(`home.create_scratchpad(..., judged=False)`). #209 removes that argument. The web chat's Chainlit configuration, translation and welcome page are
generated from the package; they are written only after the chat database's check has passed.

**Consequences.** A 0.5.x setup with any of these inside a work tree stops at its first command:
`LIBRARY_DB_PATH` pointing into one, an index at the old `data/lancedb` in a checkout (clause 2),
`ASK_SCRATCH_DIR` or `AYL_CHAINLIT_DIR` there, a checkout's old `.chainlit/chat.db`, or `AYL_HOME`
itself in one. The refusal names the way out; [the upgrade page](../upgrading.md#from-05x-to-060)
gives the moves as commands. Nothing is moved by the code. A developer who keeps a throwaway index
inside a checkout sets the override (a `data/lancedb` that is a symlink to a folder outside
resolves outside and passes as it is). CI and the test suite run without it: the suite pins it
blank, and the UI smoke job's server, whose state sat under a `--basetemp` inside the checkout,
keeps it in the system temp directory instead. Rejected: keeping ADR-026's split by path setting
(it guards the setting, not the content); refusing only writes (above); a per-sink override
(above); treating a path `git check-ignore` reports as ignored as safe (`.gitignore` is not a
boundary, ADR-026). Measurement: none; `tests/test_work_tree_boundary.py` holds one test per sink
for the refusal and the override.

[reports]: ../eval-results/
[backlog]: ../backlog.md
[c06-trace]: ../examples/c06-fogg-missing-day.md
[v010-core]: ../eval-results/2026-09-05-v0.1.0-core.md
[ablation]: ../eval-results/2026-09-05-ablation-core.md
[rc1-core]: ../eval-results/2026-09-07-v0.2.0-rc1-core.md
[rc1-extended]: ../eval-results/2026-09-07-v0.2.0-rc1-extended.md
[rc1-retrieval]: ../eval-results/2026-09-07-v0.2.0-rc1-retrieval-canary.md
[catalogue-set]: ../eval-results/2026-09-09-catalogue-set.md
[catalogue-core]: ../eval-results/2026-09-09-catalogue-branch-core.md
[rechunk-feedback]: ../eval-results/2026-09-18-rechunk-and-observe-feedback.md
[repeat3]: ../eval-results/2026-09-16-local-models-repeat3.md
