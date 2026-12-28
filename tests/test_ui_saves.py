"""The web chat's saves, which Chainlit starts and never waits for
(`asyncio.create_task(data_layer...)`). No browser and no server: app.py's data
layer and schema, and the tasks created the way Chainlit creates them.

Two things are made worse than life, so that a race fails every time and not
once in a hundred runs: `strict_sqlite` holds each write open before its commit
and lets nobody wait for its lock; `hold_first_step_write` delays the first
write of a step, which lets a later one overtake it.
"""
import asyncio
import contextlib
import importlib
import logging
import sqlite3
import sys
from types import SimpleNamespace

import pytest

pytest.importorskip("chainlit")

from chainlit.context import context_var                     # noqa: E402  (after the skip)
from chainlit.data.sql_alchemy import SQLAlchemyDataLayer     # noqa: E402
from chainlit.types import Feedback                           # noqa: E402
from sqlalchemy import event                                  # noqa: E402
from sqlalchemy.util import await_only                        # noqa: E402

UI_MODULE = "ask_your_library.ui.app"
THREAD = "t1"


@pytest.fixture
def app(monkeypatch, tmp_path):
    """app.py on a chat db of its own, with the reader already in `users`."""
    monkeypatch.setenv("CHAINLIT_AUTH_SECRET", "test-secret")
    monkeypatch.setenv("AYL_ALLOW_DEFAULT_LOGIN", "1")
    monkeypatch.setenv("AYL_ALLOW_START_WITHOUT_KEY", "1")
    monkeypatch.setenv("AYL_CHAINLIT_DIR", str(tmp_path / "chainlit"))
    sys.modules.pop(UI_MODULE, None)
    module = importlib.import_module(UI_MODULE)
    with contextlib.closing(sqlite3.connect(module.CHAT_DB_PATH)) as db, db:
        db.execute("INSERT INTO users VALUES ('u1', 'admin', '{}', '2026-01-01')")
    return module


def rows(app, query: str) -> list[tuple]:
    """What is in the file now, read past the layer."""
    with contextlib.closing(sqlite3.connect(app.CHAT_DB_PATH)) as db:
        return db.execute(query).fetchall()


def strict_sqlite(layer, commit_seconds: float = 0.005) -> None:
    @event.listens_for(layer.engine.sync_engine, "connect")
    def no_waiting(connection, _record):
        connection.execute("PRAGMA busy_timeout = 0")

    @event.listens_for(layer.engine.sync_engine, "commit")
    def slow_commit(connection):
        if connection.connection.driver_connection.in_transaction:      # a write, not a read
            await_only(asyncio.sleep(commit_seconds))


def hold_first_step_write(monkeypatch, seconds: float = 0.2) -> None:
    original, held = SQLAlchemyDataLayer.execute_sql, []

    async def execute_sql(self, query, parameters):
        if "INSERT INTO steps" in query and not held:
            held.append(query)
            await asyncio.sleep(seconds)
        return await original(self, query, parameters)
    monkeypatch.setattr(SQLAlchemyDataLayer, "execute_sql", execute_sql)


def save_step(layer, number: int) -> list[asyncio.Task]:
    """One agent step as Chainlit saves it: empty when it opens, whole when it closes."""
    step = {"id": f"s{number}", "threadId": THREAD, "name": "act", "type": "tool", "streaming": False,
            "createdAt": f"2026-01-01T00:00:{number:02}Z"}
    return [asyncio.create_task(layer.create_step({**step, "output": ""})),
            asyncio.create_task(layer.update_step({**step, "output": f"text {number}"}))]


def save_thread(layer) -> list[asyncio.Task]:
    """The thread's own: its owner on the first message, its settings on a disconnect."""
    return [asyncio.create_task(layer.update_thread(thread_id=THREAD, name="a question", user_id="u1")),
            asyncio.create_task(layer.update_thread(thread_id=THREAD, metadata={"chat_profile": "English"}))]


def run(app, scenario):
    """`scenario(layer)`, and every task it left behind finished before the engine goes."""
    async def go():
        context_var.set(SimpleNamespace(session=None))
        layer = app.data_layer()
        try:
            return await scenario(layer)
        finally:
            others = asyncio.all_tasks() - {asyncio.current_task()}
            await asyncio.gather(*others, return_exceptions=True)
            await layer.engine.dispose()
    return asyncio.run(asyncio.wait_for(go(), timeout=60))


