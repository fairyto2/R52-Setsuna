"""Exercise the linked AArch64 JPEG worker, codec and filter on a RAM card.

Run python -B project/film/test_export.py [dist/film]. No camera I/O.
"""
from pathlib import Path
import struct
import sys
import unittest

from unicorn import UC_HOOK_CODE
from unicorn.arm64_const import UC_ARM64_REG_LR, UC_ARM64_REG_SP, UC_ARM64_REG_X0

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from project.v742.test_sound import Camera

OUT = ROOT / "dist/film"
IDLE, WAIT, BUSY, OK, EMPTY, DISABLED, IO, BAD_JPEG, NOMEM = range(9)


def sample():
    # 8x8 gray image with one zero DC and one EOB symbol per component.
    def marker(t, payload):
        return struct.pack(">HH", 0xff00+t, len(payload)+2) + payload

    tables = b"".join(bytes([t, 1]) + bytes(16) for t in (0, 16))
    return (b"\xff\xd8" + marker(0xdb, b"\x00"+bytes([2])*64)
            + marker(0xc0, bytes.fromhex("080008000803011100021100031100"))
            + marker(0xc4, tables) + marker(0xda, bytes.fromhex("03010002000300003f00"))
            + b"\x03\xff\xd9")


JPG = sample()
A1 = "A:/DCIM/100CANON/IMG_0001.JPG"
A2 = "A:/DCIM/100CANON/IMG_0002.JPG"
A3 = "A:/DCIM/100CANON/IMG_0003.JPG"
B1 = "B:/DCIM/100CANON/_MG_0001.jpg"
FILM = "A:/CFG/FILM/"


class Probe(Camera):
    def __init__(self, files=None, drive="A"):
        super().__init__(OUT, files, drive)
        raw = (OUT / "card-root/AUTOEXEC.BIN").read_bytes()
        self.write(0x39f790, raw[0x198000:0x1a8000])
        self.mounts = {"A", "B"}
        self.drive = drive
        self.no_dir = self.no_task = self.fail_write = False
        self.grow_input = None
        self.fail_dir = ""
        self.timestamps = {}
        self.events, self.tasks, self.pauses, self.created = [], [], [], []
        self.handles = {}
        self.stub(0xe144eca0, self._task)
        self.stub(0xe144ea38, lambda delay, *_: self.pauses.append(delay))
        self.stub(0xe115ec40, self._end)
        self.stub(0xe115e4b0, self._output)

    def _task(self, name, priority, stack, fn):
        self.tasks.append((self.cstring(name), priority, stack))
        assert fn != 0
        self.worker_entry = fn
        return 0 if self.no_task else 2

    def cstring(self, address):
        # Short local paths can live just below the simulated stack ceiling.
        return self.read(address, min(104, 0xb00000-address)).split(b"\0", 1)[0]

    def _first(self, p, entry, *_):
        path = self.cstring(p).decode()
        self.events.append(path)
        if path[0] not in self.mounts:
            return 0
        children = {}
        for f, data in self.files.items():
            if not f.startswith(path):
                continue
            name, sep, tail = f[len(path):].partition("/")
            children[name] = (0x10 if sep else self.attrs.get(f, 0),
                              0 if sep else len(data), self.timestamps.get(f, 0))
        if not children and len(path) > 3 and (self.no_dir or path != self.drive+":/CFG/FILM/"):
            return 0
        h = 2
        while h in self.handles:
            h += 2
        self.handles[h] = (path, iter(children.items()))
        self._next(h, entry)
        return h

    def _next(self, h, entry, *_):
        path, it = self.handles[h]
        val = next(it, None)
        if val is None:
            return 2 if path == self.fail_dir else 1
        name, (attr, size, stamp) = val
        self.write(entry, struct.pack("<H6xQQQ104s", attr, size, stamp, stamp, name.encode()))
        return 0

    def _end(self, h, *_):
        del self.handles[h]
        return 0

    def _create(self, addr, *_):
        name = self.cstring(addr).decode()
        assert name.startswith(self.drive+":/CFG/FILM/") and name not in self.files
        self.created.append(name)
        return super()._create(addr)

    def _output(self, fd, source, size, *_):
        assert self.fd[fd][0] in self.created
        if self.grow_input:
            self.files[self.grow_input] += b"still writing"
            self.grow_input = None
        return -1 if self.fail_write else self._write(fd, source, min(63, size))

    def _free(self, addr, *_):
        super()._free(addr)
        self.heap = addr

    def tick(self, auto=1, amount=45):
        previous = len(self.events)
        self.call("film_export_tick", ord(self.drive), amount, 0, 0, auto)
        assert len(self.events) == previous

    def step(self, n=1):
        for _ in range(n):
            self.call("film_export_step")
            assert not self.handles and not self.fd and not self.buffers

    def latest(self):
        return self.call("film_export_latest")

    def status(self):
        return self.call("film_export_status")

    def capture(self):
        self.call("film_export_capture")


