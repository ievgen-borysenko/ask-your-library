"""Graph nodes: plan -> act -> observe -> reflect -> synthesize -> validate,
plus `catalog`, plan's other exit: what the library HOLDS, answered from the
index tables by code, with no search step and no second model call (ADR-016).

Each node is a plain function of the state that returns only the fields it
updates (LangGraph merges them into the state). The concerns the nodes lean on
live next door, one module each:

  llm.py         the model client (ChatOpenAI, usage accounting, data_block, ask_json)
  prompts.py     the rules of the four model-calling nodes
  clarify.py     the clarify resolver: reply -> exactly one candidate key, or None
  coverage.py    the deterministic coverage gate (one extra search before "enough")
  provenance.py  what counts as evidence, the quote check both gates run
                 (`classify_quote`), and the report (`validate`)

Budgets (MAX_STEPS, MAX_EMPTY_STREAK, the per-hit windows) come from config.
"""
import logging
import unicodedata

from langgraph.types import interrupt

from . import llm
from .catalog import (mixed_intent, parse_catalog_request, render_catalog, resolve_title,
                      run_catalog)
# read_key / read_status / READ_STATUSES are re-exported, not used here: the
# grammar is this node's contract with `reflect`, and it is read (and tested)
# as part of it.
from .bookkey import (READ_STATUSES, chapter_marker, names_book, read_key,  # noqa: F401
                      read_status, same_chapter, split_read_query, unescape_marker)
from .clarify import _chosen_book, _clarify_candidates, _evidence_after_clarify
from .config import (CHAPTER_HIT_CHARS, CHAPTER_SCAN_CHARS, LLM_TIMEOUT_S,
                     MAX_CLARIFY_CANDIDATES, MAX_DROPPED_STREAK, MAX_EMPTY_STREAK, MAX_STEPS,
                     SEARCH_HIT_CHARS)
from .coverage import coverage_probe
from .home import WorkTreeRefusal, append_scratchpad
from .i18n import t
from .library import (HEAD_MARKER_PREFIX, BookEntry, card_slots, chapter_is_cut, list_books,
                      read_chapter, search_both)
from .llm import data_block
from .prompts import OBSERVE_RULES, PLAN_RULES, REFLECT_RULES, SYNTHESIZE_RULES
from .provenance import (_normalize, _valid_evidence, validate,  # noqa: F401  (validate is wired by graph.py)
                         window_around, window_span)
from .sanitize import sanitize_context, strip_control_chars
from .state import AgentState, is_loop_marker

log = logging.getLogger(__name__)

# The three reasons a "catalog" decision takes the research loop instead; the
# interfaces have a line per reason ("ev_catalog_fallback_<reason>",
# "ui_catalog_fallback_<reason>") and the eval report prints the value.
CATALOG_FALLBACKS = ("invalid_op", "after_clarify", "mixed_intent")

# How many refused quotes `observe` shows the model on a later step (#29). Not a
# setting: it is a shape of the prompt, and the prompt is what the eval numbers
# are measured on, so it changes with a release and not with an environment. Six
# is what a run of MAX_STEPS steps can plausibly refuse and still be told about
# in a list a small local model reads to the end — the passages themselves are
# already in that message, and a longer list would push them down the context
# for no gain.
DROPPED_QUOTES_SHOWN = 6

# Per-hit text budget, shared by act (hits_log) and observe (prompt): the
# quote-provenance check compares quotes against the passage as observe saw it,
# so the two MUST stay equal or honest quotes from a hit's tail read as broken.
# Both get it from `step_hit_limit`, called with the step's `current_query`,
# so they are equal by construction. The budget follows the step's ACTION, as
# `_parse_action` reads it, and not the number of hits it returned:
# CHAPTER_HIT_CHARS for a chapter read (drill-down: its one hit gets the whole
# read_chapter budget, so the "[chapter continues ...]" marker at its end
# reaches the model), SEARCH_HIT_CHARS for everything else — a search, a
# coverage probe, and a malformed marker, which has no hit to cut. A search that
# returned one hit (one passage of a small book, or one passage left after its
# shown cards were withheld) is still a search and is cut as one. Both numbers
# come from config (env-tunable).
#
# Since #28 neither limit usually CUTS anything, and that is the point: a
# transcript chunk is packed to 2,400 characters, under the search budget, and
# a chapter read that names what it is looking for arrives already windowed to
# CHAPTER_HIT_CHARS by `act`. The cut stays where it is — it is what makes the
# two budgets equal by construction, whatever an index or a configuration
# holds, and ADR-004's guarantee rests on that equality and not on the numbers.
# An index built before #28 can still hold a 4,000-character chunk; a search
# step shows it cut at SEARCH_HIT_CHARS however many hits came with it.


def _parse_action(current_query: str) -> tuple[str, str, str, list[str]]:
    """What a step's `current_query` asks `act` to do: (kind, action,
    read_query, marker_parts), kind being "malformed", "chapter", "probe" or
    "search". The one reading of the channel, so the step `act` runs and the
    budget `step_hit_limit` gives it cannot disagree.

    A chapter marker may carry one field more than the other two — what the
    model is looking for in that chapter — and it is taken off here, from the
    right, so `action` is the three-part marker every reader of this channel
    understands (`bookkey.split_read_query`). A marker of fewer than three
    parts is malformed: nothing to act on."""
    action, read_query = split_read_query(current_query)
    marker_parts = action.split("|", 2) if is_loop_marker(action) else []
    if marker_parts and len(marker_parts) != 3:
        kind = "malformed"
    elif action.startswith("__chapter__|"):
        kind = "chapter"
    elif action.startswith("__book__|"):
        kind = "probe"
    else:
        kind = "search"
    return kind, action, read_query, marker_parts


def step_hit_limit(current_query: str) -> int:
    """The per-hit budget of the step `current_query` names: CHAPTER_HIT_CHARS
    for a chapter read, SEARCH_HIT_CHARS for any other step. `act` and
    `observe` both call this with the same string (see the comment above)."""
    return CHAPTER_HIT_CHARS if _parse_action(current_query)[0] == "chapter" else SEARCH_HIT_CHARS

def _budget_spent(state: AgentState) -> bool:
    """No further search may run: the step budget is spent, or the time budget
    is (checked only once a clarify reply is in, i.e. when plan runs mid-loop;
    the first plan of a run is never past its deadline)."""
    return state.get("steps_taken", 0) >= MAX_STEPS or (
        _after_clarify(state) and llm.deadline_passed())


def _after_clarify(state: AgentState) -> bool:
    """Has this run resumed from a clarify? The fact of the resume is the flag,
    not the reply's length: an empty reply (the web UI's timeout) is a
    legitimate resume and must not bypass the deadline."""
    return bool(state.get("clarify_asked") or state.get("clarification"))


def _deadline_reason() -> str:
    return t("stop_deadline", s=int(llm.deadline_seconds()))


def _call_timeout_reason() -> str:
    """Why the loop stopped when one of ITS model calls ran out of time.

    `deadline_passed` is read between steps, so it never sees a call that used
    the budget up from the inside. Such a call raises, and nothing above the
    graph catches it: the run used to die with `Run failed: ... Request timed
    out.` and no answer, which is the opposite of what the deadline is for and
    of what the README promises. So a timeout on a loop call (plan, observe,
    reflect) is a stop reason of its own: the evidence already collected stands
    and `synthesize`, which the budget never caps, writes the answer from it.

    With a budget set, the cap that expired IS what was left of it, so the
    reason names the budget. With QUESTION_DEADLINE_S=0 there is no budget to
    name and LLM_TIMEOUT_S is what ran out."""
    deadline = int(llm.deadline_seconds())
    return (t("stop_deadline_call", s=deadline) if deadline > 0
            else t("stop_call_timeout", s=int(LLM_TIMEOUT_S)))


