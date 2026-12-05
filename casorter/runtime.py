"""Long-running sorter: loads OCR + classifier once, watches the intake folder, single instance."""
from __future__ import annotations

import collections
import logging
import os
import subprocess
import sys
import threading
from datetime import datetime
from pathlib import Path
from typing import Optional

from . import config, engine as cs
from .laya import describe, load_backend

log = logging.getLogger("casorter")

# --------------------------------------------------------------------------- #
# Live log for the dashboard
# --------------------------------------------------------------------------- #
LOG_LINES: "collections.deque[dict]" = collections.deque(maxlen=500)
_log_seq = 0


class RingHandler(logging.Handler):
    def emit(self, record: logging.LogRecord) -> None:
        global _log_seq
        _log_seq += 1
        LOG_LINES.append({
            "id": _log_seq,
            "time": datetime.fromtimestamp(record.created).strftime("%H:%M:%S"),
            "level": record.levelname,
            "msg": record.getMessage(),
        })


def setup_logging() -> None:
    root = logging.getLogger()
    if any(isinstance(h, RingHandler) for h in root.handlers):
        return
    root.setLevel(logging.INFO)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%H:%M:%S")
    try:
        fh = logging.FileHandler(config.app_dir() / "casorter.log", encoding="utf-8")
        fh.setFormatter(fmt)
        root.addHandler(fh)
    except OSError:
        pass
    if sys.stderr is not None:  # windowed builds have no console
        sh = logging.StreamHandler()
        sh.setFormatter(fmt)
        root.addHandler(sh)
    root.addHandler(RingHandler())
    for noisy in ("werkzeug", "ppocr", "paddlex", "PIL"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


# --------------------------------------------------------------------------- #
# Single instance (works on Windows and macOS)
# --------------------------------------------------------------------------- #
_lock_fh = None


def acquire_instance_lock() -> bool:
    global _lock_fh
    path = config.app_dir() / "instance.lock"
    fh = open(path, "a+")
    try:
        if sys.platform == "win32":
            import msvcrt

            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fh.close()
        return False
    _lock_fh = fh
    return True


# --------------------------------------------------------------------------- #
# OS helpers
# --------------------------------------------------------------------------- #
def reveal(path: Path) -> None:
    """Show a file (selected) or open a folder in Finder / Explorer."""
    path = Path(path)
    if sys.platform == "win32":
        if path.is_file():
            subprocess.Popen(["explorer", "/select,", str(path)])
        else:
            os.startfile(str(path))  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.Popen(["open", "-R", str(path)] if path.is_file() else ["open", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path if path.is_dir() else path.parent)])


# --------------------------------------------------------------------------- #
# Engine
# --------------------------------------------------------------------------- #
class Engine:
    def __init__(self) -> None:
        self.settings = config.load()
        self.state = "starting"     # starting | loading | ready | error
        self.error = ""
        self.ocr_name = ""
        self.laya_name = ""
        self.sorter: Optional[cs.Sorter] = None
        self.observer = None
        self.watching = False
        self.busy = 0
        self._lock = threading.Lock()
        self.apply_settings()

    def apply_settings(self) -> None:
        s = self.settings
        cs.configure(s["firm_root"], s["financial_year"], s["confidence_threshold"], s["gstin_check"])

    def load(self) -> None:
        self.state = "loading"
        try:
            cs.ensure_folders()
            ocr = cs.OCREngine()
            self.ocr_name = ocr.name
            backend = load_backend(self.settings.get("laya", "auto"))
            self.laya_name = describe(backend)
            laya = cs.LayaClassifier(backend) if backend else None
            self.sorter = cs.Sorter(classifier=cs.HybridClassifier(laya), ocr=ocr)
            self.state = "ready"
            log.info("Engine ready - OCR: %s | Laya: %s | firm drive: %s", ocr.name, self.laya_name, cs.FIRM_ROOT)
            self.start_watch()
            self.process_now()
        except Exception as exc:
            self.state, self.error = "error", f"{type(exc).__name__}: {exc}"
            log.exception("Engine failed to load")

    def change_firm_root(self) -> None:
        """Called after settings change: re-point the watcher at the (new) firm drive."""
        was = self.watching
        self.stop_watch()
        self.apply_settings()
        cs.ensure_folders()
        if was and self.state == "ready":
            self.start_watch()
            self.process_now()

    def start_watch(self) -> bool:
        if self.state != "ready" or self.watching:
            return self.watching
        from watchdog.events import FileSystemEventHandler
        from watchdog.observers import Observer

        engine = self

        class Handler(FileSystemEventHandler):
            def on_created(self, e):
                if not e.is_directory:
                    engine.submit(Path(e.src_path))

            def on_moved(self, e):
                if not e.is_directory:
                    engine.submit(Path(e.dest_path))

        self.observer = Observer()
        self.observer.schedule(Handler(), str(cs.INTAKE_DIR), recursive=True)
        self.observer.start()
        self.watching = True
        log.info("Watching %s", cs.INTAKE_DIR)
        return True

    def stop_watch(self) -> None:
        if self.observer:
            self.observer.stop()
            self.observer.join(timeout=5)
        if self.watching:
            log.info("Watcher paused - new files wait in intake")
        self.observer, self.watching = None, False

    def submit(self, path: Path) -> None:
        threading.Thread(target=self._run, args=(path,), daemon=True).start()

    def _run(self, path: Path) -> None:
        if not self.sorter:
            return
        with self._lock:
            self.busy += 1
        try:
            self.sorter.process(path)
        finally:
            with self._lock:
                self.busy -= 1

    def process_now(self) -> int:
        if not self.sorter:
            return 0
        files = [p for p in cs.INTAKE_DIR.rglob("*") if cs.is_candidate(p) and cs.client_for(p)]
        for p in files:
            self.submit(p)
        if files:
            log.info("Queued %d waiting file(s) from intake", len(files))
        return len(files)
