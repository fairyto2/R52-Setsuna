"""Run the linked early copy, policy decoder and paired-card paths in Unicorn.

Run python -B project/film/test_boot.py [dist/film]. Card writes affect only
the simulator's byte strings. No device access or ROM image is required.
"""
from hashlib import sha256
import json
from pathlib import Path
from struct import pack, unpack, unpack_from
import sys
import unittest
from zlib import crc32

from unicorn import UC_HOOK_CODE
from unicorn.arm64_const import UC_ARM64_REG_PC, UC_ARM64_REG_SP, UC_ARM64_REG_X0, UC_ARM64_REG_X8

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from project.v742.test_sound import Camera
from tools.verify_v731 import verify_startup

OUT = ROOT / "dist/film"
BASE, OLD, NEW = 0x09000000, 0x198000, 0x1A8000
FILM, PHOTO, END = 0x39F790, 0x3AF790, 0x3FF790
CONTROL, SERVICE, VOLUME, STAMP = 0x793100, 0x580000, 0x3DF7E0, 0x178030


def policy(size, value=5, generation=13):
    prefix = pack("<7I", 0x42434752, 0x200001, value, value ^ 0xFFFFFFFF,
                  generation, 0x52474801, size)
    return prefix + pack("<I", crc32(prefix))


class Boot(Camera):
    def __init__(self, main, files=None):
        super().__init__(OUT, files)
        # Allow Camera.cstring to inspect short strings at the top of the stack.
        self.u.mem_map(0xB00000, 0x1000)
        self.write(0x426000, main[0x11000:0x21000])
        self.write(CONTROL, main[0x1FC0:0x1FE0])
        self.write(VOLUME, bytes(32))
        self.write(0x784B90, pack("<I", 1))
        self.write(SERVICE + 0x68, pack("<I", 1))
        self.stub(0x3DFA00, self.accept_service)
        self.stub(0xE115E4B0, self.write_policy)

    def accept_service(self, service, *_):
        # The simulated original service accepts the selected volume.
        self.write(service + 0x134, pack("<I", 1))
        return 88

    def write_policy(self, fd, src, count, *_):
        name, pos = self.fd[fd]
        old = self.files[name]
        assert pos + count <= len(old)
        self.files[name] = old[:pos] + self.read(src, count) + old[pos + count:]
        self.fd[fd][1] += count
        return count

    def probe(self):
        self.call(0x3D3580, SERVICE, 100)
        magic, state, _, a, b, drive, _, _ = unpack("<8I", self.read(VOLUME, 32))
        assert magic == 0x36315652 and not self.fd
        return state, a, b, drive

    def early(self, main, record):
        self.u.mem_map(BASE, NEW)
        self.write(BASE, main)
        self.write(BASE + 0x1FC0, record)
        # Remove the test double's pre-loaded photo bank and guard both ends.
        self.write(FILM - 64, b"\x55" * (END - FILM + 128))
        self.call(BASE + 0xB0000)
        return unpack("<8I", self.read(BASE + 0x1FE0, 32))

    def late(self):
        # Stop after ogboot_image_boot_value, before the real CPU checks.
        self.u.reg_write(UC_ARM64_REG_SP, 0xB00000)
        self.u.emu_start(0x770AFC, 0x770B84, count=100000)
        assert self.u.reg_read(UC_ARM64_REG_PC) == 0x770B84
        generation, = unpack("<I", self.read(self.u.reg_read(UC_ARM64_REG_SP) + 0x2C, 4))
        return self.u.reg_read(UC_ARM64_REG_X0), generation


class BootTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.main = (OUT / "card-root/AUTOEXEC.BIN").read_bytes()
        cls.peer = (OUT / "card-root/S1_AUTOEXEC.BIN").read_bytes()

    def pair(self, drive):
        return {drive + ":/AUTOEXEC.BIN": self.main, drive + ":/S1_AUTOEXEC.BIN": self.peer}

    def test_layout_and_stamp(self):
        meta = json.loads((OUT / "slim.json").read_bytes())
        self.assertEqual((len(self.main), len(self.peer)), (NEW, 0xC800))
        self.assertEqual(self.main[0x1FC0:0x1FE0], policy(NEW, 0, 0))
        self.assertEqual(self.peer[0xFE0:0x1000], policy(0xC800, 0, 0))
        self.assertEqual(unpack_from("<I", self.main, 0x8CAAC)[0], NEW)
        self.assertEqual(meta["sections"][".film"]["sha256"], sha256(self.main[OLD:]).hexdigest())
        verify_startup(self.main, self.peer, meta["runtime"])
        # Reconstruct the USER_MEM operand using its actual instruction pair.
        lo, hi = unpack_from("<II", self.main, 0x10B0)
        self.assertEqual((lo & 0xFFE0001F, hi & 0xFFE0001F), (0xD2800000, 0xF2A00000))
        end = ((lo >> 5) & 65535) | (((hi >> 5) & 65535) << 16)
        self.assertEqual(end + 65536, FILM)

    def test_early_copy_and_cache_clean(self):
        c = Boot(self.main)
        lines = []
        at = BASE + 0xB0034
        c.u.hook_add(UC_HOOK_CODE, lambda u, *_: lines.append(u.reg_read(UC_ARM64_REG_X8)),
                     begin=at, end=at)
        c.early(self.main, self.main[0x1FC0:0x1FE0])
        self.assertTrue(c.read(FILM, PHOTO - FILM) == self.main[OLD:])
        self.assertTrue(c.read(PHOTO, END - PHOTO) == self.main[0x148000:OLD])
        self.assertEqual(c.read(FILM - 64, 64), b"\x55" * 64)
        self.assertEqual(c.read(END, 64), b"\x55" * 64)
        self.assertEqual(lines, list(range(FILM & ~63, END, 64)))

    def test_early_and_late_policy(self):
        bad_crc = policy(NEW)[:-1] + bytes([policy(NEW)[-1] ^ 1])
        for record, hq, generation, bank in [
            (policy(NEW), 1, 13, 0x100000),
            (policy(OLD), 0, 0, 0x48000),
            (bad_crc, 0, 0, 0x48000),
        ]:
            with self.subTest(record=record.hex()):
                c = Boot(self.main)
                derived = c.early(self.main, record)
                self.assertEqual(c.read(CONTROL, 32), record)
                self.assertEqual((derived[2], derived[4]), (hq, generation))
                self.assertEqual(derived[7], crc32(pack("<7I", *derived[:7])))
                self.assertTrue(c.read(0x7C0000, 0x40000) == self.main[bank:bank + 0x40000])
                self.assertEqual(c.late(), (5 if hq else 0, generation))

    def test_bind_and_save_pair(self):
        for drive in "AB":
            with self.subTest(drive=drive):
                c = Boot(self.main, self.pair(drive))
                self.assertEqual(c.probe(), (1, int(drive == "A"), int(drive == "B"), ord(drive)))
                for address in unpack("<20I", c.read(0x3DF2A8, 80)):
                    self.assertTrue(c.cstring(address).startswith(drive.encode() + b":/"))
                # Exercise the paired writer at its real entry with in-memory I/O.
                self.assertEqual(c.call(0x7824F0, 0x784A68, 0x784AA0, 5, 41, 0x590000), 0)
                self.assertEqual(unpack("<7I", c.read(0x590000, 28)), (1, 5, 41, 1, 0, 1, 1))
                for name, old in self.pair(drive).items():
                    pos = 0xFE0 if "S1_" in name else 0x1FC0
                    expected = old[:pos] + policy(len(old), 5, 1) + old[pos + 32:]
                    self.assertTrue(c.files[name] == expected)
                saved = c.files[drive + ":/AUTOEXEC.BIN"]
                self.assertEqual(Boot(saved, c.files).probe()[-1], ord(drive))

    def test_reject_ambiguous_or_mismatched_cards(self):
        a, b = self.pair("A"), self.pair("B")
        self.assertEqual(Boot(self.main, a | b).probe(), (2, 1, 1, 0))
        stale = bytearray(self.main)
        stale[STAMP] ^= 1
        for files, reason in [
            ({"A:/AUTOEXEC.BIN": self.main[:OLD]}, 2),
            ({"A:/AUTOEXEC.BIN": bytes(stale)}, 3),
            ({"A:/AUTOEXEC.BIN": self.main}, 4),
            (a | {"A:/S1_AUTOEXEC.BIN": self.peer[:-1]}, 5),
        ]:
            with self.subTest(reason=reason):
                self.assertEqual(Boot(self.main, files).probe(), (0, reason, 0, 0))
                self.assertEqual(Boot(self.main, files | b).probe(), (1, reason, 1, ord("B")))


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Run without -O to enable simulator assertions.")
    if len(sys.argv) > 1 and not sys.argv[1].startswith("-"):
        OUT = Path(sys.argv.pop(1))
    unittest.main()