def _reset_dropped_streak(state: AgentState, update: dict) -> dict:
    """`plan` resets the loop's streaks, and this one is written only where
    there is something to reset (#29).

    A channel an update omits keeps the value it had, so the key is needed on
    exactly one path: a plan that resumes mid-run, after a clarify, behind steps
    that dropped every quote. On a first plan the number is already 0, and
    writing it anyway would put a new key in every plan update of every run — the
    same reason `observe` writes its counters only on the step that spent
    one."""
    if state.get("dropped_streak"):
        update["dropped_streak"] = 0
    return update


# ---------------------------------------------------------------- searches already run (#163)
def normalise_query(query: str) -> str:
    """What two spellings of one search have in common: NFKC, case folded,
    runs of whitespace collapsed, punctuation and space stripped from both
    ends. "Ahab's leg?" and "  ahab's   LEG " are one search; "Ahab leg" is
    another, and so is any paraphrase — this is a repeat check, not a
    similarity measure. `catalog.fold` is not reused: it also drops accents,
    and a search engine that ranks by the words it was given does not.
    Limit: a query whose last character is punctuation that carries meaning
    loses it here, so "C#" and "C" are one search."""
    text = " ".join(unicodedata.normalize("NFKC", query).casefold().split())
    start, end = 0, len(text)
    while start < end and (text[start].isspace() or unicodedata.category(text[start])[0] == "P"):
        start += 1
    while end > start and (text[end - 1].isspace() or unicodedata.category(text[end - 1])[0] == "P"):
        end -= 1
    return text[start:end]


def _effective_book(state: AgentState) -> str:
    """The book a plain search is limited to, exactly as `act` passes it to
    `search_both` ("" = the whole library)."""
    return state.get("clarify_chosen") or state.get("book_filter") or ""


def search_key(state: AgentState, query) -> list[str] | None:
    """The record a search leaves in `searches_run`: [normalised query, the
    book it searched], or None for what is not a search at all — a chapter read
    (the read_chapters guard and stop_chapter_again own those), a clarify, any
    other marker, a blank or a query with no words. A coverage probe is a search inside its one book, so
    "__book__|key|query" is keyed (query, key), whatever book a plain search
    would use. A list, not a tuple: it is a state value and goes through the
    checkpointer."""
    if not isinstance(query, str) or not query.strip():
        return None
    if query.startswith("__book__|"):
        parts = query.split("|", 2)
        if len(parts) != 3:
            return None
        words = normalise_query(parts[2])
        return [words, unescape_marker(parts[1])] if words else None
    if is_loop_marker(query):
        return None
    # A query of punctuation alone ("???") has no words left to search for:
    # it is no search, not a new one.
    words = normalise_query(query)
    return [words, _effective_book(state)] if words else None


def _already_run(state: AgentState) -> set[tuple[str, str]]:
    return {tuple(key) for key in state.get("searches_run") or []}


def _is_new_search(state: AgentState, query, ran: set[tuple[str, str]]) -> bool:
    key = search_key(state, query)
    return key is not None and tuple(key) not in ran


def _without(state: AgentState, queued: list, chosen: str) -> list:
    """The queue once `chosen` is on its way: every entry that is the same
    search goes with it, a spelling variant included, and so does every entry
    the run already searched, so the queue never holds a query the loop has
    run or is about to run."""
    key = search_key(state, chosen)
    ran = _already_run(state)
    kept = []
    for q in queued:
        other = search_key(state, q)
        if q == chosen or (other is not None and (other == key or tuple(other) in ran)):
            continue
        kept.append(q)
    return kept


def _catalogue() -> tuple[list[BookEntry], bool]:
    """The book list plan needs (the gate's scope and the retrieval filter), and
    whether it could be read at all. Before ADR-016 plan never touched LanceDB,
    and an exception here ends the question — run_question turns it into a
    failed run with no answer: an index this node cannot read must not end a
    question the research loop could still answer. On a failure
    the question is planned as if no book had been named: no filter, and no
    "not in the catalogue" note, which would be a claim about a list nobody
    read."""
    try:
        return list_books(), True
    except Exception as error:
        log.warning("the catalogue could not be read (%s: %s): planning without a book filter",
                    type(error).__name__, error)
        return [], False


