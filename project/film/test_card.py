"""Run the linked LUT loader and import worker against the built Film card.

python -B project/film/test_card.py [dist/film] -v
Only the in-memory card is modified, never the build or the camera.
"""
from pathlib import Path
from struct import pack, unpack, unpack_from
import sys
import unittest
from zlib import crc32

from unicorn.arm64_const import UC_ARM64_REG_LR, UC_ARM64_REG_PC, UC_ARM64_REG_SP, UC_ARM64_REG_X0

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from project.film.presets import LOOKS
from project.v742.test_sound import Camera

OUT = ROOT / "dist/film"
ROOT_DIR = "A:/CFG/PHOTO_LUT/"
LIB = ROOT_DIR+"Library/"
CACHE = ROOT_DIR+"Cache/"
PHOTO = 0x3D6560
BOOT, TICK, PREPARE = 0x3D0A60, 0x3D1B80, 0x3D2910
HEAP, HEAP_SIZE = 0x1000000, 0xa00000  # include transient JPEG workspace
NAME = 0x550000
LENGTH = 33**3*12
HEADER = pack("<8s6I", b"PLUTC01", 1, 33, LENGTH, 1, 1, 0)


def nodes(cube):
    # The generator emits eight digits after the decimal point. Do the
    # truncation using exact integer arithmetic, independently of the packer.
    lines = cube.splitlines()
    assert lines[1] == b"LUT_3D_SIZE 33" and len(lines) == 33**3+4
    result = [int(x.replace(b".", b""))*(1<<20)//100000000
              for line in lines[4:] for x in line.split()]
    assert len(result) == 33**3*3 and max(result) <= 1<<20
    return pack(f"<{len(result)}I", *result)


class Card(Camera):
    def __init__(self, files):
        super().__init__(OUT, dict(files))
        self.u.mem_map(HEAP, HEAP_SIZE)
        self.heap = HEAP

    def cstring(self, address):
        # File paths can be near the top of the emulated stack.
        n = min(256,0xB00000-address) if address<0xB00000 else 256
        return self.read(address,n).split(b"\0",1)[0]

    def _alloc(self, n, *_):
        if self.oom:
            return 0
        address = self.heap
        self.heap += (n+15)&~15
        assert self.heap <= HEAP+HEAP_SIZE
        self.buffers[address] = n
        return address

    def _next(self, handle, entry, *_):
        name = next(self.dir, None)
        if name is None:
            return 1
        raw = name.split("/")[-1].encode()
        self.write(entry, pack("<H6xQ16x104s", self.attrs.get(name,0), len(self.files[name]), raw))
        return 0

    def launch(self, target):
        # A 33-cube has 107,811 decimal components. The ARM parser exceeds
        # the short instruction budget used for the menu and WAV tests.
        self.u.reg_write(UC_ARM64_REG_SP, 0xB00000)
        self.u.reg_write(UC_ARM64_REG_LR, 0x10000)
        self.u.emu_start(target, 0x10000, timeout=30000000)
        assert self.u.reg_read(UC_ARM64_REG_PC) == 0x10000, hex(target)
        assert self.u.reg_read(UC_ARM64_REG_SP) == 0xB00000
        assert not self.fd
        return self.u.reg_read(UC_ARM64_REG_X0)

    def word(self, offset):
        return unpack("<I",self.read(PHOTO+offset,4))[0]

    def boot(self):
        assert self.launch(BOOT)==1, self.word(28)
        assert self.call(PREPARE)==1
        self.write(PHOTO, pack("<I",1))
        self.call("photo_image_request_changed")
        self.call("film_settings_tick",100)
        assert not self.fd

    def manage(self, op, name):
        self.write(NAME, name.encode("ascii")+b"\0")
        assert self.call("photo_manage_named",op,NAME)==1
        assert self.call("photo_manage_busy")==1
        self.launch(TICK)
        assert self.call("photo_manage_busy")==0
        return self.cstring(self.call("photo_manage_status")).decode()

    def asset(self, index):
        slot = self.call("photo_slot",index)
        assert 1 <= slot <= 16
        addr = PHOTO+32+144*(slot-1)
        grid, length, ptr, name = unpack("<IIQ64s", self.read(addr,80))
        assert grid==33 and length==LENGTH and HEAP<=ptr<HEAP+HEAP_SIZE-length
        return slot, name.rstrip(b"\0").decode(), self.read(ptr,length)


class CardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = OUT/"card-root"
        cls.files = {"A:/"+p.relative_to(root).as_posix(): p.read_bytes()
                     for p in sorted(root.rglob("*")) if p.is_file()}
        cls.cubes = [look.title+".cube" for look in LOOKS]
        cls.bins = [look.title+".BIN" for look in LOOKS]
        cls.expected = [nodes(cls.files[LIB+name]) for name in cls.cubes]

    def test_fresh_card(self):
        self.assertEqual(sum(p.startswith(LIB) and p.endswith(".cube") for p in self.files),23)
        self.assertEqual(sorted(p[len(CACHE):] for p in self.files
                                if p.startswith(CACHE) and p.endswith(".BIN")),self.bins)
        for suffix in (0,1):
            cfg = self.files[ROOT_DIR+f"PLPF{suffix}.CFG"]
            self.assertEqual(len(cfg),2516)
            self.assertEqual(crc32(cfg[:-4]),unpack_from("<I",cfg,2512)[0])
            self.assertEqual(unpack_from("<4I64s",cfg),(0x314c5052,0x00710002,suffix,7,bytes(64)))
            for i,name in enumerate(self.bins):
                self.assertEqual(unpack_from("<64s3i",cfg,80+i*76),
                                 (name.encode().ljust(64,b"\0"),0,0,0))
        card = Card(self.files)
        card.boot()
        self.assertEqual((card.word(4),card.word(8)&63,card.word(28)),(7,0,0))
        self.assertEqual(card.call("photo_selected_index"),0)
        self.assertTrue(card.files==self.files, "fresh boot rewrote a card file")
        for i,name in enumerate(self.bins):
            slot, actual, data = card.asset(i+1)
            self.assertEqual(actual,name)
            self.assertEqual(card.files[CACHE+name][:32],HEADER)
            self.assertTrue(data==self.expected[i],name)
            self.assertEqual(card.call("film_settings",slot),0x440a)
            self.assertEqual(card.cstring(card.call("film_name",slot)).decode(),LOOKS[i].title)

    def test_import_delete_duplicate_and_reboot(self):
        card = Card(self.files)
        card.boot()
        for index,(name,cache) in enumerate(zip(self.cubes,self.bins),1):
            with self.subTest(name=name):
                original = self.files[CACHE+cache]
                self.assertIn("exists",card.manage(3,name))
                self.assertEqual(card.word(4),7)
                self.assertTrue(card.files[CACHE+cache]==original)
                slot = card.call("photo_slot",index)
                self.assertEqual(card.call("photo_choose_look",index),1)
                self.assertEqual(card.call("film_adjust",slot,3,4),1)
                self.assertIn("deleted",card.manage(4,cache))
                self.assertEqual((card.word(4),card.word(8)&63),(6,0))
                self.assertNotIn(CACHE+cache,card.files)
                self.assertTrue(card.files[LIB+name]==self.files[LIB+name])
                self.assertIn("Imported",card.manage(3,name))
                self.assertTrue(card.files[CACHE+cache]==original,
                                "firmware import differs from preloaded cache")
                self.assertEqual(card.word(4),7)
                self.assertEqual(card.call("photo_selected_index"),index)
                loaded, actual, data = card.asset(index)
                self.assertEqual(actual,cache)
                self.assertEqual(card.word(8)&63,loaded)
                self.assertEqual(card.call("film_settings",loaded),0x440a)
                self.assertTrue(data==self.expected[index-1])
        reboot = Card(reversed(list(card.files.items())))
        reboot.boot()
        self.assertEqual(reboot.call("photo_selected_index"),7)
        self.assertEqual(reboot.asset(7)[1],self.bins[-1])

    def test_legacy_empty_cache_and_rejected_cube(self):
        files = {k:v for k,v in self.files.items()
                 if not (k.startswith(CACHE) and k.endswith(".BIN"))}
        card = Card(files)
        card.boot()
        self.assertEqual((card.word(4),card.word(8)&63),(0,0))
        card.files[LIB+"Bad.cube"] = b"LUT_3D_SIZE 33\n0 0 0\n"
        card.manage(3,"Bad.cube")
        self.assertNotIn(CACHE+"Bad.BIN",card.files)
        self.assertEqual(card.word(4),0)
        card.manage(3,self.cubes[0])
        self.assertTrue(card.files[CACHE+self.bins[0]]==self.files[CACHE+self.bins[0]])

    def test_personal_settings_survive_reordering_and_full_cache(self):
        card = Card(self.files)
        card.boot()
        slot = card.call("photo_slot",4)
        self.assertEqual(card.call("photo_choose_look",4),1)
        for field,value in ((0,3),(1,1),(2,2),(3,7),(4,6)):
            self.assertEqual(card.call("film_adjust",slot,field,value),1)
        card.call("film_settings_tick",200)
        card.call("film_settings_tick",600)
        card.launch(TICK)
        personal = [p[len(LIB):] for p in self.files if p.startswith(LIB)
                    and p.endswith(".cube") and p[len(LIB):] not in self.cubes]
        for name in personal[:9]:
            self.assertIn("Imported",card.manage(3,name))
        self.assertEqual(card.word(4),16)
        before = dict(card.files)
        self.assertIn("full",card.manage(3,personal[9]))
        self.assertTrue(card.files==before)
        card.call("film_settings_tick",800)
        card.call("film_settings_tick",1200)
        reboot = Card(reversed(list(card.files.items())))
        reboot.boot()
        index = sorted(personal[:9]+self.cubes).index(self.cubes[3])+1
        slot = reboot.call("photo_slot",index)
        self.assertEqual(reboot.asset(index)[1],self.bins[3])
        self.assertEqual([reboot.call("film_param",slot,k) for k in range(5)],[3,1,2,7,6])
        for i in (0,1):
            path = ROOT_DIR+f"PLQ{i}.CFG"
            self.assertEqual(reboot.files[path],self.files[path])

    def test_out_of_memory_and_missing_curves(self):
        for oom in (True,False):
            card = Card(self.files)
            card.oom=oom
            if not oom:
                del card.files[ROOT_DIR+"PLUTXFER.BIN"]
            self.assertEqual(card.launch(BOOT),0)
            self.assertEqual(card.word(28),7 if oom else 8)
            self.assertFalse(card.buffers)


if __name__=="__main__":
    if not __debug__:
        raise SystemExit("Run without -O to enable simulator assertions.")
    if len(sys.argv)>1 and not sys.argv[1].startswith("-"):
        OUT = Path(sys.argv.pop(1))
    unittest.main()
