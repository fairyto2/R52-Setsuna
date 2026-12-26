"""Link Film after the verified V7.4.2 UI layer. Operates on memory only."""
import json
from pathlib import Path
import struct
import subprocess
import tempfile
import zlib

from elftools.elf.elffile import ELFFile
from project.release_slim.build import require, sha, where
from project.v731_fine_alo_c21.fine_link import STAMP, identity
from project.v742.link import link as link_ui
from tools.verify_v731 import verify_startup
from .presets import LOOKS

HERE = Path(__file__).resolve().parent
PHOTO = HERE.parent / "v72_dgo_rc2_15"
VERSION = "V7.5.0-film-dev"
RAM, START, SIZE = 0x39f790, 0x198000, 0x10000
TRADITIONAL = ("經典負片", "經典正片", "懷舊負片", "清新人像", "暖調人像", "電影青橙", "高反差黑白")
SOURCES = [PHOTO / (unit + ".c") for unit in ("image", "colour", "native_ui", "qmenu", "qstrip", "memory")]
SOURCES += [HERE / (unit + ".c") for unit in ("menu", "settings", "cache", "texture", "jpeg", "export")]


def compile_film(zig, shutter_menu):
    with tempfile.TemporaryDirectory() as tmp:
        def run(*args):
            subprocess.run([zig, *args], cwd=tmp, check=True)

        names = [(look.title, look.title[:4] + look.name, look.title[:4] + tc)
                 for look, tc in zip(LOOKS, TRADITIONAL, strict=True)]
        rows = ",\n".join("{" + ", ".join(json.dumps(v, ensure_ascii=False) for v in row) + "}"
                           for row in names)
        (Path(tmp)/"names.h").write_text(
            "static const char *const film_names[][3]={\n" + rows + "\n};\n", encoding="utf8")
        objs = []
        for path in SOURCES:
            obj = path.stem + ".o"
            run("cc", "-target", "aarch64-freestanding-none", "-mcpu=generic+reserve_x18",
                "-Oz", "-ffreestanding", "-fno-builtin", "-fno-pie", "-fno-stack-protector",
                "-mgeneral-regs-only", "-mno-outline-atomics", "-fno-unwind-tables",
                "-ffunction-sections", "-fdata-sections", "-Wall", "-Wextra", "-Werror",
                "-DFILM_ENABLED=1", "-Dphoto_transform=film_transform",
                "-I.", "-I"+str(HERE), "-I"+str(PHOTO), "-c", path, "-o", obj)
            objs.append(obj)
        run("ld.lld", "--no-undefined", "-T", HERE/"film.ld",
            f"--defsym=shutter_menu={shutter_menu:#x}", *objs, "-o", "film.elf")
        buf = bytearray(SIZE)
        regions = {}
        with (Path(tmp)/"film.elf").open("rb") as fh:
            elf = ELFFile(fh)
            symbols = {s.name: s["st_value"] for s in elf.get_section_by_name(".symtab").iter_symbols()
                       if s.name and s["st_info"]["bind"] == "STB_GLOBAL"}
            end = RAM
            for s in elf.iter_sections():
                if not (s["sh_flags"] & 2 and s.data_size):
                    continue
                addr = s["sh_addr"]
                require(end <= addr < addr + s.data_size <= RAM + SIZE, "Unmapped Film section")
                end = addr + s.data_size
                if s["sh_type"] != "SHT_NOBITS":
                    buf[addr-RAM:end-RAM] = s.data()
                regions[s.name] = {"address": hex(addr), "bytes": s.data_size}
        return buf, symbols, regions, end-RAM