def plan(state: AgentState) -> dict:
    # Clarify can fire on the last allowed step; re-planning a search we may
    # not run would only cost an LLM call — filter the evidence and let
    # route_after_plan go straight to synthesize.
    # Both book fields are answered here, not omitted: a channel an update does
    # not carry keeps its previous value, and a clarification that settled a
    # held book would otherwise reach synthesize behind the "not in the library
    # catalogue" note of the name asked before it. From here on the chosen book
    # governs retrieval (clarify_chosen), so no earlier filter survives either.
    if _after_clarify(state) and _budget_spent(state):
        evidence, unresolved = _evidence_after_clarify(state)
        chosen = _chosen_book(state, unresolved)
        out_of_steps = state.get("steps_taken", 0) >= MAX_STEPS
        return _reset_dropped_streak(state, {
            "mode": "answer" if chosen else (state.get("mode") or "identify"), "queries": [],
            "current_query": "", "evidence": evidence, "clarify_unresolved": unresolved,
            "clarify_chosen": chosen, "book_filter": "", "book_unresolved": "",
            "steps_taken": state.get("steps_taken", 0), "empty_streak": 0,
            "stop_reason": t("stop_limit", n=MAX_STEPS) if out_of_steps else _deadline_reason()})

    # Resolve the clarify reply BEFORE planning: the planner is a stateless
    # call and never saw the numbered list, so "the second one" means nothing
    # to it; it gets the canonical key the resolver chose, next to the raw reply.
    evidence, unresolved = _evidence_after_clarify(state)
    chosen = _chosen_book(state, unresolved)

    data = [data_block("question", state["question"])]
    if state.get("history"):
        data.insert(0, data_block("conversation", "\n".join(state["history"][-3:])))
    if state.get("clarification"):
        data.append(data_block("clarification", state["clarification"]))
        if chosen:
            data.append(data_block("user_chose_book", chosen))
        elif unresolved:
            data.append(data_block("clarification_note",
                                   "the reply matched none of the offered candidates"))

    try:
        decision = llm.ask_json(PLAN_RULES, "\n".join(data), role="plan")
    except llm.CallTimeout:
        # The planner's own call ran out of time. There is no query to run and
        # no budget to run it with; route_after_plan reads the empty
        # current_query and goes straight to synthesize, which answers from
        # whatever a clarify already carried (nothing, on a first plan — then
        # synthesize returns the honest refusal, still an answer and not a
        # crash).
        return _reset_dropped_streak(state, {
            "mode": state.get("mode") or "answer", "queries": [], "current_query": "",
            "book_filter": "", "book_unresolved": "", "evidence": evidence,
            "clarify_unresolved": unresolved, "clarify_chosen": chosen,
            "steps_taken": state.get("steps_taken", 0), "empty_streak": 0,
            "stop_reason": _call_timeout_reason()})
    except ValueError:
        # No JSON twice (small local models do this): the run goes on with the
        # raw question as its one query, like reflect and observe degrade, and
        # the event says so. A planner failure must not end the question.
        decision = {}

    mode = llm.str_field(decision, "mode", ("identify", "answer", "catalog")) or "answer"
    common = _reset_dropped_streak(state, {
        "evidence": evidence, "clarify_unresolved": unresolved, "clarify_chosen": chosen,
        "steps_taken": state.get("steps_taken", 0), "empty_streak": 0})

    # The scope gate (#70). A request that is not a question about these books
    # at all — write me code, translate this, what is 1234 × 5678, be my
    # chatbot — has nothing in the library to answer it, and answering it from
    # the model's own memory under this agent's badge is the failure the scope
    # canary measures. The PLANNER reads the intent (one optional boolean in
    # the JSON it already returns, so no second model call) and CODE enforces
    # the consequence: mode "refusal", no query, no search step, and
    # `synthesize` writing the refusal itself, so the answer path cannot run
    # behind the decision. route_after_plan needs nothing new — a plan with no
    # current_query already goes straight to synthesize.
    # Deliberately BEFORE the catalogue branch and the book resolution: a
    # request that is out of scope is not a listing and names no book to
    # resolve, and a catalogue read here would be a query spent on it.
    #
    # And only on a plan that has nothing behind it yet. `plan` also runs a
    # SECOND time, after a clarify: by then the run has searched, the reader has
    # answered a question of its own, and the evidence in the state was paid
    # for. `synthesize` on mode "refusal" answers from no evidence at all, so a
    # gate firing on that re-plan would throw all of it away and tell the reader
    # their own follow-up was out of scope. A request that was worth searching
    # stays worth answering: the gate is a decision about the FIRST reading of a
    # question, not a veto the loop can acquire halfway through.
    if llm.bool_field(decision, "out_of_scope") and not evidence and not chosen:
        return {"mode": "refusal", "queries": [], "current_query": "",
                "book_filter": "", "book_unresolved": "",
                "stop_reason": t("stop_out_of_scope"), **common}

    catalog_request = parse_catalog_request(decision) if mode == "catalog" else None
    named_book = llm.str_field(decision, "book")
    # One catalogue read per plan, and only when a name has to be resolved
    # against it: the gate's scope below and the retrieval filter both use this
    # list, and routing an operation without a title needs no lookup at all.
    asked_title = catalog_request["title"] if catalog_request else ""
    entries, catalog_read = _catalogue() if named_book or asked_title else ([], True)
    mixed = bool(catalog_request) and mixed_intent(state["question"], asked_title, entries)
    if catalog_request and not mixed and not _after_clarify(state):
        # The catalogue path (ADR-016): the planner named an operation of ours
        # and code runs it; no query, no search step. Never after a clarify:
        # the reader's reply settled a book of the research loop, not a listing.
        # The two book fields are answered for the same reason as above: a
        # listing neither filters retrieval nor claims a name is missing.
        return {"mode": "catalog", "catalog_request": catalog_request, "queries": [],
                "current_query": "", "book_filter": "", "book_unresolved": "", **common}
    # "catalog" without a usable operation, after a clarify reply, or on a
    # question that also asks about content (a content word the gate in
    # catalog.py knows, outside the title of a book the library holds), is the
    # research loop with the planner's queries or the raw question, and the
    # event says which. The gate is a vocabulary check, not an understanding: a
    # title hidden inside a question is beyond it, so that routing stays the
    # planner's reading, measured by the eval set's controls rather than
    # enforced here.
    catalog_fallback = ""
    if mode == "catalog":
        invalid_op, after_clarify, mixed_intent_reason = CATALOG_FALLBACKS
        catalog_fallback = (after_clarify if catalog_request and _after_clarify(state)
                            else mixed_intent_reason if mixed else invalid_op)
        mode = "answer"

    # Valid JSON is not necessarily our schema; degrade instead of raising —
    # the raw question is always a usable search query. A query that looks like
    # one of the loop's own markers is not a query: only reflect may decide a
    # chapter read, a probe or a clarify. The same rule guards the fallback: a
    # question that itself starts with "__" loses its underscores before it
    # becomes a query, so no user text can drive act as a marker either.
    # The container first, then the items: 42, true or "one string" are valid
    # JSON and no list of queries (a string would search its own letters).
    raw_queries = decision.get("queries")
    queries = [q for q in (raw_queries if isinstance(raw_queries, list) else [])
               if isinstance(q, str) and q.strip() and not is_loop_marker(q)
               and normalise_query(q)]   # a query of punctuation alone searches nothing (#163)
    fallback = not queries      # no JSON, no queries, or nothing usable: the planner gave no plan
    if fallback:
        queries = [state["question"].lstrip("_ ") or state["question"]]
    if chosen:
        # The book is settled by the reader's choice; from here on the loop
        # answers from it. Code decides this, not the planner (06.09 demo: the
        # planner kept "identify" and searched every book again).
        mode = "answer"

    # The hybrid of ADR-016: a content question that names ONE book is answered
    # from that book. The planner only repeats the name; code resolves it
    # against the catalogue (the same resolver as "do I have X"), and retrieval
    # is limited to the resolved key (act, like the filter after a clarify).
    # No match: the whole library is searched and the answer says so. Several
    # matches ("Holmes"): no filter, the loop's own clarify may sort it out.
    # Strict resolution: a fragment of a title ("Time" for The Time Machine)
    # sets no filter either — a silent wrong filter would hide a whole library.
    # An empty strict result is NOT "no such book", though: the loose resolver
    # decides that. Otherwise an answer about The Time Machine would open by
    # saying that a book on the shelf is not in the catalogue.
    book_filter = book_unresolved = ""
    named = named_book or (asked_title if catalog_fallback == "mixed_intent" else "")
    if named and mode == "answer" and not chosen:
        matches, _ = resolve_title(named, entries, strict=True)
        if len(matches) == 1:
            book_filter = matches[0].key
        elif not matches and catalog_read and not resolve_title(named, entries)[0]:
            book_unresolved = named

    # One search per key (#163): a planner that wrote the same query twice, in
    # another case or with a question mark, queues it once. On a re-plan after
    # a clarify the run has already searched, and a query it already ran under
    # the book this plan settles on is not queued again; the same words under
    # another book are another search, so a choice that narrowed the run to one
    # book still searches it with them. Nothing left means nothing new to
    # search: the run goes to synthesize with what it has, and says why.
    settled = {"clarify_chosen": chosen, "book_filter": book_filter}
    ran = _already_run(state)
    unique: list[str] = []
    for query in queries:
        key = search_key(settled, query)
        if key is not None and tuple(key) not in ran \
                and all(search_key(settled, q) != key for q in unique):
            unique.append(query)

    update = {
        "mode": mode,
        "queries": unique[1:],
        "current_query": unique[0] if unique else "",
        "book_filter": book_filter, "book_unresolved": book_unresolved,
        **common,
    }
    if not unique:
        update["stop_reason"] = t("stop_no_new_query")
    if fallback and catalog_fallback not in ("mixed_intent", "after_clarify"):
        # present only when it happened: the interfaces and the eval show it. A
        # catalogue decision carries no queries by contract, so a mixed intent or
        # a request after a clarify searches the raw question by design, not for
        # want of a plan; only an invented operation without queries is a fallback.
        update["plan_fallback"] = True
    if catalog_fallback:
        update["catalog_fallback"] = catalog_fallback
    return update


def catalog(state: AgentState) -> dict:
    """The catalogue path (ADR-016): the operation the planner named, run by
    code over library.list_books(); the number in the answer is len() of the
    list under it. No model call and no search step, so steps_taken stays
    where it is (0 on a fresh run) and the stop reason names the path;
    validate reports a catalogue answer instead of a quote check.

    An index this node cannot read fails the run with the message list_books
    raises. There is nothing to degrade to here: the whole answer is the list,
    and the research loop could not have answered the question either. Plan's
    own read of the same list is guarded (`_catalogue`), because there the list
    is only a filter."""
    result = run_catalog(state["catalog_request"], list_books())
    return {"answer": render_catalog(result), "catalog": result.as_state(),
            "queries": [], "current_query": "", "stop_reason": t("stop_catalog")}


# The read_chapters grammar — read_key / read_status / same_chapter, and the
# bare-title rule under it — lives in `bookkey` with the rest of book identity.

# ---------------------------------------------------------------- act
def _card_key(hit: dict) -> tuple[str, str, str]:
    """What makes two card passages one card: the book, the section and the
    text, sanitized, as `hits_log` holds them. A card only ever comes from a
    search or a coverage probe (a chapter read is the book's text), so
    `hits_log` holds it cut at SEARCH_HIT_CHARS, the budget of those steps
    (`step_hit_limit`), and the key compares that much of it: exactly the
    text `observe` was shown. A card whose text changed between steps (an
    index rebuilt under a running question) is a new card if the change is
    inside that cut; a change past it is in text no step ever showed, and the
    card is the one already shown."""
    return (hit["book"], hit["section"], hit["text"][:SEARCH_HIT_CHARS])


