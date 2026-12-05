"""Build the desktop app with PyInstaller (run on the target OS: Windows or macOS).

    python packaging/build.py            -> dist/CA Doc Sorter/ (Windows)  or  dist/CA Doc Sorter.app (macOS)

Follows PaddleOCR's documented recipe (collect paddlex data + paddle binaries + copy the
package metadata PaddleX checks at runtime) and adds Laya (MNN everywhere, MLX on Apple Silicon).
"""
from __future__ import annotations

import importlib.metadata as md
import importlib.util
import platform
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NAME = "CA Doc Sorter"
SEP = ";" if sys.platform == "win32" else ":"


def use_system_font() -> None:
    """PaddleX 3.0 downloads a preview font on import from a server that refuses (403); importing
    it here and during PyInstaller analysis must not hit the network."""
    import os

    for f in ("/System/Library/Fonts/Supplemental/Arial Unicode.ttf", "/System/Library/Fonts/Supplemental/Arial.ttf",
              os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts", "arial.ttf"),
              "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"):
        if os.path.isfile(f):
            os.environ.setdefault("PADDLE_PDX_LOCAL_FONT_FILE_PATH", f)
            return


def paddlex_metadata_deps() -> list:
    import paddlex.utils.deps as deps

    specs = getattr(deps, "BASE_DEP_SPECS", None) or getattr(deps, "DEP_SPECS", {})
    have = {d.metadata["Name"] for d in md.distributions()}
    return sorted(d for d in have if d in specs)


def main() -> int:
    use_system_font()  # environment is inherited by the PyInstaller subprocess
    icon = ROOT / "casorter" / "static" / ("icon.ico" if sys.platform == "win32" else "icon_1024.png")
    cmd = [
        sys.executable, "-m", "PyInstaller", str(ROOT / "casorter" / "__main__.py"),
        "--name", NAME, "--noconfirm", "--clean",
        # Windows: console app that hides its own window at launch. Staff see no console, but errors
        # are printed instead of becoming an invisible "Unhandled exception" dialog that hangs.
        *(["--console", "--hide-console", "hide-early"] if sys.platform == "win32" else ["--windowed"]),
        "--icon", str(icon),
        "--add-data", f"{ROOT / 'casorter' / 'static'}{SEP}casorter/static",
        # PaddleOCR / PaddleX (official recipe)
        "--collect-data", "paddlex", "--collect-binaries", "paddle",
        "--collect-submodules", "paddleocr", "--collect-data", "paddleocr",
        "--collect-binaries", "tokenizers",
        # PDF / images / tray
        "--collect-all", "pymupdf", "--hidden-import", "pystray._win32" if sys.platform == "win32" else "pystray._darwin",
        "--copy-metadata", "paddleocr", "--copy-metadata", "paddlex",
    ]
    intel_mac = sys.platform == "darwin" and platform.machine() == "x86_64"
    if not intel_mac:
        # Laya-MNN (Windows + Apple Silicon fallback). Its Intel-Mac wheel ships an arm64 library,
        # so Intel Macs run rules + checks only and MNN is left out of that bundle.
        cmd += ["--collect-all", "laya_mnn", "--collect-all", "MNN", "--copy-metadata", "laya-mnn"]
    else:
        cmd += ["--exclude-module", "MNN", "--exclude-module", "laya_mnn", "--exclude-module", "_mnncengine"]
    if sys.platform == "darwin":
        cmd += ["--osx-bundle-identifier", "in.cadocsorter.app"]
        # MNN's mac wheels put libMNN*.dylib in <python>/lib (outside site-packages): bundle them
        if not intel_mac:
            for base in {Path(sys.prefix) / "lib", Path(sys.base_prefix) / "lib"}:
                for lib in sorted(base.glob("libMNN*.dylib")):
                    cmd += ["--add-binary", f"{lib}{SEP}."]
        if platform.machine() == "arm64" and importlib.util.find_spec("laya_mlx"):
            cmd += ["--collect-all", "laya_mlx", "--collect-all", "mlx", "--copy-metadata", "laya-mlx",
                    "--copy-metadata", "mlx"]
    for dep in paddlex_metadata_deps():
        cmd += ["--copy-metadata", dep]
    print("PyInstaller:", " ".join(f'"{c}"' if " " in c else c for c in cmd), flush=True)
    return subprocess.call(cmd, cwd=ROOT)


if __name__ == "__main__":
    sys.exit(main())
