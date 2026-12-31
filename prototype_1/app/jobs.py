"""Background jobs: two worker threads inside the server process, one for slow AI calls and uploads
(SLOW) and one for everything else, each running one job at a time.

A job is a row in the `job` table (status queued -> running -> done | failed),
polled by the pages through HTMX. Handlers are registered with @handler(kind)
and get their own DB session. On startup, jobs left `running` by a crash or a
restart are queued again.

Tests create the app with start_worker=False and call runner.run_all().
"""

import logging
import threading
import traceback
from collections.abc import Callable

from sqlalchemy import select, update
from sqlalchemy.orm import Session, sessionmaker

from app.models import Job
from app.models.base import utcnow

log = logging.getLogger("app.jobs")

# kind -> fn(db, job, ctx) ; ctx gives settings and progress()
HANDLERS: dict[str, Callable] = {}
SLOW = {"read_receipt", "send_drive"}


def handler(kind: str):
    def deco(fn):
        HANDLERS[kind] = fn
        return fn
    return deco


class JobContext:
    def __init__(self, db: Session, job: Job, settings, runner: "JobRunner"):
        self.db, self.job, self.settings, self.runner = db, job, settings, runner

    def progress(self, done: int, total: int) -> None:
        self.job.progress = int(100 * done / max(total, 1))
        self.db.commit()


class JobRunner:
    def __init__(self, Session: sessionmaker, settings):
        self.Session, self.settings = Session, settings
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []

    def enqueue(self, db: Session, kind: str, target: str | None = None) -> Job:
        """Queue a job (commits). An identical job that is still queued is reused."""
        job = db.scalar(select(Job).where(Job.kind == kind, Job.target == target, Job.status == "queued"))
        if job is None:
            job = Job(kind=kind, target=target)
            db.add(job)
        db.commit()
        self._wake.set()
        return job

    def start(self) -> None:
        with self.Session() as db:
            db.execute(update(Job).where(Job.status == "running").values(status="queued", progress=0))
            db.commit()
        self._threads = [threading.Thread(target=self._loop, args=(slow,), name=f"jobs-{'slow' if slow else 'main'}",
                                          daemon=True) for slow in (False, True)]
        for t in self._threads:
            t.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        for t in self._threads:
            t.join(timeout=5)

    def _loop(self, slow: bool) -> None:
        while not self._stop.is_set():
            try:
                ran = self.run_one(slow)
            except Exception:  # never let the worker die
                log.exception("job runner error")
                ran = False
            if not ran:
                self._wake.wait(timeout=2)
                self._wake.clear()

    def run_one(self, slow: bool | None = None) -> bool:
        """Run the oldest queued job (slow: only / none of the SLOW kinds). False if there was none."""
        with self.Session() as db:
            q = select(Job).where(Job.status == "queued").order_by(Job.created_at).limit(1)
            if slow is not None:
                q = q.where(Job.kind.in_(SLOW) if slow else Job.kind.not_in(SLOW))
            job = db.scalar(q)
            if job is None:
                return False
            job.status, job.started_at, job.progress = "running", utcnow(), 0
            db.commit()
            try:
                fn = HANDLERS.get(job.kind)
                if fn is None:
                    raise RuntimeError(f"no handler for job kind '{job.kind}'")
                fn(db, job, JobContext(db, job, self.settings, self))
                job.status, job.progress = "done", 100
            except Exception as e:  # noqa: BLE001  (any failure is the job's result)
                db.rollback()
                job = db.get(Job, job.id)
                job.status = "failed"
                job.message = (str(e) if getattr(e, "for_user", False) else f"{type(e).__name__}: {e}")[:1000]
                log.error("job %s (%s) failed:\n%s", job.id, job.kind, traceback.format_exc())
            job.finished_at = utcnow()
            db.commit()
            return True

    def run_all(self) -> int:
        n = 0
        while self.run_one():
            n += 1
        return n
