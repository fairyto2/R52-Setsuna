"""Exercise the linked Film photo17 paths with synthetic grids in Unicorn.

Run python -B project/film/test_cache.py [dist/film] from the repository root.
No device or card is needed. The input tables are simulated Picture Styles.
"""
from functools import lru_cache
from pathlib import Path
from struct import pack, unpack
import sys
import unittest

from unicorn import UC_HOOK_CODE, UC_HOOK_MEM_READ
from unicorn.arm64_const import UC_ARM64_REG_LR, UC_ARM64_REG_PC, UC_ARM64_REG_SP, UC_ARM64_REG_X0

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from project.v742.test_sound import Camera

OUT = ROOT / "dist/film"
PHOTO, TABLES, BANKS, REQUESTED = 0x3D6560, 0x3D7CA0, 0x3FEE10, 0x3FEE20
PREPARE, TOKEN, READER_BANK = 0x3D2910, 0x3FDA50, 0x3FEE38
FRAME, ENTRY, CTX, PACKET, DESC = 0x520000, 0x520800, 0x530000, 0x532000, 0x540000
BASE, GUI, SECOND, SHADOW, IO, ASSET = 0x550000, 0x560000, 0x570000, 0x580000, 0x600000, 0x610000
ROUTES = [(0xE0621660, 1408), (0xE06223B0, 1976), (0xE06259D0, 3792), (0xE0628060, 5480)]
N = 17**3


