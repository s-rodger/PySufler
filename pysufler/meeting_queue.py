"""Profile-local queue. An execution lease keeps duplicate windows from running a job."""

from contextlib import contextmanager
from hashlib import sha256
import time
import uuid

from .meeting_store import atomic_json, lock_record, read_json


WORKFLOWS = ("processMeeting", "continueProcessing", "retryProcessing")


class MeetingQueue:
    def __init__(self, library):
        location = sha256(str(library.root.resolve()).casefold().encode()).hexdigest()[:16]
        self.folder = library.base / "meeting-queues" / (library.key + "-" + location)
        self.file = self.folder / "queue.json"
        self._running = None

    def read(self):
        return read_json(self.file, [])

    @contextmanager
    def _edit(self):
        self.folder.mkdir(parents=True, exist_ok=True)
        with lock_record(self.folder):
            tasks = self.read()
            yield tasks
            atomic_json(self.file, tasks)

    @contextmanager
    def _lease(self):
        directory = self.folder / ".execution"
        directory.mkdir(parents=True, exist_ok=True)
        with lock_record(directory):
            yield

    def recover(self):
        if not self.file.is_file():
            return
        try:
            with self._lease():
                with self._edit() as tasks:
                    for task in tasks:
                        if task["status"] == "running":
                            task.update(status="interrupted", message="Работа была прервана. Можно продолжить.")
        except RuntimeError:
            # Another window owns the queue. It alone may finish the task.
            pass

    def public(self):
        fields = ("id", "kind", "title", "meeting", "status", "message", "seconds", "stage", "engine")
        return [{key: task[key] for key in fields if key in task} for task in self.read()]

    def enqueue(self, kind, title, payload, binding, meeting=""):
        with self._edit() as tasks:
            if len(tasks) >= 100:
                raise RuntimeError("В очереди 100 записей. Уберите завершённые задачи.")
            if kind in WORKFLOWS and any(row["kind"] in WORKFLOWS and row["meeting"] == meeting
                                         and row["status"] in ("queued", "running") for row in tasks):
                raise RuntimeError("Эта встреча уже в очереди.")
            tasks.append(dict(id=uuid.uuid4().hex, kind=kind, title=title, payload=payload, meeting=meeting,
                              binding=binding, status="queued", seconds=0, message=""))

    def change(self, task_id, action):
        with self._edit() as tasks:
            task = next((row for row in tasks if row["id"] == task_id), None)
            if not task or task["status"] == "running":
                raise RuntimeError("Сначала остановите активную задачу.")
            if action == "remove":
                tasks.remove(task)
            elif action == "cancel" and task["status"] == "queued":
                task.update(status="cancelled", message="Отменено до запуска")
            elif action == "resume" and task["status"] in ("interrupted", "error", "cancelled"):
                task.update(status="queued", message="")
            else:
                raise RuntimeError("Действие недоступно для этого состояния задачи.")

    def claim(self):
        if self._running or not any(task["status"] == "queued" for task in self.read()):
            return None
        lease = self._lease()
        try:
            lease.__enter__()
        except RuntimeError:
            return None
        try:
            with self._edit() as tasks:
                task = next((row for row in tasks if row["status"] == "queued"), None)
                if task:
                    task.update(status="running", message="")
            if task:
                self._running = (task, lease, time.monotonic())
                return task
        except Exception:
            lease.__exit__(None, None, None)
            raise
        lease.__exit__(None, None, None)
        return None

    def finish(self, status, message, stage="", meeting="", engine=""):
        if not self._running:
            return
        active, lease, started = self._running
        self._running = None
        try:
            with self._edit() as tasks:
                for task in tasks:
                    if task["id"] == active["id"]:
                        task.update(status=status, message=message, stage=stage, engine=engine,
                                    seconds=round(active["seconds"] + time.monotonic() - started, 1))
                        if meeting:
                            task["meeting"] = meeting
                        break
        finally:
            lease.__exit__(None, None, None)