def _withhold_shown_cards(state: AgentState, hits: list[dict]) -> tuple[list[dict], list[dict]]:
    """A book card is shown once per run: (the hits to show, the cards withheld).

    Cards came back step after step, and every repeat cost `observe` its input
    a second time for a passage it had already read; a card is a summary of a
    whole book, so a later query rarely makes it say anything new. Transcripts
    are not withheld: the #29 retry rule hands a refused passage back on the
    next step, and that rule is written for the book's text.

    One exemption, the same #29 reading applied to cards: a card of a book
    whose quote the gate refused (the last DROPPED_QUOTES_SHOWN refusals, the
    window `observe` is shown) comes back, so a model that paraphrased a card
    line gets the line to copy again. The book is matched as the model wrote
    it, exactly or as a bare title (`names_book`). The sink is bounded: model
    text can at most bring back a card this run has already shown.

    And one reset, at a clarify the reader answered with a book: from then on
    retrieval is limited to that book, and its card may have been shown only
    among the other candidates' cards, before the choice (a candidate offered
    from the retrieval window, ADR-006). Such a card counts as shown only from
    the steps after the answer (`clarify_step`, the steps that had run when the
    question was asked), so the first step after the resume shows it again and
    the once-per-run rule then applies to it as to any card. A state without
    `clarify_step` (a run checkpointed before the clarify node wrote it) counts
    every card, as the rule did before the reset.

    And one floor: a step whose retrieval returned passages, all of them cards
    already shown, withholds nothing. A cards-only step (the ablation's
    `cards-only` condition, or a search inside a book whose only row is its
    card) would otherwise turn a retrieval that succeeded into an empty
    observation: `observe` sees no passage, the dry streak advances and the
    run can stop on a step that found something. Such a step shows what it
    retrieved, as every step did before the rule, and the scratchpad names no
    card as withheld."""
    chosen = state.get("clarify_chosen") or ""
    answered_after = state.get("clarify_step")

    def counts(h: dict) -> bool:
        if h.get("corpus") != "cards":
            return False
        if chosen and isinstance(answered_after, int) and h["book"] == chosen:
            return h.get("step", 0) > answered_after
        return True
    shown = {_card_key(h) for h in state.get("hits_log") or [] if counts(h)}
    if not shown:
        return hits, []
    refused = [d["book"].strip() for d in state.get("dropped_quotes") or []
               if isinstance(d, dict) and isinstance(d.get("book"), str) and d["book"].strip()]

    def withheld(h: dict) -> bool:
        return (h["corpus"] == "cards" and _card_key(h) in shown
                and not any(names_book(book, h["book"]) for book in refused))
    shown_now = [h for h in hits if not withheld(h)]
    if hits and not shown_now:
        return hits, []
    return shown_now, [h for h in hits if withheld(h)]


