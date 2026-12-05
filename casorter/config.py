"""Settings and per-OS locations.

Settings live where each OS expects application data:
  Windows : %APPDATA%\\CADocSorter\\settings.json
  macOS   : ~/Library/Application Support/CADocSorter/settings.json
  Linux   : ~/.config/cadocsorter/settings.json
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any, Dict

APP_NAME = "CA Doc Sorter"
APP_ID = "CADocSorter"

DEFAULTS: Dict[str, Any] = {
    "firm_root": str(Path.home() / "CA_Firm_Drive"),
    "financial_year": "2026-27",
    "confidence_threshold": 0.85,
    "gstin_check": "warn",   # "warn" while testing with made-up GSTINs, "strict" for real clients
    "laya": "auto",          # "auto" (MLX on Apple Silicon, MNN elsewhere) | "mlx" | "mnn" | "off"
    "port": 8765,
    "setup_done": False,
}


def app_dir() -> Path:
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
        d = base / APP_ID
    elif sys.platform == "darwin":
        d = Path.home() / "Library" / "Application Support" / APP_ID
    else:
        d = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / APP_ID.lower()
    d.mkdir(parents=True, exist_ok=True)
    return d


def settings_path() -> Path:
    return app_dir() / "settings.json"


def load() -> Dict[str, Any]:
    data = dict(DEFAULTS)
    try:
        data.update(json.loads(settings_path().read_text(encoding="utf-8")))
    except FileNotFoundError:
        pass
    except Exception:
        # A damaged settings file must not stop the app; keep a copy for diagnosis.
        p = settings_path()
        p.replace(p.with_suffix(".broken.json"))
    for key in ("CA_FIRM_ROOT", "CA_GSTIN_CHECK", "CA_LAYA"):  # environment overrides (tests / CI)
        if os.environ.get(key):
            data[{"CA_FIRM_ROOT": "firm_root", "CA_GSTIN_CHECK": "gstin_check", "CA_LAYA": "laya"}[key]] = os.environ[key]
    return data


def save(data: Dict[str, Any]) -> None:
    p = settings_path()
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps({k: data[k] for k in DEFAULTS if k in data}, indent=2), encoding="utf-8")
    os.replace(tmp, p)


def resource_path(rel: str) -> Path:
    """Files shipped with the app (works from source and from a PyInstaller bundle)."""
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
    return base / rel
