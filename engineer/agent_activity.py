"""Short lived, user scoped activity for the chat progress panel."""

import asyncio
from collections import OrderedDict, deque
from contextlib import contextmanager
from contextvars import ContextVar
from time import monotonic, time
from uuid import uuid4

CURRENT = ContextVar("chat_activity", default=None)
UNIT = ContextVar("activity_unit", default=None)
RUNS = OrderedDict()


def prune():
    cutoff = monotonic() - 900
    for key, (started, _) in list(RUNS.items()):
        if started < cutoff:
            del RUNS[key]


@contextmanager
def track(user_id, run_id):
    events = deque(maxlen=200)
    if run_id:
        prune()
        RUNS[(user_id, run_id)] = monotonic(), events
        RUNS.move_to_end((user_id, run_id))
        while len(RUNS) > 128:
            RUNS.popitem(last=False)
    with capture(events):
        yield events


@contextmanager
def capture(events, on_change=None):
    token = CURRENT.set((events, on_change))
    try:
        yield
    finally:
        CURRENT.reset(token)


def read(user_id, run_id):
    prune()
    record = RUNS.get((user_id, run_id))
    return list(record[1]) if record else []


@contextmanager
def activity_unit(unit):
    token = UNIT.set(unit)
    try:
        yield
    finally:
        UNIT.reset(token)


@contextmanager
def activity(kind, name, *, detail=None):
    context = CURRENT.get()
    if context is None:
        yield {}
        return
    events, on_change = context
    entry = {"id": uuid4().hex, "kind": kind, "name": name, "status": "running", "startedAt": int(time() * 1000)}
    if detail:
        entry["detail"] = detail
    if (unit := UNIT.get()) is not None:
        entry["unit"] = unit
    events.append(entry)
    if on_change:
        on_change()
    try:
        yield entry
    except asyncio.CancelledError:
        entry["status"] = "stopped"
        raise
    except Exception:
        entry["status"] = "failed"
        raise
    else:
        if entry["status"] == "running":
            entry["status"] = "done"
    finally:
        entry["endedAt"] = int(time() * 1000)
        if on_change:
            on_change()