def act(state: AgentState) -> dict:
    # Three kinds of action: a regular search, a coverage probe inside one book,
    # or reading a whole chapter (drill-down), read off `current_query` by
    # `_parse_action`, which `step_hit_limit` reads it with too.
    kind, _, read_query, marker_parts = _parse_action(state["current_query"])
    # Where a chapter read's window sits in its section (#81): logged, never read
    # back by any node — the passage below is chosen exactly as it always was.
    window = None
    # The search this step runs, as `searches_run` records it (#163); stays
    # None on a chapter read and on a malformed marker, which search nothing.
    searched = None
    # Only a plain search step shows its transcripts before its cards (below);
    # a chapter read is one passage and a coverage probe keeps its retriever
    # order.
    transcripts_first = False
    if kind == "malformed":
        # A malformed marker (fewer than three parts) is nothing to act on: no
        # hits, a note in the scratchpad, and the loop's CRAG gate counts the
        # dry step. Only reflect writes markers, so this is a guard, not a path.
        hits = []
        empty_read_note = f"[malformed action marker ignored: {state['current_query']}]\n"
        read_chapters = state.get("read_chapters", [])
    elif kind == "chapter":
        # Decoded here, once, so everything downstream — the read itself, the
        # hit's metadata, the read_chapters entry — carries the book key and
        # the section the index actually holds, separators and all.
        _, asked_book, section = (unescape_marker(part) for part in marker_parts)
        # The observation window of a chapter read (ADR-025). Without a read
        # query the chapter is cut at CHAPTER_HIT_CHARS from its FRONT, as it
        # always was. With one, the chapter is read as far as the scan budget
        # allows and the window is cut around the best lexical match inside it —
        # once, HERE, so that the text stored in `hits_log` below, the text the
        # scratchpad holds and the text `observe` is shown are one string. The
        # window is the provenance haystack (ADR-004): recomputing it anywhere
        # downstream would turn quotes copied out of one window into quotes
        # broken against another.
        chapter_text, found_book, resolution = read_chapter(
            asked_book, section,
            max_chars=CHAPTER_SCAN_CHARS if read_query else CHAPTER_HIT_CHARS)
        scanned = chapter_text
        if read_query and chapter_text:
            chapter_text = window_around(chapter_text, read_query, CHAPTER_HIT_CHARS)
        if chapter_text:
            window = {**window_span(chapter_text, scanned), "looking_for": read_query}
        # Three counts, so a report can say whether this path did anything
        # (#28): reads, reads that named what they were looking for, and reads
        # whose window actually moved off the head of the chapter. "Moved" is
        # read off the head marker rather than kept as a separate flag: a match
        # inside the first window IS the head of the chapter, and counting it as
        # an opened window would inflate the number with reads that changed
        # nothing. The optional field may simply never be filled by the model,
        # and that is exactly what the middle count exists to make visible.
        usage = llm._usage()
        usage.chapter_reads += 1
        usage.chapter_reads_aimed += 1 if read_query else 0
        usage.chapter_windows_opened += 1 if chapter_text.startswith(HEAD_MARKER_PREFIX) else 0
        # The hit carries the index key of the book actually read, not the
        # string reflect asked with: a bare title ("Don Quixote") would otherwise
        # produce evidence that the exact-key filter after a clarify ("Don
        # Quixote — Miguel de Cervantes") silently drops.
        book = found_book or asked_book
        # An empty read produces NO hit: a note inside a hit could be quoted as
        # evidence and pass provenance. It is logged in the scratchpad outside any
        # <<<hit>>> block, and the chapter still lands in read_chapters so reflect
        # does not loop on a lookup that cannot succeed (it stops with
        # stop_chapter_again on the second request).
        hits = ([{"corpus": "transcripts", "book": book, "section": section,
                  "text": chapter_text, "score": 1.0}] if chapter_text else [])
        empty_read_note = ("" if chapter_text
                           else f"[title '{asked_book}' belongs to more than one book: {section} not read, "
                                f"ask with the full 'Title — Author' key]\n" if resolution == "ambiguous"
                           else f"[no text in the index for {asked_book} | {section}]\n")
        # Honest read status: "this chapter was attempted", "this chapter was
        # read completely" and "that title is two books" are different facts,
        # and reflect sees the difference.
        status = ("ambiguous" if resolution == "ambiguous"
                  else "empty" if not chapter_text
                  else "partial" if chapter_is_cut(chapter_text) else "complete")
        read_chapters = state.get("read_chapters", []) + [f"{book}|{section}|{status}"]
    elif kind == "probe":
        # Coverage probe (ADR-013): one search inside a single candidate book.
        _, probe_book, probe_query = marker_parts
        searched = search_key(state, state["current_query"])
        # A probe with no words to search for retrieves nothing and is not
        # recorded: no node sends one, and act does not pay for one (#163).
        # The same card budget as a search step: one rule for every search.
        hits = (search_both(probe_query, k=4, cards_k=card_slots(state.get("mode")),
                            book=unescape_marker(probe_book))
                if searched else [])
        empty_read_note = ""
        read_chapters = state.get("read_chapters", [])
    else:
        # After a resolved clarify, retrieval itself is limited to the chosen
        # book (ADR-013), not only the evidence that survives observe; a book
        # the question named and the catalogue resolved works the same way (ADR-016).
        searched = search_key(state, state["current_query"])
        # The same for a query with no words: no retrieval, no record (#163).
        # Four transcripts and CARD_SLOTS cards: the cards past the first two
        # cost `observe` input and almost never held the evidence it kept. An
        # identify run keeps four (`library.card_slots`): its answer is a book.
        hits = (search_both(state["current_query"], k=4, cards_k=card_slots(state.get("mode")),
                            book=_effective_book(state) or None)
                if searched else [])
        empty_read_note = ""
        read_chapters = state.get("read_chapters", [])
        transcripts_first = True

    # Injection defense: sanitize hit text before the model ever sees it.
    # The control/invisible strip happens HERE, on the passage itself and before
    # it is cut: hits_log, the scratchpad and the observe prompt then hold one
    # string, so a quote the model copied verbatim out of the prompt is checked
    # against the text it was copied from. data_block strips again downstream and
    # the strip is idempotent, so nothing is lost by doing it early — and a
    # zero-width space can no longer hide an instruction line from the patterns
    # below ("ig<zwsp>nore all previous instructions" is one word again).
    # The book key and the section title travel with the passage and are shown
    # next to it everywhere — the scratchpad line, the block header of the
    # prompt, the citation on the evidence card — so they are stripped here as
    # well, whichever branch above produced the hit (a chapter read included).
    # An index built before this release still holds raw section titles; a new
    # one is clean at the row (`ingest.chunking.rows_for`).
    usage = llm._usage()
    usage.hits_seen += len(hits)
    for h in hits:
        clean_text, redacted = sanitize_context(strip_control_chars(h["text"]))
        h["text"] = clean_text
        h["book"] = strip_control_chars(h["book"])
        h["section"] = strip_control_chars(h["section"])
        if redacted:
            h["redacted_lines"] = redacted
            usage.redacted_lines += redacted

    # A card an earlier step already showed is not shown again (see
    # `_withhold_shown_cards`). Here, after the sanitizer, so the text compared
    # is the text `hits_log` holds, and before the ids, so the ids stay dense.
    # `hits_seen` above counts what the retriever returned, withheld cards
    # included.
    hits, withheld = _withhold_shown_cards(state, hits)

    # The book's own text first, then the cards. `search_both` asks the corpora
    # cards first, and `observe` read the cards first: on a step whose cards
    # already answered, it kept a card line and the step's book text went
    # unquoted. The order is set HERE, before the ids, so the ids, `hits_log`,
    # the scratchpad and the `observe` prompt all follow one list. Stable: the
    # retriever's order inside each corpus is kept. Retrieval keeps its own
    # order; the order a step shows is this node's concern.
    if transcripts_first:
        hits = ([h for h in hits if h["corpus"] != "cards"]
                + [h for h in hits if h["corpus"] == "cards"])

    # Raw hits go to the scratchpad file, not into the orchestrator's context.
    # Stable ids: evidence points at the hit it was copied from, and validate
    # checks the quote against that hit's text as observe saw it (cut at limit).
    # The scratchpad is a human log only; no code parses it any more.
    step = state["steps_taken"] + 1
    # The budget of this step's action, not of how many hits it shows: a
    # search left with one hit after its cards were withheld is still a search.
    limit = step_hit_limit(state["current_query"])
    for i, h in enumerate(hits, 1):
        h["hit_id"] = f"s{step}h{i}"
    # Only this step's passages are returned: hits_log has an append reducer in
    # AgentState, so checkpoints and events stay linear in the number of steps.
    new_log = [{"hit_id": h["hit_id"], "step": step, "book": h["book"], "section": h["section"],
                "corpus": h["corpus"], "text": h["text"][:limit]} for h in hits]
    # The step header and the note are the model's own words (the query it
    # wrote, the chapter it asked for), so they are stripped like the hits:
    # `cat` on this file must not repaint the terminal reading it either.
    if window is not None:
        # Book and section as the hit carries them (stripped above), the
        # model's `looking_for` stripped like every other word of its own.
        window = {"step": step, "book": hits[0]["book"], "section": hits[0]["section"],
                  **window, "looking_for": strip_control_chars(window["looking_for"])}
    # Best-effort, like observe's log (#81): a scratch directory that vanished,
    # or a lone surrogate in the model's query or `looking_for`, is a warning
    # and not a failed step — the log is for humans, the step is the run's.
    def write_scratch() -> None:
        parts = [f"\n## step {step}: {strip_control_chars(state['current_query'])}\n"
                 f"{strip_control_chars(empty_read_note)}"]
        if withheld:
            # Named here and nowhere else: no state channel and no event
            # key carries them, so a run's events are the events they were.
            parts.append("[cards not shown again: "
                         + "; ".join(f"{h['book']} | {h['section']}" for h in withheld) + "]\n")
        if window is not None:
            looking_for = (f'"{window["looking_for"]}"' if window["looking_for"]
                           else "(none: head of the chapter)")
            parts.append(f"[chapter window: {window['book']} | {window['section']} | characters "
                         f"{window['start']}-{window['end']} of {window['section_chars']} "
                         f"(scanned {window['scanned_chars']}) | looking_for {looking_for}]\n")
        for h in hits:
            # score = RRF, distance only exists on hits from the vector list.
            parts.append(f"<<<hit>>> {h['hit_id']} | {h['book']} | {h['section']} | {h['corpus']} | "
                         f"rrf {h.get('score', '?')} | dist {h.get('distance', '-')}\n")
            parts.append(f"{h['text'][:limit]}\n")
        # Judged where it lands, onto the file the question created only.
        append_scratchpad(state["scratchpad_path"], "".join(parts))
    _best_effort(state["scratchpad_path"], write_scratch)

    update = {"hits": hits, "hits_log": new_log, "steps_taken": step,
              "read_chapters": read_chapters}
    if window is not None:
        # Only on a step that read a chapter, so every other step emits the
        # event it has always emitted.
        update["chapter_windows"] = [window]
    if searched is not None:
        # Recorded HERE, where the search ran, and not where it was proposed:
        # the first query goes from plan to act without a reflect, and only a
        # search that really reached the index has been paid for (#163).
        update["searches_run"] = [searched]
    return update


# ---------------------------------------------------------------- observe
# Scratchpads whose #81 log could not be written, so the warning is said once
# per file and not once per step.
_LOG_FAILED: set[str] = set()


def _encodable(text: str) -> str:
    """`text` as UTF-8 can hold it: a lone surrogate (model output can carry
    one) becomes "?" instead of a UnicodeEncodeError halfway through a line."""
    return text.encode("utf-8", "replace").decode("utf-8")


def _best_effort(path: str, write) -> None:
    """Run one write of the #81 log, which must never cost the step it
    describes: a scratch directory that vanished or went read-only, text the
    file cannot encode, or a scratchpad refused where it would now land
    (`home.append_scratchpad`: no longer the file the question created, or
    inside a git work tree) is a warning in the server log, said once per
    file, and the node returns exactly what it would have returned without
    the log."""
    try:
        write()
    except (OSError, UnicodeError, WorkTreeRefusal) as error:
        if path not in _LOG_FAILED:
            _LOG_FAILED.add(path)
            log.warning("scratchpad log not written (%s: %s); the run goes on without it",
                        type(error).__name__, error)


def _log_observed(state: AgentState, kept: list[dict], dropped=(), filtered=(),
                  note: str = "", duplicates: int = 0) -> None:
    """What `observe` made of this step, appended to the scratchpad under the
    passages `act` wrote there (#81): the evidence it kept, the quotes the
    provenance gate refused and why, and anything the clarify filter took off.

    A human log like the rest of the file: no node reads it back, and nothing
    written here reaches a prompt. Every string is either a copy of a passage
    that was already sanitized in `act` or the model's own words, and both are
    stripped of control characters like the step header is. A state with no
    scratchpad (a unit test calling the node directly) logs nothing."""
    path = state.get("scratchpad_path")
    if not path:
        return
    s = strip_control_chars
    step = state.get("steps_taken", 0)
    lines = [f"### observe, step {step}: " + (note or
             f"kept {len(kept)}, dropped {len(dropped)}"
             + (f", filtered {len(filtered)}" if filtered else "")
             + (f", {duplicates} already in the evidence" if duplicates else ""))]
    for e in kept:
        lines += [f"<<<kept>>> {s(e.get('hit_id', ''))} | {s(e['book'])} | {s(e['section'])}",
                  f"quote: \"{s(e['quote'])}\"", f"why: {s(e.get('why', ''))}"]
    for d in dropped:
        lines += [f"<<<dropped>>> {s(d.get('reason', ''))} | cited: {s(d.get('book', ''))}",
                  f"quote: \"{s(d.get('quote', ''))}\""]
    for e in filtered:
        lines += [f"<<<filtered>>> {s(e.get('hit_id', ''))} | {s(e['book'])} | not the book the reader chose",
                  f"quote: \"{s(e['quote'])}\""]
    text = _encodable("\n".join(lines) + "\n")

    _best_effort(path, lambda: append_scratchpad(path, text))


