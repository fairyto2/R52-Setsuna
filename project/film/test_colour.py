"""Exercise the Film kit's linked AArch64 colour transform and real LUTs.

python -B project/film/test_colour.py [dist/film] -v
Only the simulator's memory is written. No camera or firmware image needed.
"""
from pathlib import Path
from random import Random
from struct import pack, unpack
import sys
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from project.film import test_card
from project.film.presets import LOOKS, render

PHOTO = test_card.PHOTO
SRC, DST, SELECTION = 0x560000, 0x570000, 0x580000
FLAGS = 0xC0000000
STRENGTH, PROTECT, HIGH, LOW = 3, 4, 5, 6


def node(y, cb=0, cr=0, flags=0):
    return (flags << 30) | (y << 20) | ((cb & 1023) << 10) | (cr & 1023)


def channels(w):
    return ((w >> 20) & 1023, (((w >> 10) & 1023) ^ 512)-512, ((w & 1023) ^ 512)-512)


def reference(look, w):
    """Float reference for in-gamut probes, independent of the Q20 sampler."""
    y, u, v = channels(w)
    rgb = ((y+1.402*v)/1024, (y-.344136*u-.714136*v)/1024, (y+1.772*u)/1024)
    assert min(rgb) >= 0 and max(rgb) <= 1
    r, g, b = render(look, *rgb)
    luma = .299*r + .587*g + .114*b
    return tuple(round(c*1024) for c in (luma, (b-luma)/1.772, (r-luma)/1.402))


