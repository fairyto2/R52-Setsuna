"""Build and exercise the freestanding JPEG filter on the host and in Unicorn.

python project/film/test_texture.py [--bench]
Needs ziglang 0.13, pyelftools and unicorn. No camera or image files required.
"""
import ctypes as ct
import os
from pathlib import Path
import random
import shutil
import statistics
import struct
import subprocess
import sys
import tempfile
import time
import unittest

from elftools.elf.elffile import ELFFile
from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM, UC_HOOK_BLOCK
from unicorn.arm64_const import (UC_ARM64_REG_LR, UC_ARM64_REG_PC,
                                 UC_ARM64_REG_SP, UC_ARM64_REG_X0)

SRC = Path(__file__).resolve().with_name("texture.c")
BENCH = "--bench" in sys.argv
if BENCH:
    sys.argv.remove("--bench")
Byte = ct.c_uint8
Ptr = ct.POINTER(Byte)
RowGroup = Ptr * 5
U32 = ct.c_uint32


class Texture(ct.Structure):
    _fields_ = [(s, U32) for s in ("seed", "grain", "glow", "skin")]


def build(work):
    zig = os.environ.get("ZIG") or shutil.which("zig")
    if not zig:
        import ziglang
        zig = Path(ziglang.__file__).with_name("zig.exe" if os.name == "nt" else "zig")

    def run(*args):
        subprocess.run([zig, *args], cwd=work, check=True)

    common = ["cc", "-Oz", "-ffreestanding", "-fno-builtin", "-fno-stack-protector",
              "-Wall", "-Wextra", "-Werror", SRC]
    if os.name == "nt":
        run(*common, "-c", "-o", "texture.obj")
        run("lld-link", "/dll", "/noentry", "/export:film_texture_row",
            "/out:texture.dll", "texture.obj")
    else:
        run(*common, "-fPIC", "-shared", "-o", "texture.dll")
    run(*common, "-target", "aarch64-freestanding-none", "-mcpu=generic+reserve_x18",
        "-mgeneral-regs-only", "-mno-outline-atomics", "-fno-pie",
        "-fno-unwind-tables", "-ffunction-sections", "-fdata-sections",
        "-c", "-o", "texture.o")
    run("ld.lld", "--no-undefined", "-e", "film_texture_row", "-Ttext=0x20000",
        "texture.o", "-o", "texture.elf")
    with (work / "texture.elf").open("rb") as stream:
        elf = ELFFile(stream)
        entry = elf.header["e_entry"]
        code = elf.get_section_by_name(".text").data()
    return ct.CDLL(str(work / "texture.dll")), entry, code


def constant(w, y, u=128, v=128):
    return [[bytes([sample])*w for _ in range(5)] for sample in (y, u, v)]


def fixture(w):
    # Repeatable texture, near-clipped lights, and a region of warm chroma.
    rng = random.Random(710)
    yy = [bytes((x*13 + rng.randrange(17)) & 255 for x in range(w)) for _ in range(5)]
    uv = [[bytes(c + rng.randrange(-6, 7) if w//4 <= x < 3*w//4 else 128
                 for x in range(w)) for _ in range(5)] for c in (106, 151)]
    return [yy, *uv]


def inputs(planes):
    return [RowGroup(*[(Byte*len(row)).from_buffer_copy(row) for row in group])
            for group in planes]


class TextureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        dll, cls.entry, cls.code = build(Path(tmp.name))
        if os.name == "nt":
            import _ctypes
            cls.addClassCleanup(_ctypes.FreeLibrary, dll._handle)
        cls.filter = dll.film_texture_row
        cls.filter.restype = ct.c_int
        cls.filter.argtypes = [ct.POINTER(Texture)] + [RowGroup]*3 + [Ptr]*3 + [U32]*3

    def host(self, p, planes, x0=0, y0=0):
        w = len(planes[0][2])
        src = inputs(planes)
        dst = [(Byte*(w+2))(*([165]*(w+2))) for _ in range(3)]
        ptrs = [ct.cast(ct.byref(d, 1), Ptr) for d in dst]
        self.assertEqual(self.filter(p, *src, *ptrs, w, x0, y0), 1)
        for buf in dst:
            self.assertEqual((buf[0], buf[-1]), (165, 165))
        for group, ref in zip(src, planes):
            self.assertEqual([ct.string_at(row, w) for row in group], ref)
        return [bytes(buf)[1:-1] for buf in dst]

    def arm(self, p, planes, x0, y0):
        w = len(planes[0][2])
        self.assertLessEqual(w, 256)
        u = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
        u.mem_map(0x10000, 0x50000)
        u.mem_write(0x20000, self.code)
        u.mem_write(0x30000, bytes(p))
        groups = [0x30100 + i*64 for i in range(3)]
        outs = [0x40000 + i*256 for i in range(3)]
        for i, group in enumerate(planes):
            rows = [0x31000 + (i*5+j)*256 for j in range(5)]
            u.mem_write(groups[i], struct.pack("<5Q", *rows))
            for dest, data in zip(rows, group):
                u.mem_write(dest, data)
        for reg, val in enumerate([0x30000, *groups, *outs, w]):
            u.reg_write(UC_ARM64_REG_X0+reg, val)
        sp = 0x5f000
        u.reg_write(UC_ARM64_REG_SP, sp)
        u.reg_write(UC_ARM64_REG_LR, 0x10000)
        u.mem_write(sp, struct.pack("<QQ", x0, y0))
        insns = depth = 0

        def block(cpu, pc, size, _):
            nonlocal insns, depth
            insns += size//4
            depth = max(depth, sp-cpu.reg_read(UC_ARM64_REG_SP))

        u.hook_add(UC_HOOK_BLOCK, block)
        u.emu_start(self.entry, 0x10000, count=1000000)
        self.assertEqual(u.reg_read(UC_ARM64_REG_PC), 0x10000)
        self.assertEqual(u.reg_read(UC_ARM64_REG_SP), sp)
        self.assertEqual(u.reg_read(UC_ARM64_REG_X0), 1)
        return [bytes(u.mem_read(ptr, w)) for ptr in outs], insns, depth

    def test_off_and_edge_widths(self):
        for w in (1, 2, 3, 15, 16, 17, 8192, 65535):
            planes = fixture(w)
            self.assertEqual(self.host(Texture(), planes), [g[2] for g in planes])

    def test_reject_before_write(self):
        src = inputs(constant(8, 128))
        out = [(Byte*8)() for _ in range(3)]
        args = [Texture(1, 20, 30, 40), *src, *out, 8, 0, 0]
        for i, value in [(0, None), (0, Texture(1, 101, 0, 0)),
                         (0, Texture(1, 0, 101, 0)), (0, Texture(1, 0, 0, 101)),
                         (4, None), (4, out[2]), (6, ct.cast(ct.byref(out[0], 1), Ptr)),
                         (6, src[0][2]), (7, 0), (7, 65536), (8, 0xffffffff)]:
            bad = args.copy()
            bad[i] = value
            self.assertEqual(self.filter(*bad), 0)
        src[2][4] = Ptr()
        self.assertEqual(self.filter(*args), 0)
        self.assertEqual(list(map(bytes, out)), [bytes(8)]*3)

    def test_grain_statistics_and_coordinates(self):
        w = 8192
        p = Texture(7, 100, 0, 0)
        mid = constant(w, 128)
        yy, cb, cr = self.host(p, mid)
        self.assertEqual(cb, cr)
        self.assertEqual(cb, mid[1][2])
        self.assertAlmostEqual(statistics.mean(yy), 128, delta=0.7)
        self.assertTrue(18 < statistics.pstdev(yy) < 23)
        self.assertEqual(yy, self.host(p, mid)[0])
        self.assertNotEqual(yy, self.host(Texture(8, 100, 0, 0), mid)[0])
        self.assertNotEqual(yy, self.host(p, mid, 0, 1)[0])
        self.assertEqual(yy[205:905], self.host(p, constant(700, 128), 205)[0])
        for y in (0, 255):
            self.assertEqual(self.host(p, constant(w, y))[0], bytes([y])*w)

    def test_glow_reference_and_corners(self):
        p = Texture(0, 0, 100, 0)
        k = (1, 2, 2, 2, 1)
        for w in (1, 2, 3, 7, 27, 81):
            planes = fixture(w)
            yy = planes[0]
            result = self.host(p, planes)
            for x, lum in enumerate(yy[2]):
                area = sum(k[j]*k[i]*max(0, yy[j][min(w-1, max(0, x+i-2))]-176)
                           for i in range(5) for j in range(5))
                bloom = max(0, area - 64*max(0, lum-176))
                lift = (bloom * 100 * (255-lum) + 2**20) // 2**21
                self.assertEqual(result[0][x], min(255, lum+lift))
                self.assertEqual(result[1][x], max(0, planes[1][2][x]-(lift+4)//8))
                self.assertEqual(result[2][x], min(255, planes[2][2][x]+(lift+2)//4))
        for lum in (0, 150, 200, 255):
            planes = constant(23, lum)
            self.assertEqual(self.host(p, planes), [row[2] for row in planes])
        planes = constant(11, 0)
        planes[0][2] = bytes(5)+bytes([255])+bytes(5)
        y, _, cr = self.host(p, planes)
        self.assertEqual(y, y[::-1])
        self.assertEqual(y[5], 255)
        self.assertTrue(y[4] > y[3] > y[2] == 0 and cr[4] > 128)

    def test_skin_neighborhood_and_contours(self):
        p = Texture(123, 0, 0, 100)
        warm = constant(33, 128, 106, 151)
        warm[0][2] = bytes([128])*16 + bytes([140]) + bytes([128])*16
        self.assertTrue(128 < self.host(p, warm)[0][16] < 140)
        warm[0][2] = bytes([128])*16 + bytes([200]) + bytes([128])*16
        self.assertEqual(self.host(p, warm)[0][16], 200)
        # A single warm pixel surrounded by neutral neighbors gets no smoothing.
        lone = constant(33, 128)
        for group, sample in zip(lone, (140, 106, 151)):
            group[2] = bytes([128])*16 + bytes([sample]) + bytes([128])*16
        self.assertEqual(self.host(p, lone), [g[2] for g in lone])
        p.grain = 100
        neutral = constant(1024, 128)
        warm = constant(1024, 128, 106, 151)
        self.assertLess(statistics.pstdev(self.host(p, warm)[0]),
                        0.3 * statistics.pstdev(self.host(p, neutral)[0]))

    def test_aarch64_matches_host(self):
        for w in (1, 2, 7, 16, 233):
            for p in (Texture(), Texture(0xffffffff, 100, 100, 100), Texture(51, 45, 30, 55)):
                planes = fixture(w)
                actual, _, _ = self.arm(p, planes, 37, 813)
                self.assertEqual(actual, self.host(p, planes, 37, 813))

    @unittest.skipUnless(BENCH, "pass --bench for measurements")
    def test_benchmark(self):
        w, h = 8192, 5464
        src = inputs(fixture(w))
        dst = [(Byte*w)() for _ in range(3)]
        print(f"\nAArch64 .text = {len(self.code)} bytes")
        for p in (Texture(52, 45, 0, 0), Texture(52, 45, 30, 55)):
            _, insns, depth = self.arm(p, fixture(256), 0, 1)
            durations = []
            for _ in range(3):
                start = time.perf_counter()
                for row in range(h):
                    if self.filter(p, *src, *dst, w, 0, row) != 1:
                        self.fail("invalid row")
                durations.append(time.perf_counter()-start)
            elapsed = statistics.median(durations)
            print(f"grain/glow/skin {p.grain}/{p.glow}/{p.skin}, {w}x{h}, "
                  f"host {elapsed*1000:.1f} ms, {w*h/elapsed/1e6:.1f} MP/s, "
                  f"AArch64 sample {insns/256:.1f} insns/px, observed stack {depth} bytes")


if __name__ == "__main__":
    unittest.main()
