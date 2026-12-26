"""Verify both Film archives, extracted card tree and startup identities offline."""
from hashlib import sha256
import argparse
import json
from pathlib import Path
import struct
from zipfile import ZipFile
import zlib

if __package__:
    from .verify_v731 import verify_startup
else:
    from verify_v731 import verify_startup

ROOT = Path(__file__).resolve().parents[1]
VERSION = "V7.5.0-film-dev"
MAIN, PEER = "AUTOEXEC.BIN", "S1_AUTOEXEC.BIN"
FULL = "R52_V7_5_0_Film_dev_FW132.zip"
UPGRADE = "R52_V7_5_0_Film_dev_FW132_upgrade.zip"


def check(ok, subject):
    if not ok:
        raise ValueError("Film verification failed for " + subject)


def verify(out):
    check(__debug__, "run with assertions enabled")
    meta = json.loads((out/"manifest.json").read_bytes())
    layout = json.loads((out/"slim.json").read_bytes())
    parent = json.loads((ROOT/"release/V7.4.1.json").read_bytes())
    check(meta["version"] == layout["runtime"] == VERSION and meta["firmware"] == "1.3.2", "version")
    check(meta["runtime"]==VERSION and meta["release"] is False and
          meta["hardware_tested"] is False and meta["parent"]=="V7.4.1-Slim", "development status")
    check(set(meta["archives"])=={FULL, UPGRADE}, "archive list")
    expected_sums="".join(f"{meta['archives'][k]}  {k}\n" for k in (FULL, UPGRADE))
    check((out/"SHA256SUMS.txt").read_bytes()==expected_sums.encode("ascii"), "checksum list")
    files = meta["files"]
    root = out/"card-root"
    check({f.relative_to(root).as_posix() for f in root.rglob("*") if f.is_file()} == set(files),
          "unpacked card inventory")
    cubes = sorted(set(files) - set(parent["files"]))
    cubes = [k for k in cubes if k.startswith("CFG/PHOTO_LUT/Library/")]
    check(len(cubes) == 7 and all(n.startswith(f"CFG/PHOTO_LUT/Library/F{i:02d} ")
          and n.endswith(".cube") for i,n in enumerate(cubes,1)), "presets")
    bins = ["CFG/PHOTO_LUT/Cache/" + Path(k).stem + ".BIN" for k in cubes]
    check(set(files) == set(parent["files"]) | set(bins+cubes) | {"CFG/FILM/FILM.TXT"}, "file inventory")
    replaced = {MAIN, "CFG/PHOTO_LUT/PHOTO_LUT.CAT", "CFG/PHOTO_LUT/PLPF0.CFG",
                "CFG/PHOTO_LUT/PLPF1.CFG"}
    for key, pin in parent["files"].items():
        if key not in replaced:
            check(files[key] == pin, key)
    dirs = set(parent["empty_directories"])
    check(set(meta["empty_directories"]) == dirs, "directories")
    for name in (FULL, UPGRADE):
        archive = out/name
        check(sha256(archive.read_bytes()).hexdigest() == meta["archives"][name], name)
        expected = (set(files) | dirs) if name == FULL else {MAIN, PEER, "CFG/FILM/FILM.TXT", *cubes}
        with ZipFile(archive) as z:
            check(sorted(z.namelist()) == sorted(expected), name+" entries")
            for item in expected:
                path = out/"card-root"/item
                data = z.read(item)
                if item in dirs:
                    check(path.is_dir() and not data, item)
                else:
                    check(sha256(data).hexdigest() == files[item] and path.read_bytes() == data, item)
            main, peer = z.read(MAIN), z.read(PEER)
            check(len(main)==0x1a8000 and len(peer)==0xc800, "boot file size")
            check(struct.unpack_from("<II",main,0x1fd8)==(len(main),zlib.crc32(main[0x1fc0:0x1fdc])),
                  "boot control record")
            check(struct.unpack_from("<I",main,0x8caac)[0]==len(main), "settings region")
            check(sha256(main[0x198000:]).hexdigest()==layout["sections"][".film"]["sha256"],
                  "film bank")
            region=layout["sections"][".film"]
            check(int(region["address"],16)==0x39f790 and region["capacity"]==65536 and
                  0<region["bytes"]<=region["capacity"], "film bank bounds")
            check(len(layout["film"]["calls"])==9, "Film entry count")
            for site,symbol in layout["film"]["calls"].items():
                pc=int(site,16)
                insn=struct.unpack_from("<I",main,0x148000+pc-0x3af790)[0]
                delta=(insn & 0x3ffffff)
                delta-=0x4000000 if delta & 0x2000000 else 0
                target=pc+delta*4
                check(insn>>26==(5 if pc in (0x3d35f8,0x3d37a0) else 37)
                      and target==layout["symbols"][symbol] and
                      0x39f790<=target<0x39f790+region["bytes"], symbol)
            verify_startup(main,peer,VERSION)
            if name == FULL:
                for n in bins:
                    b=z.read(n)
                    check(len(b)==32+33**3*12 and struct.unpack_from("<8s6I",b)==
                          (b"PLUTC01\0",1,33,33**3*12,1,1,0),n)
                for i in range(2):
                    p=z.read(f"CFG/PHOTO_LUT/PLPF{i}.CFG")
                    check(len(p)==2516 and zlib.crc32(p[:-4])==int.from_bytes(p[-4:],"little")
                          and p[16:80]==bytes(64) and int.from_bytes(p[12:16],"little")==7, "profiles")
        print("PASS", name, len(expected), "entries")


if __name__ == "__main__":
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("out",type=Path)
    verify(cli.parse_args().out)