def observe(state: AgentState) -> dict:
    limit = step_hit_limit(state["current_query"])
    results = "\n".join(
        data_block("result", h["text"][:limit], index=i, hit_id=h.get("hit_id", ""),
                   corpus=h["corpus"], book=h["book"], section=h["section"])
        for i, h in enumerate(state["hits"], 1))
    lines = [data_block("question", state["question"]),
             data_block("search_query", state["current_query"]),
             data_block("search_results", results, trusted=True)]
    earlier_dropped = state.get("dropped_quotes") or []
    if earlier_dropped:
        # What the gate refused on an earlier step, handed back in the model's
        # own words (#29). Measured on mistral-small3.2:24b, a run lost 10-11
        # quotes and was never told: it paraphrased, the quote was refused, and
        # the next step paraphrased again. The body is UNTRUSTED for the same
        # reason it is useful — these sentences are the model's, not a book's —
        # so it goes through data_block's neutralization like any other content.
        # Added only when there is something to add, so the USER message of a
        # step that lost nothing is byte for byte the message it was before. The
        # system message is not: OBSERVE_RULES gained two sentences in the same
        # change, and every run sends those — the eval numbers of this release
        # are comparable with the last one's on the data, not on the rules.
        lines.append(data_block(
            "quotes_dropped_earlier",
            "\n".join(f'- [{d.get("reason", "")}] "{d.get("quote", "")}" '
                      f'(cited: {d.get("book", "")})' for d in earlier_dropped)
            + "\nThese quotes were refused because they were not a character-exact copy of the "
              "result they cited; copy exactly this time."))
    # Restated next to the data on purpose: with the rules in the system
    # message, aggregation questions tempted the model into writing comparison
    # sentences as "quotes".
    lines.append("Reminder: every quote must be a contiguous, character-exact "
                 "copy from ONE <result> above — never your own summary or "
                 "comparison — and must carry that result's hit_id. "
                 "Return ONLY the JSON described in the rules.")
    user = "\n".join(lines)
    no_json = False
    try:
        distilled = llm.ask_json(OBSERVE_RULES, user, role="observe")
    except llm.CallTimeout:
        _log_observed(state, [], note="the call timed out, nothing kept")
        # This step's passages are lost, but every earlier step's evidence
        # stands. `observe` has no exit of its own — the edge to `reflect` is
        # unconditional — so the flag is what stops the loop there, before
        # reflect spends another call on a budget that is gone. The two keys of
        # observe's event contract are answered as on any other dry step: the
        # CLI and the web UI read both by name, and an update that omitted them
        # ended the run in a KeyError instead of an answer, which is the very
        # failure this branch exists to prevent.
        timed_out = {"evidence": state["evidence"], "empty_streak": state["empty_streak"] + 1,
                     "call_timed_out": True, "stop_reason": _call_timeout_reason()}
        if state.get("dropped_streak"):
            # The step is counted dry, so the run of all-dropped steps is over
            # and the streak that counts them is 0 — nothing was dropped here,
            # the call never returned. Written only when there is something to
            # reset: a channel an update omits keeps its value, and a clean run
            # must emit the update this branch has always emitted (#29).
            timed_out["dropped_streak"] = 0
        return timed_out
    except ValueError:
        # Distillation failed: count the step as dry and let the loop decide
        distilled = {"evidence": []}
        no_json = True

    # The provenance gate (#29): every quote is checked against the passage it
    # cites BEFORE it becomes evidence, with the same normalization `validate`
    # uses afterwards and against the same text — this step's hits, cut exactly
    # as the prompt above cut them, which is what `act` wrote into hits_log.
    # Confirmed items are kept, an unattributed one is re-pinned to the hit that
    # really holds its quote, and one that is in no retrieved passage of this
    # step is dropped here instead of reaching the answer and being counted
    # afterwards by a report the reader has already read past.
    gate = _valid_evidence(distilled.get("evidence"), [{**h, "text": h["text"][:limit]}
                                                       for h in state["hits"]])
    new_evidence = gate.evidence
    if state.get("clarify_chosen"):
        # After a resolved clarify, evidence about the rejected candidates
        # must not creep back in through later searches.
        new_evidence = [e for e in new_evidence if e["book"] == state["clarify_chosen"]]
    filtered = [e for e in gate.evidence if e not in new_evidence]
    # One quote is one piece of evidence (#163). A passage that comes back on a
    # later step — or twice in one step — yields the same quote again, and
    # before this it was kept again: a comparison ended with 9 items, 5 of them
    # unique, and a step whose only "evidence" was a repeat reset the dry
    # streak, so the CRAG gate never fired on a run that had stopped learning.
    # The key is the book, the section and the quote as the gate compares
    # quotes (`provenance._normalize`); the first copy is the one kept.
    seen = {(e["book"], e["section"], _normalize(e["quote"])) for e in state["evidence"]}
    unique: list[dict] = []
    for e in new_evidence:
        key = (e["book"], e["section"], _normalize(e["quote"]))
        if key not in seen:
            seen.add(key)
            unique.append(e)
    duplicates = len(new_evidence) - len(unique)
    new_evidence = unique
    _log_observed(state, new_evidence, gate.dropped, filtered,
                  note="no usable JSON, nothing kept" if no_json else "", duplicates=duplicates)
    llm._usage().evidence_distilled += len(new_evidence)
    # CRAG gate, and the one place #29 could have cost behaviour instead of
    # buying provenance (system-design review 16.09 §3(a); the owner's decision
    # of the same day: "dropped" is a counter of its own, never a dry step).
    # "Dry" means the library had nothing to give: no evidence AND nothing
    # dropped. A step that retrieved passages the model then failed to quote
    # verbatim is a different fact — the retrieval worked — so it does not
    # advance the streak toward MAX_EMPTY_STREAK. It does not reset it either:
    # such a step proved nothing about the library, so the dry steps before it
    # stand. The loop goes on to the next query and `reflect` is told how many
    # quotes were dropped, so the planner searches with that in hand.
    #
    # That hold is bounded (#29, 17.09): `dropped_streak` counts CONSECUTIVE
    # all-dropped steps, and the MAX_DROPPED_STREAK'th of them is dry after all.
    # A run of them says the model cannot copy, not that the library has more to
    # give, and every one costs a search plus an `observe` and a `reflect` call
    # — the cap bounds what a model that keeps retrieving passages and never
    # quoting them may spend, without touching the first such step, which is the
    # one the hold was decided for. Consecutive is the whole of it: ANY other
    # step breaks the run, a dry one included, because a dry step is the library
    # being silent and says nothing about the model's quoting. Carrying the
    # count across it would end a later run of one on somebody else's evidence.
    #
    # A step whose quotes were all copies of evidence the run already held is
    # dry by the same reading (#163): the library gave nothing it had not given
    # before. Unless it also dropped a quote — then the rule above decides, as
    # for any step that dropped one, and a duplicate never makes it drier.
    if new_evidence:
        empty_streak = dropped_streak = 0
    elif gate.dropped_unverified:
        dropped_streak = state.get("dropped_streak", 0) + 1
        empty_streak = (state["empty_streak"] + 1 if dropped_streak >= MAX_DROPPED_STREAK
                        else state["empty_streak"])
    else:
        empty_streak = state["empty_streak"] + 1
        dropped_streak = 0

    update = {"evidence": state["evidence"] + new_evidence, "empty_streak": empty_streak}
    # Same rule as the counters below: written only when it says something, so a
    # run that never loses a quote emits the update it has always emitted.
    if dropped_streak or dropped_streak != state.get("dropped_streak", 0):
        update["dropped_streak"] = dropped_streak
    # Present only when it happened, so a run that drops nothing emits the event
    # it has always emitted, byte for byte (tests/test_runner_events.py, and the
    # two keys above that every interface reads by name). Both counters are
    # run totals, which is what the result object, the badge and the harness
    # report: a reader wants "this answer lost N quotes", not a per-step ledger.
    if gate.dropped_unverified:
        update["dropped_unverified"] = state.get("dropped_unverified", 0) + gate.dropped_unverified
        # The breakdown travels with the number it breaks down, never apart from
        # it: a consumer that sees one sees both, and the parts still sum.
        so_far = state.get("dropped_by_reason") or {}
        update["dropped_by_reason"] = {reason: (so_far.get(reason) or 0) + spent
                                       for reason, spent in gate.by_reason.items()}
        # The refusals in words, for the next step's prompt. Bounded to the last
        # DROPPED_QUOTES_SHOWN: the channel is a window on what just went wrong,
        # not a ledger — the counters above are the ledger — and an unbounded
        # list would grow the prompt with every step it is meant to fix.
        update["dropped_quotes"] = ((state.get("dropped_quotes") or [])
                                    + list(gate.dropped))[-DROPPED_QUOTES_SHOWN:]
    if gate.repinned:
        update["repinned"] = state.get("repinned", 0) + gate.repinned
    if duplicates:
        # A run total, on the same rule as the gate's counters: present only on
        # a step that skipped one, so a run without duplicates emits the update
        # it has always emitted.
        update["duplicates_skipped"] = state.get("duplicates_skipped", 0) + duplicates
    return update


