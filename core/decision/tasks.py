"""One authoritative task-state store.

Every request - typed, voice, local or planned - gets a record here and every
record reaches a terminal state.  That is what lets the UI leave its Working
state on cancellation, provider failure and unexpected exceptions.
"""
from __future__ import annotations

import itertools
import threading
import time
from dataclasses import dataclass, field
from typing import Callable

from core.decision.schema import TaskState


@dataclass
class TaskRecord:
    id: str
    state: TaskState = TaskState.PENDING
    intent: str = ""
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    message: str = ""
    history: list[tuple[str, float]] = field(default_factory=list)

    def snapshot(self) -> dict:
        return {"id": self.id, "state": self.state.value, "intent": self.intent,
                "updated_at": self.updated_at, "message": self.message[:200],
                "history": [state for state, _ in self.history]}


class TaskStore:
    def __init__(self, *, clock: Callable[[], float] = time.time, capacity: int = 200) -> None:
        self._lock = threading.RLock()
        self._records: dict[str, TaskRecord] = {}
        self._order: list[str] = []
        self._counter = itertools.count(1)
        self._clock = clock
        self._capacity = max(1, capacity)
        self._listeners: list[Callable[[dict], None]] = []

    def subscribe(self, callback: Callable[[dict], None]) -> None:
        with self._lock:
            self._listeners.append(callback)

    def _publish(self, record: TaskRecord) -> None:
        with self._lock:
            listeners = list(self._listeners)
        event = record.snapshot()
        for listener in listeners:
            try:
                listener(dict(event))
            except Exception:
                pass

    def begin(self, intent: str = "") -> TaskRecord:
        with self._lock:
            task_id = f"turn-{next(self._counter)}"
            record = TaskRecord(task_id, TaskState.PENDING, intent, self._clock(), self._clock())
            record.history.append((TaskState.PENDING.value, record.created_at))
            self._records[task_id] = record
            self._order.append(task_id)
            while len(self._order) > self._capacity:
                self._records.pop(self._order.pop(0), None)
        self._publish(record)
        return record

    def transition(self, task_id: str, state: TaskState, message: str = "") -> TaskRecord:
        with self._lock:
            record = self._records.get(task_id)
            if record is None:
                raise KeyError(task_id)
            if record.state.terminal:
                return record
            record.state = TaskState(state)
            record.updated_at = self._clock()
            if message:
                record.message = message
            record.history.append((record.state.value, record.updated_at))
        self._publish(record)
        return record

    def finish(self, task_id: str, state: TaskState, message: str = "") -> TaskRecord:
        state = TaskState(state)
        if not state.terminal:
            raise ValueError("finish() requires a terminal state")
        return self.transition(task_id, state, message)

    def get(self, task_id: str) -> TaskRecord | None:
        with self._lock:
            return self._records.get(task_id)

    def active(self) -> list[TaskRecord]:
        with self._lock:
            return [self._records[key] for key in self._order
                    if key in self._records and not self._records[key].state.terminal]

    def recent(self, limit: int = 20) -> list[dict]:
        with self._lock:
            return [self._records[key].snapshot() for key in self._order[-limit:] if key in self._records]


TASKS = TaskStore()
