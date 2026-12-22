"""Cola de trabajos en SQLite: sobrevive a un reinicio y reintenta los fallos pasajeros.

Un trabajo se borra al terminar. Si el servicio se para a medias, sigue en la tabla y se retoma al
arrancar. Hay un solo trabajador, así que no hacen falta bloqueos entre trabajos.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Tuple

from .db import DB

# Espera antes de cada reintento: dos minutos, un cuarto de hora y una hora.
RETRY_DELAYS = (120, 900, 3600)
MAX_ATTEMPTS = len(RETRY_DELAYS) + 1


@dataclass(frozen=True)
class Task:
    id: int
    action: str
    args: Tuple[Any, ...]
    label: str
    attempts: int

    @classmethod
    def from_row(cls, row: Dict[str, Any]) -> "Task":
        return cls(row["id"], row["action"], tuple(json.loads(row["args"])), row["label"], row["attempts"])


class TaskQueue:
    def __init__(self, db: DB, clock: Callable[[], float] = time.time):
        self.db = db
        self.clock = clock

    def put(self, action: str, *args: Any, label: str = "") -> bool:
        """Añade un trabajo. Si ya hay uno igual esperando, no lo repite: lo adelanta y devuelve False."""
        encoded = json.dumps(list(args), ensure_ascii=False)
        waiting = self.db.one("SELECT id FROM tasks WHERE action = ? AND args = ? AND started IS NULL", (action, encoded))
        if waiting:
            self.db.execute("UPDATE tasks SET not_before = MIN(not_before, ?) WHERE id = ?", (self.clock(), waiting["id"]))
            return False
        self.db.execute(
            "INSERT INTO tasks (action, args, label, not_before) VALUES (?, ?, ?, ?)",
            (action, encoded, label or action, self.clock()),
        )
        return True

    def next(self) -> Optional[Task]:
        """El siguiente trabajo que toca, ya marcado como empezado."""
        now = self.clock()
        row = self.db.one("SELECT * FROM tasks WHERE not_before <= ? ORDER BY not_before, id LIMIT 1", (now,))
        if not row:
            return None
        self.db.execute("UPDATE tasks SET started = ?, attempts = attempts + 1 WHERE id = ?", (now, row["id"]))
        row["attempts"] += 1
        return Task.from_row(row)

    def done(self, task: Task) -> None:
        self.db.execute("DELETE FROM tasks WHERE id = ?", (task.id,))

    def retry(self, task: Task, wait: float = 0) -> float:
        """Vuelve a poner el trabajo en la cola para más tarde. Devuelve los segundos de espera."""
        delay = max(RETRY_DELAYS[min(task.attempts, len(RETRY_DELAYS)) - 1], wait)
        self.db.execute("UPDATE tasks SET started = NULL, not_before = ? WHERE id = ?", (self.clock() + delay, task.id))
        return delay

    def drop(self, action: str, *args: Any) -> None:
        """Quita un trabajo que ya no tiene sentido y aún no ha empezado."""
        self.db.execute("DELETE FROM tasks WHERE action = ? AND args = ? AND started IS NULL",
                        (action, json.dumps(list(args), ensure_ascii=False)))

    def pending(self) -> List[Task]:
        return [Task.from_row(r) for r in self.db.query("SELECT * FROM tasks ORDER BY not_before, id")]

    def recover(self) -> Tuple[List[Task], List[Task]]:
        """Al arrancar: los trabajos que quedaron a medias. Devuelve (los que se retoman, los que se abandonan)."""
        resumed, dropped = [], []
        for row in self.db.query("SELECT * FROM tasks WHERE started IS NOT NULL ORDER BY id"):
            task = Task.from_row(row)
            if task.attempts >= MAX_ATTEMPTS:  # puede que sea el propio trabajo lo que tira el servicio
                self.done(task)
                dropped.append(task)
            else:
                self.db.execute("UPDATE tasks SET started = NULL WHERE id = ?", (task.id,))
                resumed.append(task)
        return resumed, dropped
