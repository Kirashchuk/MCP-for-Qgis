import threading
from datetime import datetime, timedelta, timezone


def _utc_now():
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


class MonitoringScheduler:
    def __init__(self, service, interval_seconds=21600, initial_delay_seconds=5, job_kwargs=None):
        if int(interval_seconds) < 300:
            raise ValueError("Scheduler interval must be at least 300 seconds.")
        self.service = service
        self.interval_seconds = int(interval_seconds)
        self.initial_delay_seconds = max(0, int(initial_delay_seconds))
        self.job_kwargs = dict(job_kwargs or {})
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._thread = None
        self._manual_pending = False
        self._run_finished = threading.Event()
        self._state = {
            "enabled": True,
            "running": False,
            "last_started_at": None,
            "last_completed_at": None,
            "last_job_id": None,
            "last_state": None,
            "last_error": None,
            "next_run_at": None,
            "interval_seconds": self.interval_seconds,
            "job_parameters": dict(self.job_kwargs),
        }

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._set_next(self.initial_delay_seconds)
        self._thread = threading.Thread(target=self._loop, name="monitoring-scheduler", daemon=True)
        self._thread.start()

    def stop(self, timeout=10):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=timeout)
        with self._lock:
            self._state["running"] = False
            self._state["next_run_at"] = None

    def status(self):
        with self._lock:
            return dict(self._state) | {"thread_alive": bool(self._thread and self._thread.is_alive())}

    def wait_for_run(self, timeout=None):
        return self._run_finished.wait(timeout)

    def run_now(self):
        with self._lock:
            if self._state["running"] or self._manual_pending:
                return {"accepted": False, "reason": "scheduler job already running"}
            self._manual_pending = True
        thread = threading.Thread(target=self._run_manual, name="monitoring-scheduler-manual", daemon=True)
        thread.start()
        return {"accepted": True}

    def _run_manual(self):
        with self._lock:
            self._manual_pending = False
        self._run_once()

    def _loop(self):
        if self._stop.wait(self.initial_delay_seconds):
            return
        while not self._stop.is_set():
            self._run_once()
            self._set_next(self.interval_seconds)
            if self._stop.wait(self.interval_seconds):
                break

    def _run_once(self):
        with self._lock:
            if self._state["running"]:
                return
            self._state.update({
                "running": True,
                "last_started_at": _utc_now(),
                "last_error": None,
                "next_run_at": None,
            })
            self._run_finished.clear()
        try:
            result = self.service.run_job(**self.job_kwargs)
            with self._lock:
                self._state.update({
                    "last_job_id": result.get("job_id"),
                    "last_state": result.get("state"),
                    "last_completed_at": _utc_now(),
                })
        except Exception as exc:
            with self._lock:
                self._state.update({
                    "last_state": "failed",
                    "last_error": str(exc),
                    "last_completed_at": _utc_now(),
                })
        finally:
            with self._lock:
                self._state["running"] = False
            self._run_finished.set()

    def _set_next(self, delay_seconds):
        next_run = datetime.now(timezone.utc) + timedelta(seconds=delay_seconds)
        with self._lock:
            self._state["next_run_at"] = next_run.isoformat().replace("+00:00", "Z")