def texts(count: int) -> list[str]:
    return [f"text {number}" for number in range(count)]


def saved_texts(app) -> list[str]:
    return [output for output, in rows(app, "SELECT output FROM steps ORDER BY createdAt")]


def test_saves_made_at_once_are_all_kept(app, caplog):
    """A whole answer's saves in one moment, and a reader rating it: nothing
    lost, no step left blank, and no statement met another one's lock."""
    async def scenario(layer):
        strict_sqlite(layer)
        await asyncio.gather(
            *save_thread(layer), *(task for n in range(12) for task in save_step(layer, n)),
            *(layer.upsert_feedback(Feedback(forId=f"s{n}", threadId=THREAD, value=1)) for n in range(12)))

    with caplog.at_level(logging.WARNING, logger="chainlit"):
        run(app, scenario)
    assert saved_texts(app) == texts(12)
    assert rows(app, "SELECT userIdentifier, name FROM threads") == [("admin", "a question")]
    assert rows(app, "SELECT count(*) FROM feedbacks") == [(12,)]
    assert "database is locked" not in caplog.text


def test_a_reload_waits_for_the_saves_before_it(app, monkeypatch):
    """The page gets one snapshot and nothing refreshes it, so the read has to
    come after the saves already started: the thread's own, then its steps'."""
    hold_first_step_write(monkeypatch)

    async def scenario(layer):
        tasks = save_thread(layer)
        await asyncio.sleep(0)
        thread = await layer.get_thread(THREAD) or {}
        tasks += [task for n in range(5) for task in save_step(layer, n)]
        await asyncio.sleep(0)
        steps = (await layer.get_thread(THREAD) or {"steps": []})["steps"]
        await asyncio.gather(*tasks)
        return thread.get("userIdentifier"), thread.get("metadata"), [step["output"] for step in steps]

    assert run(app, scenario) == ("admin", '{"chat_profile": "English"}', texts(5))
    assert saved_texts(app) == texts(5)


@pytest.mark.parametrize("steps", [0, 2])
def test_closing_waits_for_the_saves_before_it(app, steps):
    """Chainlit ends the process with os._exit right after close(), so the file
    is read before any task gets another turn: what is not in it is lost."""
    async def scenario(layer):
        strict_sqlite(layer, commit_seconds=0.05)
        tasks = save_thread(layer) + [task for n in range(steps) for task in save_step(layer, n)]
        await layer.close()
        at_exit = saved_texts(app), rows(app, "SELECT userIdentifier FROM threads")
        await asyncio.gather(*tasks)
        return at_exit

    assert run(app, scenario) == (texts(steps), [("admin",)])


def test_a_save_that_fails_or_is_cancelled_does_not_hold_up_the_next(app, monkeypatch):
    """Between a step's two writes: one save cancelled in the queue, one that
    raises inside the layer, one that SQLite refuses."""
    hold_first_step_write(monkeypatch)

    async def scenario(layer):
        created, finished = save_step(layer, 0)
        await asyncio.sleep(0)          # the first is being written, the second waits for it
        finished.cancel()
        raises = asyncio.create_task(layer.create_step({"id": "no-thread"}))
        refused = asyncio.create_task(layer.create_step({"id": "bad", "threadId": THREAD, "tags": ["a list"]}))
        _, last = save_step(layer, 0)
        ended = await asyncio.gather(created, finished, raises, refused, last, return_exceptions=True)
        return [type(result).__name__ for result in ended]

    assert run(app, scenario) == ["NoneType", "CancelledError", "KeyError", "NoneType", "NoneType"]
    assert rows(app, "SELECT id, output FROM steps") == [("s0", "text 0")]


def test_what_the_reader_deletes_stays_deleted(app, monkeypatch):
    """A save landing after the delete would write the step or the conversation back."""
    hold_first_step_write(monkeypatch)

    async def scenario(layer):
        await asyncio.gather(*save_step(layer, 0), layer.delete_step("s0"))
        after_step = saved_texts(app)
        tasks = save_step(layer, 1) + save_step(layer, 2) + save_thread(layer)
        await asyncio.sleep(0)
        await layer.delete_thread(THREAD)
        await asyncio.gather(*tasks)
        return after_step

    assert run(app, scenario) == []
    assert rows(app, "SELECT id FROM steps") + rows(app, "SELECT id FROM threads") == []
