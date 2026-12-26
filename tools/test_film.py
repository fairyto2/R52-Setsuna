"""Verify a Film build and run all host and Unicorn regressions offline.

    python -B tools/test_film.py dist/film [--zig PATH]
"""
import argparse
from importlib import import_module
import os
from pathlib import Path
import shutil
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools.verify_film import verify

GROUPS = {
    "film": ("presets", "texture", "jpeg", "card", "cache", "boot", "menu", "export", "colour"),
    "v742": ("menu", "sound", "battery"),
}


def preflight(cli, zig):
    for package, module in (("Pillow", "PIL.JpegImagePlugin"), ("unicorn", "unicorn.arm64_const"),
                            ("pyelftools", "elftools.elf.elffile")):
        try:
            import_module(module)
        except (ImportError, OSError) as exc:
            cli.error(f"Cannot load {package} in {sys.executable}: {exc}")
    path = zig or os.environ.get("ZIG") or shutil.which("zig")
    if not path:
        try:
            import ziglang
        except ImportError:
            cli.error("Pass --zig PATH or install ziglang in the test environment")
        path = Path(ziglang.__file__).with_name("zig.exe" if os.name == "nt" else "zig")
    path = Path(path).expanduser().resolve()
    if not path.is_file() or not os.access(path, os.X_OK):
        cli.error(f"Zig executable unavailable at {path}")
    return path


def suite_for(out):
    tests = unittest.TestSuite()
    for group, names in GROUPS.items():
        for name in names:
            # test_texture chooses its benchmark decorator at import time.
            flags = ["--bench"] if name == "texture" else []
            with patch.object(sys, "argv", [sys.argv[0], *flags]):
                module = import_module(f"project.{group}.test_{name}")
            # Film menu and colour use the same test_card module as the loader.
            if hasattr(module, "OUT"):
                module.OUT = out
            suite = unittest.defaultTestLoader.loadTestsFromModule(module)
            if not suite.countTestCases():
                raise RuntimeError(f"No tests found in {module.__name__}")
            tests.addTest(suite)
    return tests


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("out", type=Path, help="Film output directory with both ZIPs and card-root")
    cli.add_argument("--zig", type=Path, help="Zig executable for the native and AArch64 tests")
    args = cli.parse_args()
    if not __debug__:
        cli.error("Run without -O or PYTHONOPTIMIZE to keep assertions enabled")
    out = args.out.expanduser().resolve()
    if not out.is_dir():
        cli.error(f"Build directory unavailable at {out}")
    zig = preflight(cli, args.zig)
    print(f"Film build {out}\nZig {zig}", flush=True)
    verify(out)
    with patch.dict(os.environ, ZIG=str(zig)):
        suite = suite_for(out)
        expected = suite.countTestCases()
        result = unittest.TextTestRunner(stream=sys.stdout, verbosity=2).run(suite)
    if not result.wasSuccessful() or result.skipped or result.testsRun != expected:
        raise SystemExit(f"FAILED Film regression, ran {result.testsRun}/{expected} tests, "
                         f"{len(result.skipped)} skipped")
    print(f"PASS Film archives and {result.testsRun} tests, 0 skipped")


if __name__ == "__main__":
    main()