class TestExport(unittest.TestCase):
    def test_linked_capture_dispatch_and_registered_worker(self):
        c = Probe({A1: JPG})
        c.tick()
        c.step()  # Establish the per-card cursor before the new image exists.
        before = c.events.copy()
        c.files[A2] = JPG
        frame, entry = 0x520000, 0x520400
        c.write(frame, bytes(800))
        c.write(entry, bytes(800))
        trace = []

        # Observe the actual linked dispatcher and original DGO routine without
        # replacing either function. DGO is off and receives an empty frame.
        def observe(cpu, pc, size, name):
            args = tuple(cpu.reg_read(UC_ARM64_REG_X0+i) for i in range(3))
            trace.append((name, args if name != "film_export_capture" else ()))

        for name in ("film_dispatch", "film_export_capture", "dgo_dispatch"):
            addr = c.symbols[name]
            c.u.hook_add(UC_HOOK_CODE, observe, name, begin=addr, end=addr)

        for site, phase, capture in ((0xe0e580e0, 0, False), (0xe0e63550, 2, False),
                                     (0xe0e63550, 0, True)):
            trace.clear()
            args = (site, phase, frame)
            self.assertEqual(c.call(0x3d35b8, *args, entry), 0)
            expected = [("film_dispatch", args)]
            if capture:
                expected.append(("film_export_capture", ()))
            expected.append(("dgo_dispatch", args))
            self.assertEqual(trace, expected)
            if not capture:
                c.step(16)
            self.assertEqual(c.events, before)
            self.assertFalse(c.created)

        # Enter the task pointer that FilmJPEG actually registered. Bound its
        # infinite loop by stopping at the twelfth 200 ms scheduler yield.
        polls = []
        def sleep(delay, *_):
            if delay == 200:
                polls.append(delay)
                if len(polls) == 12:
                    c.u.emu_stop()

        c.stub(0xe144ea38, sleep)
        c.u.reg_write(UC_ARM64_REG_X0, 0)
        c.u.reg_write(UC_ARM64_REG_SP, 0xb00000)
        c.u.reg_write(UC_ARM64_REG_LR, 0x10000)
        c.u.emu_start(c.worker_entry, 0x10000, count=10000000)
        self.assertEqual(len(polls), 12)
        self.assertEqual(c.status(), OK)
        self.assertEqual(c.created, [FILM+"A1000002-00.JPG"])
        self.assertTrue(c.files[c.created[0]].endswith(b"\xff\xd9"))
        self.assertEqual((c.files[A1], c.files[A2]), (JPG, JPG))
        self.assertFalse(c.handles or c.fd or c.buffers)

    def test_disabled_and_idle_do_no_io(self):
        c = Probe({A1: JPG})
        c.tick(amount=0)
        c.capture()
        self.assertEqual(c.latest(), 0)
        c.step(30)
        self.assertEqual(c.status(), DISABLED)
        self.assertFalse(c.tasks or c.events)
        c.tick(0)
        c.capture()
        c.step(30)
        self.assertFalse(c.tasks or c.events)
        c.tick()
        c.step()
        self.assertEqual(c.tasks, [(b"FilmJPEG", 31, 16384)])
        before = c.events.copy()
        c.step(30)
        self.assertEqual(c.events, before)
        self.assertEqual(c.files, {A1: JPG})

    def test_manual_uses_file_time_and_avoids_existing_names(self):
        old = FILM + "B1000001-00.JPG"
        c = Probe({A2: JPG, B1: JPG, old: b"preserve"})
        c.timestamps = {A2: 100, B1: 200}
        c.tick(0)
        self.assertEqual(c.latest(), 1)
        self.assertEqual(c.latest(), 0)
        self.assertEqual(c.status(), WAIT)
        c.tick(0)
        c.step(12)
        self.assertEqual(c.status(), OK)
        self.assertEqual(c.created, [FILM+"B1000001-01.JPG"])
        data = c.files[c.created[0]]
        self.assertTrue(data.startswith(b"\xff\xd8") and data.endswith(b"\xff\xd9"))
        self.assertNotEqual(data, JPG)
        self.assertEqual(c.files[old], b"preserve")
        self.assertEqual(c.files[A2], JPG)
        self.assertEqual(c.files[B1], JPG)

    def test_auto_burst_busy_and_fallback(self):
        c = Probe({A1: JPG, B1: JPG}, drive="B")
        c.tick()
        c.step()
        c.files.update({A3: JPG, A2: JPG})
        c.write(0x22a73c, struct.pack("<I", 2))
        c.tick()
        before = c.events.copy()
        c.step(10)
        self.assertEqual(c.events, before)
        self.assertFalse(c.created)
        c.write(0x22a73c, bytes(4))
        c.step(25)
        self.assertEqual(c.created, ["B:/CFG/FILM/A1000002-00.JPG",
                                     "B:/CFG/FILM/A1000003-00.JPG"])
        self.assertEqual(c.status(), OK)
        c.capture()
        c.step(30)
        self.assertEqual(len(c.created), 2)

    def test_empty_card_vs_newly_mounted_card(self):
        c = Probe()
        c.mounts.remove("B")
        c.tick()
        c.step()
        c.files.update({A1: JPG, B1: JPG})
        c.mounts.add("B")
        c.capture()
        c.step(24)
        self.assertEqual(c.created, [FILM+"A1000001-00.JPG"])

    def test_partial_file_and_change_of_config(self):
        c = Probe({A1: JPG})
        c.tick()
        c.step()
        c.files[A2] = JPG[:-2]
        c.capture()
        c.step(12)
        self.assertFalse(c.created)
        c.files[A2] = JPG
        c.step(12)
        self.assertEqual(c.status(), OK)
        c.files[A3] = JPG
        c.capture()
        c.step(6)
        c.tick(amount=0)
        c.step(20)
        c.tick()
        c.step()
        c.capture()
        c.step(25)
        self.assertEqual(c.created, [FILM+"A1000002-00.JPG"])

    def test_abort_and_clean_up(self):
        for flaw, status in (("no_task", NOMEM), ("oom", NOMEM), ("no_dir", IO),
                             ("fail_write", IO), ("readonly", IO), ("bad_image", BAD_JPEG),
                             ("fail_dir", IO)):
            with self.subTest(flaw=flaw):
                old = b"\xff\xd8invalid\xff\xd9" if flaw == "bad_image" else JPG
                c = Probe({A1: old})
                setattr(c, flaw, "A:/DCIM/" if flaw == "fail_dir" else True)
                c.tick(0)
                self.assertEqual(c.latest(), 1)
                c.tick(0)
                if not c.no_task:
                    c.step(40)
                self.assertEqual(c.status(), status)
                self.assertEqual(c.files, {A1: old})

    def test_task_retry_requires_manual_action(self):
        c = Probe({A1: JPG})
        c.no_task = True
        c.tick()
        for _ in range(15):
            c.tick()
        self.assertEqual(c.status(), NOMEM)
        self.assertEqual(len(c.tasks), 1)
        c.no_task = False
        self.assertEqual(c.latest(), 1)
        c.tick()
        c.step(15)
        self.assertEqual(c.status(), OK)
        self.assertEqual(len(c.tasks), 2)
        self.assertEqual(c.files[A1], JPG)

    def test_skip_hidden_files_and_non_dcf_paths(self):
        c = Probe({A1: JPG, "A:/DCIM/100CANON/IMG_1234.CR3": JPG,
                   "B:/DCIM/100OTHER/../hidden.jpg": JPG,
                   "A:/DCIM/../IMG_9999.JPG": JPG, "B:/DCIM/100CANON/IMG_1234.JPG.bak": JPG})
        c.attrs[A1] = 2
        c.tick(0)
        self.assertEqual(c.latest(), 1)
        c.tick(0)
        c.step(10)
        self.assertEqual(c.status(), EMPTY)
        self.assertFalse(c.created)

    def test_no_free_name_or_input_changed_during_conversion(self):
        c = Probe({A1: JPG})
        for i in range(100):
            c.files[FILM+f"a1000001-{i:02d}.jpg"] = b"already saved"
        before = c.files.copy()
        c.tick(0)
        self.assertEqual(c.latest(), 1)
        c.tick(0)
        c.step(12)
        self.assertEqual(c.status(), IO)
        self.assertFalse(c.created)
        self.assertEqual(c.files, before)
        c = Probe({A1: JPG})
        c.grow_input = A1
        c.tick(0)
        self.assertEqual(c.latest(), 1)
        c.tick(0)
        c.step(12)
        self.assertEqual(c.status(), IO)
        self.assertTrue(c.created)
        self.assertEqual(c.files, {A1: JPG+b"still writing"})

    def test_rollover_and_nonblocking_directory_scan(self):
        old = "A:/DCIM/100CANON/IMG_9999.JPG"
        nxt = "A:/DCIM/101CANON/IMG_0001.JPG"
        c = Probe({old: JPG})
        for i in range(150):
            c.files[f"A:/DCIM/100CANON/IMG_{i:04d}.CR3"] = b"RAW"
        c.tick()
        c.step()
        self.assertIn(10, c.pauses)
        c.files[nxt] = JPG
        c.capture()
        c.step(20)
        self.assertEqual(c.created, [FILM+"A1010001-00.JPG"])
        self.assertEqual(c.status(), OK)


if __name__ == "__main__":
    if len(sys.argv) > 1 and not sys.argv[1].startswith("-"):
        OUT = Path(sys.argv.pop(1))
    unittest.main()