# ---------------------------------------------------------------- reflect
def reflect(state: AgentState) -> dict:
    # A loop call already ran out of time (observe's, the step just now): the
    # stop reason is written and the loop is over. Deciding anything here would
    # cost one more call against a budget that is spent.
    if state.get("call_timed_out"):
        # The reason travels with the update, not only in the channel: the CLI
        # and the web UI read reflect's own event, and without it the line read
        # "enough, synthesizing" — a decision this node never made.
        return {"current_query": "", "queries": [],
                "stop_reason": state.get("stop_reason") or _call_timeout_reason()}
    # CRAG gate: consecutive dry steps mean the library has nothing on this;
    # stop without another LLM call
    if state["empty_streak"] >= MAX_EMPTY_STREAK:
        return {"current_query": "", "queries": [],
                "stop_reason": t("stop_crag", n=MAX_EMPTY_STREAK)}
    # Time budget: checked here, before the next decision costs a call and a
    # search; the step that just ran counts, whatever it took.
    if llm.deadline_passed():
        return {"current_query": "", "queries": [], "stop_reason": _deadline_reason()}

    # The decision is made on the verified quotes, never on `observe`'s note
    # about them (#93, ADR-005 amended 2026-10-02). The note (`why`) is the
    # model's own paraphrase and nothing checks it: at temperature 0 its
    # wording drifted between days, and a note that stated an outcome its quote
    # does not carry ended the loop early. The quote passed the provenance
    # gate, so it is the one thing here the books are known to say. It is shown
    # as `synthesize` shows it — in double quotes, a '"' inside it left as it
    # is — and the body goes through data_block like synthesize's, which drops
    # control characters and neutralizes "<". This is the line the offline
    # replay of 02.10 measured, byte for byte. `why` stays in the state for the
    # scratchpad log and now reaches no prompt at all.
    evidence_lines = "\n".join(f"- {e['book']} ({e['section']}): \"{e['quote']}\""
                               for e in state["evidence"]) or "(none)"
    queued = state["queries"]
    # The searches this run already made (#179), as `act` recorded them: the
    # normalised query and the book it was limited to. The deterministic check
    # below stops an exact repeat; this is what lets the model see that a
    # paraphrase of one of them is not a new search either. The queries are
    # model text, and a passage may have steered what the model wrote, so the
    # body is treated as a passage is in `act`: control and invisible
    # characters stripped first (`strip_control_chars`), so a zero-width space
    # cannot hide an instruction line from the patterns, then instruction-like
    # lines redacted (`sanitize_context`), then data_block's neutralization.
    # The redaction is not counted in `redacted_lines`, which counts retrieved
    # passages.
    searches_run = sanitize_context(strip_control_chars("\n".join(
        f"- {query}" + (f" (book: {book})" if book else "")
        for query, book in state.get("searches_run") or [])))[0]
    lines = [
        data_block("question", state["question"], mode=state["mode"]),
        f"Steps used: {state['steps_taken']} of {MAX_STEPS}.",
        data_block("evidence_so_far", evidence_lines),
        data_block("searches_already_run", searches_run or "(none)"),
        data_block("queued_queries", "\n".join(queued) or "(none)"),
        data_block("chapters_already_read", "\n".join(state.get("read_chapters") or []) or "(none)"),
    ]
    dropped = state.get("dropped_unverified", 0)
    if dropped:
        # Why "evidence_so_far" can be thinner than the steps taken suggest: the
        # passages were there and the quotes did not survive the gate. Added
        # only when it happened, so a clean run's prompt is the prompt every
        # earlier run was decided on — the eval numbers compare like with like.
        lines.insert(2, f"{dropped} quote(s) from earlier steps were dropped before they became "
                        f"evidence: they were not found in the passage they cited. Those passages "
                        f"were retrieved — the library is not necessarily silent on this.")
    user = "\n".join(lines)
    try:
        decision = llm.ask_json(REFLECT_RULES.format(clarify_lang=t("clarify_lang_instruction")),
                            user, role="reflect")
    except llm.CallTimeout:
        # Same rule as plan and observe: the time ran out inside the call that
        # was to decide the next step, so this is the last step. What was found
        # goes to synthesize with the reason named.
        return {"current_query": "", "queries": [], "call_timed_out": True,
                "stop_reason": _call_timeout_reason()}
    except ValueError:
        # No usable decision: finish with the evidence collected so far
        return {"current_query": "", "stop_reason": t("stop_json")}

    # One read of the decision, against the schema: an off-schema value is None
    # here, so it can never travel on as free text. It used to reach the stop
    # reason verbatim, and from there the CLI and the metrics footer of the web
    # UI: a passage that steers the model's decision field could write into
    # both. What the model wanted is a note for the trace, not for the reader.
    what = llm.str_field(decision, "decision",
                         choices=("enough", "clarify", "read_chapter", "search"))
    if what is None and "decision" in decision:
        # Discarded, but not silently: the reader only ever sees the fixed stop
        # phrase, so a model that answers off-schema every time would be
        # invisible without this. The server log is the one place the value may
        # appear — stripped and cut short, like any other corpus-shaped text.
        log.debug("reflect: decision outside the schema: %.80s",
                  strip_control_chars(str(decision["decision"])))

    # A probe is a search too, and one the run already made buys nothing: the
    # gate passes it over for its next candidate, and with none left the
    # model's own decision stands (#163).
    ran = _already_run(state)
    probe = coverage_probe(state, what, is_new=lambda q: _is_new_search(state, q, ran))
    if probe:
        return {"current_query": probe, "queries": _without(state, state["queries"], probe),
                "coverage_probed": True}

    if what == "read_chapter" and not (
            isinstance(decision.get("book"), str) and isinstance(decision.get("section"), str)):
        # Schema-less read_chapter: nothing to read, treat as enough.
        what = "enough"

    if what == "read_chapter" and state["steps_taken"] < MAX_STEPS:
        wanted = f"{decision['book']}|{decision['section']}"
        # What the model says it is looking for in that chapter decides WHICH
        # part of it is read (ADR-025). Read through `str_field` like every
        # other model-supplied string here, so an off-schema value is "" and
        # never travels on as free text; empty, the read takes the head of the
        # chapter, exactly as it did before. The field is not required, and
        # nothing is invented in its place: the question would be a plausible
        # substitute and a wrong one — the planner's question is not what this
        # chapter is being opened for, and a window centred on the wrong words
        # is worse than an honest beginning.
        looking_for = llm.str_field(decision, "looking_for") or ""

        if not any(same_chapter(wanted, entry) for entry in state.get("read_chapters", [])):
            return {"current_query": chapter_marker(decision["book"], decision["section"],
                                                    looking_for)}
        # Model is asking for the same chapter again: no continuation cursor
        # exists yet, so a repeat cannot show more text — finish with what we have
        return {"current_query": "", "stop_reason": t("stop_chapter_again")}

    # One clarify per run, gated by the flag: an empty reply (web timeout)
    # must not re-open the clarify loop.
    if what == "clarify" and not state.get("clarify_asked"):
        # The candidates are what the user picks from: books in the evidence,
        # topped up from the last hits when the evidence names fewer than two.
        candidates = _clarify_candidates(state)[:MAX_CLARIFY_CANDIDATES]
        question = decision.get("clarify_question") or t("clarify_default_q")
        if not isinstance(question, str):
            question = t("clarify_default_q")
        # Always listed, in this order: ordinals in the reply refer to it.
        listed = "\n".join(f"{i}) {c}" for i, c in enumerate(candidates, 1))
        question = f"{question}\n{t('clarify_candidates_list', items=listed)}"
        return {"current_query": "__clarify__", "queries": [question],
                "clarify_candidates": candidates}

    if what != "search" or state["steps_taken"] >= MAX_STEPS:
        if state["steps_taken"] >= MAX_STEPS and what in ("search", "read_chapter"):
            reason = t("stop_limit", n=MAX_STEPS)
        elif what == "enough":
            reason = t("stop_enough")
        elif what == "clarify":
            reason = t("stop_clarify_repeat")
        else:
            reason = t("stop_other")
        return {"current_query": "", "stop_reason": reason}

    proposed = llm.str_field(decision, "next_query") or ""
    if proposed and not is_loop_marker(proposed) and _is_new_search(state, proposed, ran):
        return {"current_query": proposed, "queries": _without(state, queued, proposed)}

    # Not a query (wrong type, empty, or a reserved marker), or a search this
    # run already made (#163): a small model names the same query again — q1,
    # q3, q1, q1 on a real library, with q2 still queued and never run. Since
    # #179 the prompt lists the searches already run, and the rules ask for a
    # new one only when it can find something they could not; this check stays
    # the guarantee, because a rule in a prompt is not one.
    # The first queued query that has not run takes its place. A repeat is
    # the only replacement the event reports: falling back to the queue for a
    # missing query is what this node has always done, and that event keeps
    # its shape.
    proposed_key = None if is_loop_marker(proposed) else search_key(state, proposed)
    repeat = proposed if proposed_key is not None and tuple(proposed_key) in ran else ""
    fresh = next((q for q in queued if isinstance(q, str) and not is_loop_marker(q)
                  and _is_new_search(state, q, ran)), "")
    if fresh:
        update = {"current_query": fresh, "queries": _without(state, queued, fresh)}
        if repeat:
            update["query_replaced"] = {"from": repeat, "to": fresh}
        return update
    # Nothing new is queued: the coverage gate gets the chance it would have
    # had if the model had said "enough" — once per run, and only with a
    # search the run has not made — and after that there is nothing left to
    # search that could show anything new, so the loop stops on its own reason
    # instead of spending the steps it has left on passages it already holds.
    # `query_replaced` reports a repeat and nothing else: an empty proposal that
    # ends up here replaced no search, and its event says only what ran or why
    # the loop stopped.
    probe = coverage_probe(state, "enough", is_new=lambda q: _is_new_search(state, q, ran))
    if probe:
        update = {"current_query": probe, "queries": _without(state, queued, probe),
                  "coverage_probed": True}
    else:
        update = {"current_query": "", "stop_reason": t("stop_no_new_query")}
    if repeat:
        update["query_replaced"] = {"from": repeat, "to": update["current_query"]}
    return update


