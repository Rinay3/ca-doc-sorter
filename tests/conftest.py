import os
import shutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture()
def firm(tmp_path, monkeypatch):
    """A fresh firm drive with the two test clients, engine pointed at it."""
    from casorter import config, engine as cs

    monkeypatch.setattr(config, "app_dir", lambda: _mk(tmp_path / "appdata"))
    root = tmp_path / "CA_Firm_Drive"
    cs.configure(root, "2026-27", 0.85, "warn")
    cs.ensure_folders()
    for c in ("CL003_ABC_Enterprises_Pvt_Ltd", "CL004_XYZ_Industrial_and_Trading_Co"):
        (cs.INTAKE_DIR / c).mkdir(parents=True, exist_ok=True)
    shutil.copy(FIXTURES / "client_master.csv", cs.CLIENT_MASTER)
    return root


@pytest.fixture(scope="session")
def ocr():
    from casorter import engine as cs

    os.environ.setdefault("CA_OCR_ENGINE", "tesseract")
    return cs.OCREngine()


def _mk(p: Path) -> Path:
    p.mkdir(parents=True, exist_ok=True)
    return p