def blend(a, b, strength):
    delta = (b-a)*strength
    return a + (1 if delta >= 0 else -1)*((abs(delta)+5)//10)


class ColourTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = test_card.OUT / "card-root"
        cls.files = {"A:/"+p.relative_to(root).as_posix(): p.read_bytes()
                     for p in sorted(root.rglob("*")) if p.is_file()}

    def setUp(self):
        self.card = test_card.Card(self.files)
        self.card.boot()
        self.assertEqual(self.card.word(4), 7)
        # LutState.curves follows assets, menu options and packed profiles.
        ptr = PHOTO + 32 + 32*144 + 33*24 + 32*4
        self.curves, = unpack("<Q", self.card.read(ptr, 8))
        self.assertEqual(self.card.buffers[self.curves], 32776)

    def select(self, index):
        self.assertEqual(self.card.call("photo_choose_look", index), 1)
        self.slot = self.card.call("photo_slot", index)
        self.assertEqual(self.card.word(8) & 63, self.slot)
        self.asset = PHOTO + 32 + 144*(self.slot-1)
        self.assertEqual(self.card.cstring(self.asset+16).decode(), LOOKS[index-1].title+".BIN")

    def adjust(self, field, value):
        self.assertEqual(self.card.call("film_adjust", self.slot, field, value), 1)

    def transform(self, words, in_place=False):
        c = self.card
        # Use the active packed profile, including the original EV/sat/contrast controls.
        selected = c.word(8)
        c.write(SELECTION, pack("<Iiii", selected & 63, ((selected >> 6) & 31)-9,
                                ((selected >> 11) & 15)-4, ((selected >> 15) & 15)-4))
        fmt = f"<{len(words)}I"
        raw = pack(fmt, *words)
        dst = SRC if in_place else DST
        c.write(SRC, raw)
        if not in_place:
            c.write(DST, bytes(len(raw)))
        guard = b"\xa5"*16
        c.write(dst-16, guard)
        c.write(dst+len(raw), guard)
        self.assertEqual(c.call("film_transform", SRC, dst, len(words), self.asset,
                                self.curves, SELECTION), 1)
        self.assertEqual(c.read(dst-16, 16), guard)
        self.assertEqual(c.read(dst+len(raw), 16), guard)
        if not in_place:
            self.assertTrue(c.read(SRC,len(raw)) == raw)
        return unpack(fmt, c.read(dst,len(raw)))

    def test_all_seven_preloaded_looks(self):
        probes = [node(y) for y in range(0,1024,32)]
        probes += [node(530,-64,96), node(360,-64,96), node(530,96,-64), node(550,-75,-85)]
        results = set()
        for i, look in enumerate(LOOKS, 1):
            with self.subTest(look=look.title):
                self.select(i)
                out = self.transform(probes)
                self.assertEqual(out, self.transform(probes, in_place=True))
                results.add(out)
                for source, actual in zip(probes, out):
                    expected = reference(look, source)
                    for a, b in zip(channels(actual), expected):
                        self.assertLessEqual(abs(a-b), 3, (look.title, channels(source), expected))
                ramp = [channels(w)[0] for w in out[:32]]
                self.assertTrue(all(a < b for a,b in zip(ramp,ramp[1:])))
                if i == 7:
                    self.assertTrue(all(max(abs(v) for v in channels(w)[1:]) <= 1 for w in out))
        self.assertEqual(len(results), 7)

    def test_zero_strength_exact_full_native_grid(self):
        rng = Random(0x52)
        words = (0, 0xffffffff, node(1023,-512,511,2), node(0,511,-512,1))
        words += tuple(rng.getrandbits(32) for _ in range(17**3-len(words)))
        self.select(6)
        for field, value in enumerate((6, 3, -4, 0, 10, 4, -4)):
            self.adjust(field, value)
        self.assertTrue(self.transform(words, in_place=True) == words)

    def test_strength_interpolates_signed_chroma_and_preserves_flags(self):
        ramp = [node(320,-64,96), node(660,94,-78), node(555,-125,-105),
                node(0,-512,511), node(1023,511,-512), node(512)]
        words = [w | (flag << 30) for w in ramp for flag in range(4)]
        self.select(6)
        full = self.transform(words)
        self.assertTrue(any(channels(a) != channels(b) for a,b in zip(words,full)))
        for i in range(0,len(words),4):
            self.assertEqual(len({channels(w) for w in full[i:i+4]}), 1)
        for strength in (0, 1, 3, 5, 9, 10):
            self.adjust(STRENGTH, strength)
            for start, end, actual in zip(words,full,self.transform(words)):
                self.assertEqual(actual & FLAGS, start & FLAGS)
                self.assertEqual(channels(actual), tuple(blend(a,b,strength)
                                 for a,b in zip(channels(start),channels(end))))

    def test_skin_protection_warm_blue_and_dark(self):
        self.select(6)
        warm, blue, dark = node(530,-64,96), node(530,96,-64), node(48,-64,96)
        words = (warm,blue,dark)
        base = self.transform(words)
        self.assertNotEqual(channels(base[0])[1:], channels(warm)[1:])
        self.assertNotEqual(channels(base[1])[1:], channels(blue)[1:])
        for protection in (5,10):
            self.adjust(PROTECT, protection)
            result = self.transform(words)
            self.assertEqual(result[1:], base[1:])
            y, u, v = channels(result[0])
            self.assertEqual(y, channels(base[0])[0])
            self.assertEqual((u,v),tuple(blend(a,b,10-protection)
                             for a,b in zip(channels(warm)[1:],channels(base[0])[1:])))

    def test_highlight_and_shadow_direction(self):
        self.select(4)
        words = [node(y,0,0,3) for y in range(0,1024,16)]
        baseline = self.transform(words)
        for field in (HIGH, LOW):
            for amount in (-4,4):
                self.adjust(field, amount)
                changed = 0
                for original, adjusted in zip(baseline,self.transform(words)):
                    y, u, v = channels(original)
                    new_y, new_u, new_v = channels(adjusted)
                    self.assertEqual((new_u,new_v,adjusted & FLAGS), (u,v,FLAGS))
                    if (y >= 512) == (field == HIGH):
                        self.assertGreaterEqual((new_y-y)*amount, 0)
                        changed += int(new_y != y)
                    else:
                        self.assertEqual(new_y,y)
                self.assertGreater(changed,20)
                self.adjust(field,0)
        self.assertEqual(self.transform(words),baseline)


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Run without -O to enable simulator assertions.")
    if len(sys.argv) > 1 and not sys.argv[1].startswith("-"):
        test_card.OUT = Path(sys.argv.pop(1))
    unittest.main()