def grid(shift):
    words = []
    for i in range(N):
        y = 90 + i % 17 * 48 + shift
        cb = (i // 17 % 17 - 8) * 10
        cr = (i // 289 - 8) * 10 + shift // 4
        words.append((y << 20) | ((cb & 1023) << 10) | (cr & 1023))
    return pack(f"<{N}I", *words)


@lru_cache(None)
def cube(size, warm):
    values = [i / (size - 1) for i in range(size)]
    data = bytearray()
    for b in values:
        for g in values:
            for r in values:
                rgb = (min(1, r * 1.12), min(1, g * 1.02), b * .78) if warm else (r, g, b)
                data.extend(pack("<3I", *(round(x * (1 << 20)) for x in rgb)))
    return data


class Probe(Camera):
    def __init__(self, size=17, warm=True, prepare=True):
        super().__init__(OUT)
        self.stub(0x7801B4, lambda *_: 1)
        self.stub(0xE14871A4, lambda dest, src, *_: self.write(dest, pack("<Q", src)))
        self.refreshes = []
        self.stub(0xE1237C60, lambda arg, *_: self.refreshes.append(arg))
        self.write(0x232EC0, pack("<Q", GUI))
        self.write(GUI + 0x960, pack("<I", 1))
        self.write(PHOTO, pack("<II", 1, 1))
        baseline_ptr = PHOTO + 32 + 32 * 144 + 33 * 24 + 32 * 4 + 8
        self.write(baseline_ptr, pack("<Q", BASE))
        self.write(FRAME + 21 * 8, pack("<Q", PACKET))
        self.write(FRAME + 24 * 8, pack("<Q", CTX))
        self.write(PACKET + 136, pack("<Q", DESC))
        self.write(PHOTO + 32, pack("<IIQ", size, size**3 * 12, ASSET))
        self.write(ASSET, cube(size, warm))
        self.write(FRAME, pack("<Q", IO))
        self.revision = 0
        if prepare:
            assert self.call(PREPARE) == 1
            assert self.pointer(BANKS) and self.pointer(TABLES)

    def pointer(self, address):
        return unpack("<Q", self.read(address, 8))[0]

    def hook(self, site, phase=0):
        return self.call("photo_image", site, phase, FRAME, ENTRY)

    def produce(self, data=None, secondary=False):
        desc = SECOND if secondary else DESC
        if data is not None:
            self.write(desc, pack("<III", 1, N, 17))
            self.write(desc + 140, data)
        if secondary:
            self.write(FRAME, pack("<Q", 20))
            self.write(FRAME + 3 * 8, pack("<Q", 0xE12CEB80))
            self.write(FRAME + 25 * 8, pack("<Q", SECOND - 22004))
        self.hook(0xE12CEE78 if secondary else 0xE12A1348)
        self.write(FRAME, pack("<Q", IO))
        return self.read(desc + 140, N * 4)

    def request(self, slot):
        self.revision += 1
        packed = slot + (9 << 6) + (4 << 11) + (4 << 15)
        self.write(PHOTO + 8, pack("<II", packed, self.revision))
        self.write(REQUESTED, pack("<Q", (self.revision << 32) | packed | (1 << 20)))

    def publish(self, slot=None):
        if slot is not None:
            self.request(slot)
        self.call("film_cache_tick", self.revision * 1000)
        return self.call(TOKEN)

    def consume(self):
        buffers = []
        for site, offset in ROUTES:
            self.hook(site)
            ptr = self.pointer(IO + offset)
            buffers.append(self.read(ptr, N * 4) if ptr else None)
            self.hook(site, 2)
            assert self.read(IO, 5500) == bytes(5500), "Descriptor not restored"
        assert len(set(buffers)) == 1, "The four consumer routes differ"
        return buffers[0]

    def interrupt(self, function, args, event, address, callback):
        """Suspend the actual ARM code and run the producer on a separate stack."""
        u = self.u
        stopped = []

        def pause(*_):
            stopped.append(True)
            u.emu_stop()

        trap = u.hook_add(event, pause, begin=address, end=address)
        for i, arg in enumerate(args):
            u.reg_write(UC_ARM64_REG_X0 + i, arg)
        u.reg_write(UC_ARM64_REG_SP, 0xA80000)
        u.reg_write(UC_ARM64_REG_LR, 0x10000)
        u.emu_start(self.symbols[function], 0x10000, count=10000000)
        u.hook_del(trap)
        assert stopped
        saved = u.context_save()
        callback()
        u.context_restore(saved)
        u.emu_start(u.reg_read(UC_ARM64_REG_PC), 0x10000, count=10000000)
        assert u.reg_read(UC_ARM64_REG_PC) == 0x10000


class CacheTest(unittest.TestCase):
    a, b = grid(0), grid(70)

    def test_hot_switch(self):
        for size in (17, 33):
            for warm in (False, True):
                with self.subTest(size=size, warm=warm):
                    p = Probe(size, warm)
                    p.publish(0)
                    self.assertTrue(p.produce(self.a) == self.a)
                    first = p.publish(1)
                    original = p.consume()
                    self.assertTrue(original == p.produce(self.a))
                    p.hook(0xE1239990)
                    self.assertEqual(p.publish(), first)
                    current = p.produce(self.b)
                    self.assertTrue(p.read(BASE, N * 4) == self.b)
                    self.assertIsNone(p.consume())
                    changed = p.publish()
                    self.assertNotEqual(first, changed)
                    self.assertTrue(p.consume() == current != original)
                    if not warm:
                        self.assertTrue(original == self.a and current == self.b)
                    p.hook(0xE1239990)
                    self.assertEqual(len(p.refreshes), 1)
                    self.assertTrue(p.produce() == current)
                    self.assertEqual(p.publish(), changed)
                    p.publish(0)
                    self.assertTrue(p.produce() == self.b)
                    self.assertIsNone(p.consume())
                    p.publish(1)
                    self.assertTrue(p.consume() == current)
                    p.publish(0)
                    self.assertTrue(p.produce(self.a) == self.a)
                    p.publish(1)
                    self.assertTrue(p.consume() == original)

    def test_shadow_and_secondary_reentry(self):
        p = Probe()
        p.publish(0)
        p.produce(self.a)
        p.publish(1)
        p.write(PACKET + 80, pack("<Q", SHADOW))
        p.write(PACKET + 152, pack("<Q", SHADOW - 66576))
        p.write(SHADOW, self.b)
        primary = p.produce(self.a)
        second = p.produce(self.b, True)
        self.assertTrue(p.read(SHADOW, N * 4) == second != self.b)
        self.assertTrue(p.produce() == primary)
        self.assertTrue(p.read(SHADOW, N * 4) == p.produce(None, True) == second)
        self.assertTrue(p.consume() == primary)
        p.publish(0)
        self.assertTrue(p.produce() == self.a)
        self.assertTrue(p.read(SHADOW, N * 4) == p.produce(None, True) == self.b)

    def test_header_and_last_word_change(self):
        p = Probe(warm=False)
        p.produce(self.a)
        before = p.publish(1)
        p.write(DESC + 56, pack("<I", 37))
        p.produce(self.a)
        self.assertNotEqual(p.publish(), before)
        p.consume()
        for i in range(4):
            self.assertEqual(p.read(p.pointer(TABLES + i * 40) + 56, 4), pack("<I", 37))
        tail = self.a[:-4] + self.b[-4:]
        p.produce(tail)
        p.publish()
        self.assertTrue(p.consume() == tail)

    def test_worker_interrupted_by_style_change(self):
        p = Probe()
        p.produce(self.a)
        p.request(1)
        p.interrupt("film_cache_tick", [1000], UC_HOOK_MEM_READ, BASE + 2048,
                    lambda: p.produce(self.b))
        self.assertEqual(p.call(TOKEN), 0)
        self.assertIsNone(p.consume())
        p.publish()
        self.assertTrue(p.consume() == p.produce(self.b))

    def test_same_route_reentered_during_recovery(self):
        p = Probe()
        p.produce(self.a)
        p.publish(1)
        p.produce(self.a)
        p.hook(0xE1239990)
        p.refreshes.clear()

        def reenter():
            # A second native callback arrives before the old one has
            # finished comparing the descriptor to its previous output.
            p.write(SECOND, pack("<III", 1, N, 17))
            p.write(SECOND + 140, self.b)
            p.write(PACKET + 136, pack("<Q", SECOND))
            p.hook(0xE12A1348)
            p.write(PACKET + 136, pack("<Q", DESC))
            self.assertTrue(p.read(SECOND + 140, N * 4) == self.b)

        p.interrupt("photo_image", [0xE12A1348, 0, FRAME, ENTRY], UC_HOOK_MEM_READ,
                    DESC + 140, reenter)
        self.assertIsNone(p.consume())
        p.hook(0xE1239990)
        p.hook(0xE1239990)
        self.assertEqual(len(p.refreshes), 1)
        fresh = p.produce(self.b)
        p.publish()
        self.assertTrue(p.consume() == fresh)

    def test_selection_changed_during_transform(self):
        p = Probe()
        p.produce(self.a)
        p.request(1)
        p.interrupt("film_cache_tick", [1000], UC_HOOK_CODE, p.symbols["film_transform"],
                    lambda: p.request(0))
        self.assertEqual(p.call(TOKEN), 0)
        self.assertEqual(p.publish() & 63, 0)
        self.assertIsNone(p.consume())

    def test_map_interrupted_by_style_change(self):
        p = Probe()
        p.produce(self.a)
        p.publish(1)
        site, offset = ROUTES[0]
        # Pause at RET after the mapping stub has consumed its arguments.
        p.write(0xE14871A4, pack("<II", 0xD503201F, 0xD65F03C0))
        p.interrupt("photo_image", [site, 0, FRAME, ENTRY], UC_HOOK_CODE, 0xE14871A8,
                    lambda: p.produce(self.b))
        self.assertFalse(p.pointer(IO + offset))
        p.hook(site, 2)
        self.assertIsNone(p.consume())
        p.publish()
        self.assertTrue(p.consume() == p.produce(self.b))

    def test_busy_bank_and_late_base(self):
        p = Probe()
        self.assertEqual(p.publish(1), 0)
        p.hook(0xE1239990)
        p.hook(0xE1239990)
        self.assertEqual(len(p.refreshes), 1)
        p.produce(self.a)
        p.write(READER_BANK, pack("<I", 2))
        self.assertEqual(p.publish(), 0)
        p.write(READER_BANK, bytes(4))
        self.assertTrue(p.publish() & 1)
        self.assertTrue(p.consume() == p.produce(self.a))

    def test_allocation_failure(self):
        p = Probe(prepare=False)
        p.stub(0xE144BA00, lambda size, *_: p._alloc(size) if size <= 4 * 19904 else 0)
        self.assertEqual(p.call(PREPARE), 0)
        self.assertFalse(p.buffers)
        self.assertFalse(p.pointer(BANKS))
        self.assertTrue(p.produce(self.a) == self.a)


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Run without -O to enable simulator assertions.")
    if len(sys.argv) > 1 and not sys.argv[1].startswith("-"):
        OUT = Path(sys.argv.pop(1))
    unittest.main()