def branch(pc, dst, call):
    delta = dst - pc
    require(delta % 4 == 0 and -(1 << 27) <= delta < (1 << 27), "Branch outside range")
    return (0x94000000 if call else 0x14000000) | ((delta // 4) & 0x3ffffff)


def extend(image, payload):
    """Keep the old bank and volume stamp at their original file positions."""
    require(len(image) == START and len(payload) == SIZE, "Film bank length")
    def edit(pos, before, after):
        require(struct.unpack_from("<I", image, pos)[0] == before, f"Unexpected input at {pos:#x}")
        struct.pack_into("<I", image, pos, after)

    # The extra code is appended in the file and precedes the photo bank in
    # RAM. Replay the existing 8-byte copy loop before its original entry.
    # The shared data cache clean spans both banks, then uses the original DSB.
    original = 0xb0000
    copier = 0xb0600
    require(not any(image[copier:copier+44]), "Early padding occupied")
    loop = list(struct.unpack_from("<9I", image, original))
    require(loop[:5] == [0xd2900008, 0xf2a12288, 0xd29ef209, 0xf2a00749, 0xd2a000aa],
            "Unknown photo copy")
    loop[1] += 5 << 5     # source 0x09148000 -> 0x09198000
    loop[3] -= 1 << 5     # destination 0x3af790 -> 0x39f790
    loop[4] -= 4 << 5     # copy 64 KiB
    struct.pack_into("<11I", image, copier, *loop, loop[0], branch(copier+40, original+4, False))
    edit(original, loop[0], branch(original, copier, False))
    edit(0xb0028, 0xf2a00748, 0xf2a00728)  # clean from 0x39f780
    edit(0x10b4, 0xf2a00720, 0xf2a00700)   # USER_MEM end = operand + 64 KiB
    # Boot decision, settings writer/late reader, volume probe, region
    # descriptor and the control record must agree on the new Main length.
    edit(0xb0398, 0x114541b1, 0x114581b1)
    edit(0x8a538, 0x7146611f, 0x7146a11f)
    edit(0xa8b70, 0x72a00322, 0x72a00342)
    edit(0x177850, 0x72a00321, 0x72a00341)
    edit(0x8caac, START, START + SIZE)
    edit(0x1fd8, START, START + SIZE)
    struct.pack_into("<I", image, 0x1fdc, zlib.crc32(image[0x1fc0:0x1fdc]))
    image.extend(payload)


def link(main, peer, zig):
    main, report = link_ui(main, peer, zig)
    image = bytearray(main)
    shutter = report["symbols"]["shutter_menu"]
    payload, symbols, areas, used = compile_film(zig, shutter)
    extend(image, payload)
    sites = [
        (0x3d1f40, 0x3fc618, "film_notify", True),
        (0x3d2934, 0x3fda20, "film_worker_prepare", True),
        (0x3d34ec, shutter, "film_menu", True),
        (0x3d3598, 0x3fdb30, "film_tick", True),
        (0x3d35f8, 0x3fc5d8, "photo_ui_native_factory", False),
        (0x3d3624, 0x3fc4a4, "photo_ui_start_native", True),
        (0x3d37a0, 0x3b8c40, "film_dispatch", False),
        (0x3d3844, 0x3d477c, "photo_qmenu", True),
        (0x3d3864, 0x3d2984, "photo_image", True),
    ]
    for pc, old, name, call in sites:
        off = where(pc)[1]
        require(struct.unpack_from("<I", image, off)[0] == branch(pc, old, call),
                f"Unexpected parent call {pc:#x}")
        require(RAM <= symbols[name] < RAM+used, f"Invalid Film entry {name}")
        struct.pack_into("<I", image, off, branch(pc, symbols[name], call))
    image[STAMP:STAMP+16] = identity(VERSION, image, peer)
    verify_startup(image, peer, VERSION)
    report["runtime"] = VERSION
    report["symbols"].update(symbols)
    report["sections"][".film"] = dict(address=hex(RAM), bytes=used, capacity=SIZE, sha256=sha(payload))
    report["film"] = dict(regions=areas, calls={hex(pc): name for pc, _, name, _ in sites})
    return bytes(image), report
