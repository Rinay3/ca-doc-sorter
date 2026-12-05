"""Laya typed-decision model, picked per machine.

  * Apple Silicon Mac  -> laya-mlx (Metal GPU)
  * Windows / Intel Mac -> laya-mnn (Alibaba MNN runtime, CPU)
  * neither available  -> None: the rules + checks engine works on its own

Both runtimes return the same answer format ({"answers": {...: {"probabilities": ...}}}).
Model weights download once on first use, then everything runs offline.
"""
from __future__ import annotations

import logging
import os
import platform
import sys
import time
from typing import Optional

log = logging.getLogger("casorter")

MLX_MODEL = "aac6fef/laya-mlx"
LAST_ERRORS: dict = {}  # backend name -> why it could not load (shown in the self-test report)


class _MLX:
    name = "Laya-MLX (Apple GPU)"

    def __init__(self) -> None:
        import laya_mlx

        self.agent = laya_mlx.load(MLX_MODEL)

    def predict(self, state, questions):
        return self.agent.predict(state, questions)


def _preload_mnn_library() -> None:
    """macOS wheels install libMNN.dylib into <python>/lib, outside the package, and the extension
    resolves MNN symbols from already-loaded libraries. Load it globally first (from the app bundle
    or the Python prefix)."""
    if sys.platform != "darwin":
        return
    import ctypes

    for base in (getattr(sys, "_MEIPASS", None), os.path.join(sys.prefix, "lib"), os.path.join(sys.base_prefix, "lib")):
        if not base:
            continue
        lib = os.path.join(base, "libMNN.dylib")
        if os.path.exists(lib):
            ctypes.CDLL(lib, mode=ctypes.RTLD_GLOBAL)
            return


class _MNN:
    name = "Laya-MNN (CPU)"

    def __init__(self) -> None:
        _preload_mnn_library()
        from laya_mnn import LayaMNN, ensure_model

        self.agent = LayaMNN(ensure_model("fp16", quiet=True))

    def predict(self, state, questions):
        return self.agent.system_one(state, questions)


def is_apple_silicon() -> bool:
    return sys.platform == "darwin" and platform.machine() == "arm64"


def is_intel_mac() -> bool:
    return sys.platform == "darwin" and platform.machine() == "x86_64"


# MNN 3.6.2's Intel-Mac wheel ships the arm64 libMNN.dylib ("incompatible architecture"), so Laya
# cannot run on Intel Macs until MNN publishes a fixed package. Intel Macs use rules + checks only.
INTEL_MAC_NOTE = "not available on Intel Macs (MNN's Intel package is broken upstream) - rules + checks only"


def load_backend(mode: str = "auto"):
    """Return a backend object with .name and .predict(), or None for rules-only."""
    mode = (mode or "auto").lower()
    if mode == "off":
        log.info("Laya disabled in settings - using rules + checks only")
        return None
    if is_intel_mac():
        LAST_ERRORS["Laya"] = INTEL_MAC_NOTE
        log.info("Laya %s", INTEL_MAC_NOTE)
        return None
    order = {"mlx": [_MLX], "mnn": [_MNN]}.get(mode)
    if order is None:
        order = [_MLX, _MNN] if is_apple_silicon() else [_MNN]
    for cls in order:
        t0 = time.time()
        try:
            backend = cls()
            log.info("%s loaded in %.1fs", backend.name, time.time() - t0)
            return backend
        except Exception as exc:
            LAST_ERRORS[cls.name] = f"{type(exc).__name__}: {exc}"[:600]
            log.warning("%s unavailable (%s: %s)", cls.name, type(exc).__name__, exc)
    log.warning("No Laya runtime available - using rules + checks only (accuracy is unaffected for invoices)")
    return None


def describe(backend: Optional[object]) -> str:
    if backend is None and is_intel_mac():
        return "off on Intel Macs (rules + checks only)"
    return getattr(backend, "name", "off (rules + checks only)")