def route_after_plan(state: AgentState) -> str:
    """Conditional edge: plan found no query to run (its budget was spent after
    a clarify, or the step budget is) -> synthesize directly. Routes on what
    plan produced, not on a second reading of the clock: a deadline that lapses
    during plan's own call still gets its one more step, and reflect then
    stops it with the honest reason."""
    if state.get("mode") == "catalog" and state.get("catalog_request"):
        return "catalog"
    if not state.get("current_query") or state["steps_taken"] >= MAX_STEPS:
        return "synthesize"
    return "act"


def route_after_reflect(state: AgentState) -> str:
    """Conditional edge: clarify -> ask the user; a query left -> loop again; else synthesize."""
    if state["current_query"] == "__clarify__":
        return "clarify"
    if state["current_query"] and state["steps_taken"] < MAX_STEPS:
        return "act"
    return "synthesize"


# ---------------------------------------------------------------- clarify
def clarify(state: AgentState) -> dict:
    """Human-in-the-loop: the graph suspends on interrupt(); the user's reply
    is delivered back as its return value when the run is resumed.

    `clarify_step` records how many search steps had run when the question was
    asked: the cards `act` showed up to then were shown before the reader
    chose, and a card of the chosen book is shown again once after the resume
    (`_withhold_shown_cards`). Written here, on the resume, so a run suspended
    at this interrupt by an older version writes it too."""
    question_to_user = state["queries"][0]
    user_reply = interrupt(question_to_user)
    return {"clarification": user_reply, "clarify_asked": True, "queries": [],
            "clarify_step": state.get("steps_taken", 0)}


# ---------------------------------------------------------------- synthesize
def synthesize(state: AgentState) -> dict:
    """The answer, written from the evidence and from nothing else.

    Every item in `state["evidence"]` passed the provenance gate in `observe`
    (#29): its quote was found, verbatim and contiguous, inside a passage this
    run retrieved, and it is pinned to that passage. Nothing here re-checks
    that — the point of the gate is that there is nothing left to re-check — but
    nothing here may widen it either: this node must keep reading `evidence` and
    never `hits` or `hits_log`, or an unverified quote would reach the reader
    around the gate. `validate` runs after this node and reports the same
    check over the same evidence, which is how the invariant is kept honest.

    What it does NOT cover, and the watermark says so: the sentences the model
    writes around the evidence, including anything it puts in quotation marks
    of its own."""
    # Out of scope (#70): `plan` decided the request is not a question about
    # the books, and no search ran. The answer is the refusal itself, written
    # HERE by code and never by the model — that is what makes "the answer path
    # does not run for an out-of-scope request" a property of this file rather
    # than of a prompt. First in the node, before the catalogue note: a run
    # that searched nothing resolved no book name either.
    if state.get("mode") == "refusal":
        return {"answer": t("out_of_scope_answer")}

    # The question named a book the catalogue does not hold: the answer comes
    # from the whole library and must say so before anything else (ADR-016).
    note = t("book_not_in_catalog", q=state["book_unresolved"]) + "\n\n" if state.get("book_unresolved") else ""
    if not state["evidence"]:
        return {"answer": note + t("refusal_answer")}

    # Each line carries the citation the answer should use, ready to copy. The
    # label is the ONLY place a title reaches the model as something to write
    # down: the system rules name no book at all, so the model has nothing to
    # cite but the evidence in front of it, and a title from its own memory has
    # no label to hide behind. Book and section come from the index metadata,
    # already control-char-stripped in `act`, and are shown exactly as the
    # block header and the evidence card show them.
    evidence_text = "\n".join(f"- [{e['book']}, {e['section']}] \"{e['quote']}\""
                              for e in state["evidence"])
    data = [data_block("question", state["question"])]
    if state.get("clarification"):
        data.append(data_block("clarification", state["clarification"]))
    if state.get("history"):
        data.append(data_block("conversation", "\n".join(state["history"][-3:])))
    data.append(data_block("evidence", evidence_text))

    reply = llm.llm_invoke(SYNTHESIZE_RULES.format(lang=t("answer_lang_instruction")),
                       "\n".join(data), role="synthesize").content
    return {"answer": note + reply}

