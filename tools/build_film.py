"""Build the experimental FW132 Film kit, preserving the verified V7.4.1 input."""
import argparse
import hashlib
import json
from pathlib import Path
import struct
import sys
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from project.film import link, presets
from project.v71_photo_lut.assets import cfg
from tools.verify_film import verify, FULL, UPGRADE, MAIN, PEER, VERSION
from tools.verify_v741 import verify as verify_parent


def sha(data):
    return hashlib.sha256(data).hexdigest()


def preload(cubes):
    """Produce the same Q20 values as cube.c reads from 8-decimal text."""
    result = {}
    catalog = []
    names = []
    for name, data in sorted(cubes.items()):
        stem = Path(name).stem + ".BIN"
        rows = data.splitlines()[4:]
        if len(rows) != 33**3:
            raise ValueError("Expected a 33-point Film table")
        raw = bytearray()
        for row in rows:
            rgb = [(int(token.replace(b".", b"")) * (1<<20) // 100_000_000) / (1<<20)
                   for token in row.split()]
            raw += struct.pack("<3f", *rgb)
        blob = struct.pack("<8s6I", b"PLUTC01", 1, 33, len(raw), 1, 1, 0) + raw
        result["CFG/PHOTO_LUT/Cache/" + stem] = blob
        catalog.append(struct.pack("<64s4I", stem.encode(), 33, len(raw), len(blob), 0))
        names.append(stem)
    count = len(names)
    result["CFG/PHOTO_LUT/PHOTO_LUT.CAT"] = (
        struct.pack("<8s6I", b"PLUTCAT2", 2, count, 80, count*80, 0, 0) + b"".join(catalog))
    for i in range(2):
        result[f"CFG/PHOTO_LUT/PLPF{i}.CFG"] = cfg(names, i)
    return result


def write_archive(path, payload):
    with ZipFile(path, "x") as kit:
        for name, data in sorted(payload.items()):
            info = ZipInfo(name, (2026, 1, 1, 0, 0, 0))
            info.external_attr = (0o40755 << 16 | 0x10) if name.endswith("/") else (0o100644 << 16)
            kit.writestr(info, data, compress_type=ZIP_DEFLATED, compresslevel=9)
    return sha(path.read_bytes())


def build(base, out, zig):
    if not __debug__ or out.exists():
        raise ValueError("Use a new output directory and enable assertions")
    if link.VERSION != VERSION:
        raise ValueError("Build and verification versions disagree")
    verify_parent(base, contents_only=True)
    with ZipFile(base) as kit:
        payload = {name: kit.read(name) for name in kit.namelist()}
    payload[MAIN], report = link.link(payload[MAIN], payload[PEER], zig)
    cubes = presets.files()
    update = {MAIN: payload[MAIN], PEER: payload[PEER], **cubes,
              "CFG/FILM/FILM.TXT": b"R52 Film JPEG copies. Originals stay in DCIM.\r\n"}
    payload.update(update)
    payload.update(preload(cubes))
    out.mkdir(parents=True)
    for name, data in payload.items():
        target = out / "card-root" / name
        if name.endswith("/"):
            target.mkdir(parents=True, exist_ok=True)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
    sums = {name: write_archive(out / name, pack) for name, pack in ((FULL,payload),(UPGRADE,update))}
    meta = dict(version=VERSION, runtime=VERSION, firmware="1.3.2", parent="V7.4.1-Slim",
                hardware_tested=False, release=False, archives=sums,
                files={k:sha(v) for k,v in payload.items() if not k.endswith("/")},
                empty_directories=sorted(k for k in payload if k.endswith("/")))
    for name, doc in (("manifest.json",meta), ("slim.json",report)):
        (out/name).write_text(json.dumps(doc, indent=2)+"\n", encoding="utf8", newline="\n")
    (out/"SHA256SUMS.txt").write_text("".join(f"{v}  {k}\n" for k,v in sums.items()),
                                     encoding="ascii", newline="\n")
    verify(out)
    print("Film bytes", report["sections"][".film"]["bytes"], "/", link.SIZE)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--base", required=True, type=Path)
    cli.add_argument("--out", required=True, type=Path)
    cli.add_argument("--zig", required=True, type=Path)
    args = cli.parse_args()
    build(args.base, args.out, args.zig.resolve(strict=True))
