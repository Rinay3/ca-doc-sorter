"""Desktop entry point: tray / menu-bar icon + local dashboard + background sorter.

    CA Doc Sorter                 normal start (opens the dashboard in the browser)
    CA Doc Sorter --background    start at login without opening the browser
    CA Doc Sorter --headless      no tray icon (servers, testing)
    CA Doc Sorter --once          sort what is waiting in intake, then exit
    CA Doc Sorter --selftest      check OCR + Laya + a full sort, print a report, exit 0/1
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
import tempfile
import threading
import time
import traceback
import webbrowser
from pathlib import Path

from . import __version__, config

log = logging.getLogger("casorter")


def _url(port: int) -> str:
    return f"http://127.0.0.1:{port}"


def _serve(app, port: int):
    from werkzeug.serving import make_server

    last = None
    for p in range(port, port + 10):
        try:
            srv = make_server("127.0.0.1", p, app, threaded=True)
            threading.Thread(target=srv.serve_forever, daemon=True, name="web").start()
            return srv, p
        except OSError as exc:
            last = exc
    raise RuntimeError(f"No free port near {port}: {last}")


def _icon_image():
    from PIL import Image

    p = config.resource_path("casorter/static/icon.png")
    return Image.open(p) if p.exists() else Image.new("RGB", (64, 64), (31, 111, 92))


def _run_tray(engine, url: str, stop: threading.Event) -> bool:
    """Show the tray/menu-bar icon (blocks). Returns False if no tray is possible."""
    try:
        import pystray
    except Exception as exc:
        log.info("No tray icon available (%s); running without one", exc)
        return False
    from .runtime import reveal
    from . import engine as cs

    def toggle_watch(icon, item):
        engine.stop_watch() if engine.watching else (engine.start_watch(), engine.process_now())

    def quit_app(icon, item):
        stop.set()
        icon.stop()

    menu = pystray.Menu(
        pystray.MenuItem("Open dashboard", lambda i, it: webbrowser.open(url), default=True),
        pystray.MenuItem("Open firm folder", lambda i, it: reveal(cs.FIRM_ROOT)),
        pystray.MenuItem(lambda it: "Pause watching" if engine.watching else "Resume watching", toggle_watch,
                         enabled=lambda it: engine.state == "ready"),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem(f"CA Doc Sorter {__version__}", None, enabled=False),
        pystray.MenuItem("Quit", quit_app),
    )
    icon = pystray.Icon("CADocSorter", _icon_image(), "CA Doc Sorter", menu)
    try:
        icon.run()
        return True
    except Exception as exc:
        log.warning("Tray icon failed (%s); running without one", exc)
        return False


def run(background: bool = False, headless: bool = False) -> int:
    from .runtime import Engine, acquire_instance_lock, setup_logging
    from .server import create_app

    setup_logging()
    settings = config.load()
    port = int(settings.get("port", 8765))
    if not acquire_instance_lock():
        log.info("CA Doc Sorter is already running - opening its dashboard")
        if not background:
            webbrowser.open(_url(port))
        return 0
    log.info("CA Doc Sorter %s starting (settings: %s)", __version__, config.settings_path())
    engine = Engine()
    srv, port = _serve(create_app(engine), port)
    url = _url(port)
    log.info("Dashboard at %s (only reachable from this computer)", url)
    threading.Thread(target=engine.load, daemon=True, name="engine").start()
    if not background:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()

    stop = threading.Event()
    if headless or not _run_tray(engine, url, stop):
        try:
            while not stop.is_set():
                time.sleep(1)
        except KeyboardInterrupt:
            pass
    engine.stop_watch()
    srv.shutdown()
    return 0


def run_once() -> int:
    from . import engine as cs
    from .runtime import Engine, acquire_instance_lock, setup_logging

    setup_logging()
    if not acquire_instance_lock():
        log.error("CA Doc Sorter is already running; it sorts the intake by itself")
        return 1
    engine = Engine()
    engine.load()
    engine.stop_watch()
    if engine.state != "ready":
        return 1
    for p in sorted(cs.INTAKE_DIR.rglob("*")):
        engine.sorter.process(p)
    return 0


def selftest(require_laya: bool = False, report_path: str = "") -> int:
    """Used by CI on real Windows/Mac machines and by support: proves the bundled app works."""
    from . import engine as cs, samples
    from .laya import describe, load_backend

    from .runtime import setup_logging

    setup_logging()  # console (if any) + casorter.log in the app folder
    report = {"version": __version__, "platform": sys.platform, "frozen": bool(getattr(sys, "frozen", False))}
    ok = True
    try:
        ocr = cs.OCREngine()
        text = ocr.image_to_text(samples.text_image())
        report["ocr"] = {"engine": ocr.name, "read": text.strip()[:80], "ok": "INVOICE" in text.upper()}
        if ocr.errors:
            report["ocr"]["fallback_from"] = ocr.errors
        ok &= report["ocr"]["ok"]
    except Exception as exc:
        report["ocr"] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        ok = False
        ocr = None
    try:
        backend = load_backend(config.load().get("laya", "auto"))
        from .laya import LAST_ERRORS

        report["laya"] = {"backend": describe(backend), "ok": backend is not None}
        if LAST_ERRORS:
            report["laya"]["errors"] = dict(LAST_ERRORS)
        if backend is not None:
            ans = backend.predict("Tax invoice, GSTIN 24ABCDE1234F1Z5, grand total 1,000",
                                  {"q": {"type": "choice", "instructions": "Document type?",
                                         "criteria": ["invoice", "bank statement"]}})["answers"]["q"]
            report["laya"]["answer"] = ans.get("probabilities")
            report["laya"]["ok"] = ans.get("choice") == "invoice"
        if require_laya:
            ok &= report["laya"]["ok"]
    except Exception as exc:
        report["laya"] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        backend = None
        if require_laya:
            ok = False
    if ocr is not None:
        try:
            with tempfile.TemporaryDirectory() as tmp:
                cs.configure(Path(tmp) / "Firm", "2026-27")
                cs.ensure_folders()
                client = "CL001_Sample_Client_A"
                f = samples.sales_invoice_pdf(cs.INTAKE_DIR / client / "selftest_invoice.pdf")
                laya = cs.LayaClassifier(backend) if backend else None
                sorter = cs.Sorter(classifier=cs.HybridClassifier(laya), ocr=ocr)
                row = sorter.process(f) or {}
                report["sort"] = {k: row.get(k) for k in ("client", "category", "confidence", "total_amount", "gstins_found")}
                report["sort"]["ok"] = row.get("category") == "Sales Invoice" and row.get("total_amount") == "141750.00"
                ok &= report["sort"]["ok"]
        except Exception as exc:
            report["sort"] = {"ok": False, "error": f"{type(exc).__name__}: {exc}", "trace": traceback.format_exc()[-800:]}
            ok = False
    report["result"] = "PASS" if ok else "FAIL"
    text = json.dumps(report, indent=2, default=str)
    if report_path:  # windowed builds have no console, so CI reads this file
        Path(report_path).write_text(text, encoding="utf-8")
    if sys.stdout is not None:
        print("SELFTEST " + text)
    return 0 if ok else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="CA Doc Sorter")
    ap.add_argument("--background", action="store_true", help="don't open the browser (start at login)")
    ap.add_argument("--headless", action="store_true", help="no tray icon")
    ap.add_argument("--once", action="store_true", help="sort the waiting intake and exit")
    ap.add_argument("--selftest", action="store_true", help="check OCR, Laya and a full sort, then exit")
    ap.add_argument("--require-laya", action="store_true", help="selftest fails if no Laya runtime loads")
    ap.add_argument("--report", default="", help="selftest: also write the JSON report to this file")
    ap.add_argument("--version", action="version", version=__version__)
    # macOS passes -psn_* when launched from Finder; ignore unknown arguments
    args, _ = ap.parse_known_args(argv)
    if args.selftest:
        return selftest(args.require_laya, args.report)
    if args.once:
        return run_once()
    return run(background=args.background, headless=args.headless)


if __name__ == "__main__":
    sys.exit(main())
