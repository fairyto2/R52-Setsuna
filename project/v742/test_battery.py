"""Exercise the linked battery HUD in Unicorn. Run python project/v742/test_battery.py dist/dev."""
import struct
import sys
import unittest
from pathlib import Path

from unicorn.arm64_const import UC_ARM64_REG_X0
if __package__:
    from .test_sound import Camera
else:
    from test_sound import Camera


OUT = Path("dist/dev")
WINDOW, REGION, MESSAGE, DATA = 0x640000, 0x650000, 0x660000, 0x670000
EVENT, REPORT = 0x10400001, 0x8003001D
CLEAR, WHITE, BLACK = 0x40000000, 0x40000001, 0x40000002
REGIONS = (0x600100, 0x600200, 0x600300, 0x600400)
LAYERS = REGIONS[2:]
EVF_ORIGIN = (152, 9)  # Nonzero on both axes to catch a lost or doubled offset.


class BatteryTest(unittest.TestCase):
    def setUp(self):
        c = self.c = Camera(OUT)
        self.log, self.created, self.clients = [], [], []
        self.info, self.evf = 1, 0
        self.now = 1
        self.requests, self.reads = [], []
        self.cache_bytes = 96
        c.stub(0xE05BB730, self.read_cache)
        c.stub(0xE05BAC50, self.request)
        c.stub(0xE139D440, lambda *_: self.now)
        c.write(0x1054D8, struct.pack("<Q", WINDOW))
        c.write(WINDOW, struct.pack("<QQ", 0xE2CC5B50, REGION))
        c.write(REGION, struct.pack("<QI", 0xE2CF69E8, 1))
        c.stub(0xE05195A0, lambda *_: 0)
        c.stub(0x7B122C, self.create)
        c.stub(0x7B1C20, lambda *args: self.clients.append(args) or 73)
        c.stub(0xE0B81050, self.register)
        c.stub(0xE06F5C60, lambda *_: self.info)
        c.stub(0xE07B7CD0, lambda *_: 0)
        c.stub(0xE064E020, lambda *_: self.evf)
        c.stub(0xE0B830B0, self.layout)
        c.stub(0xE0B8D3D0, lambda *_: 23)
        c.stub(0xE0B8D3F0, lambda *_: 0xFF000000)
        for address, name in [(0xE0B940B0, "hide"), (0xE0B93F40, "show"),
                              (0xE0B93C90, "move"), (0xE0B94180, "redraw")]:
            c.stub(address, lambda r, x, y, _, op=name: self.log.append((op, r, x, y)))
        c.stub(0xE0B94850, self.paint)
        c.stub(0xE0B94810, self.paint)
        c.call(0x7B352C, 0, 0, 0, 0)  # actual temp_gui_complete registration
        self.assertEqual(len(self.created), 4)
        self.assertEqual(c.read(0x7B4A40, 8), struct.pack("<Q", 0x620000))
        self.assertEqual([x[5] for x in self.created], [0, 1, 0, 1])
        self.x, self.y, self.w, self.h, self.draw, _ = self.created[2]

    def read_cache(self, prop, address, size, _):
        self.reads.append(prop)
        self.c.write(address, struct.pack("<Q", DATA))
        self.c.write(size, struct.pack("<I", self.cache_bytes))
        return 0

    def request(self, prop, address, size, _):
        self.requests.append((prop, self.c.read(address, size)))

    def map_request(self, payload=31, target=0xE05BAC50):
        # Synthetic FW132 caller. A different request byte or BL destination
        # must never enable active refresh.
        base = 0xE0600000
        self.c.write(0x740000, struct.pack("<Q", base | 0x703))
        code = [0x52800003 | payload << 5, 0x528003A0, 0x91007FE1, 0x52800022,
                0x72B00060, 0x39007FE3]
        pc = base + 128 + 4 * len(code)
        code.append(0x94000000 | (((target - pc) // 4) & 0x3FFFFFF))
        self.c.write(base + 128, struct.pack("<7I", *code))

    def create(self, x, y, w, h):
        self.created.append((x, y, w, h, self.c.u.reg_read(UC_ARM64_REG_X0 + 4),
                             self.c.u.reg_read(UC_ARM64_REG_X0 + 6)))
        return REGIONS[len(self.created) - 1]

    def register(self, client, context, *_):
        self.client = client
        self.assertEqual(context, 0)
        return 0x620000

    def layout(self, display, x, y, _):
        self.assertEqual(display, 1)
        self.c.write(x, struct.pack("<I", EVF_ORIGIN[0]))
        self.c.write(y, struct.pack("<I", EVF_ORIGIN[1]))

    def paint(self, r, x, y, w):
        self.assertEqual(r, self.target)
        h = self.c.u.reg_read(UC_ARM64_REG_X0 + 4)
        color = self.c.u.reg_read(UC_ARM64_REG_X0 + 5)
        left, top, right, bottom = self.clip
        self.assertTrue(left <= x < x+w <= right and top <= y < y+h <= bottom)
        for row in range(y, y+h):
            for col in range(x, x+w):
                self.pixels[col, row] = color

    def render(self, rect=None, slot=2):
        # Compare the final raster. The painter may merge adjacent strokes.
        _, _, width, height, draw, _ = self.created[slot]
        x, y, w, h = rect or (0, 0, width, height)
        self.clip = max(0, x), max(0, y), min(width, x+w), min(height, y+h)
        self.target = REGIONS[slot]
        self.pixels = {}
        self.c.call(draw, self.target, 0, x, y, w, h)
        return self.pixels

    def send(self, level=None, count=1, size=96, prop=REPORT, event=EVENT):
        packet = 0
        if level is not None:
            self.c.write(DATA, struct.pack("<IB91x", count, level))
            self.c.write(MESSAGE, struct.pack("<IIQII", prop, 0, DATA, 0, size))
            packet = MESSAGE
        self.log.clear()
        self.assertEqual(self.c.call(self.client, 0, event, 9, packet, 0), 73)
        self.assertEqual(self.clients[-1], (0, event, 9, packet))
        self.assertTrue(all(item[1] in LAYERS for item in self.log))
        return [x[0] for x in self.log]

    def test_visibility_and_report_validation(self):
        self.assertEqual(self.send(98, event=0x800), [])
        self.assertEqual(self.send(2, prop=0x80030004), [])
        self.assertEqual(self.send(0, count=0), [])
        self.assertEqual(self.send(33, size=4), [])
        self.assertEqual(self.send(101), [])
        self.assertEqual(self.send(0), ["show"] * 2)
        self.assertEqual(self.send(0), [])
        self.assertEqual(self.send(54), ["redraw"] * 2)
        self.assertEqual(self.send(50, count=2), ["hide"] * 2)
        self.assertEqual(self.send(100), ["show"] * 2)
        self.assertEqual(self.send(255), ["hide"] * 2)

    def test_cache_gates_and_invalid_size(self):
        self.c.write(DATA, struct.pack("<IB91x", 1, 83))
        self.map_request(payload=30)
        self.c.tick()
        self.assertEqual(self.reads, [])
        self.send()
        self.c.write(0x22A74C, struct.pack("<I", 1))
        self.c.tick()
        self.assertEqual(self.reads, [])
        self.c.write(0x22A74C, bytes(4))
        self.cache_bytes = 4
        self.c.tick()
        self.assertEqual(self.send(), [])
        self.cache_bytes = 96
        self.c.call("battery_tick", 10300)
        self.assertEqual(self.send(), ["show"] * 2)
        self.assertEqual(self.reads, [REPORT, REPORT])
        self.assertEqual(self.requests, [])
        self.info = 0
        self.assertEqual(self.send(), ["hide"] * 2)
        self.c.call("battery_tick", 20300)
        self.assertEqual(self.reads, [REPORT, REPORT])

    def test_confirmed_query_and_deferred_read(self):
        self.c.write(DATA, struct.pack("<IB91x", 1, 83))
        self.map_request()
        self.send()
        self.c.tick()
        self.assertEqual(self.requests, [(REPORT, b"\x1f")])
        self.assertEqual(self.reads, [])
        self.c.call("battery_tick", 399)
        self.assertEqual(self.reads, [])
        self.c.call("battery_tick", 400)
        self.assertEqual(self.reads, [REPORT])
        self.assertEqual(self.send(), ["show"] * 2)
        self.c.call("battery_tick", 10099)
        self.assertEqual(len(self.requests), 1)
        self.c.call("battery_tick", 10100)
        self.assertEqual(len(self.requests), 2)

    def test_unrelated_call_uses_only_cache(self):
        self.map_request(target=0xE05BAC54)
        self.send()
        self.c.tick()
        self.assertEqual(self.reads, [REPORT])
        self.assertEqual(self.requests, [])

    def test_same_value_refreshes_age_without_redrawing(self):
        self.assertEqual(self.send(90), ["show"] * 2)
        self.now += 110000000
        self.assertEqual(self.send(90), [])
        self.now += 110000000
        self.assertEqual(self.send(), [])
        self.now += 10000000
        self.assertEqual(self.send(), ["hide"] * 2)
        self.assertEqual(self.send(89), ["show"] * 2)

    def test_top_row_on_both_layers_and_displays(self):
        self.assertEqual(self.created[2][:5], self.created[3][:5])
        self.assertEqual((self.x, self.y, self.w, self.h), (602, 46, 64, 32))
        self.assertEqual((self.y, self.h), (self.created[0][1], self.created[0][3]))
        self.assertEqual(self.send(83), ["show"] * 2)
        rear = self.render()
        self.assertEqual(self.render(slot=3), rear)
        rows = {y for (_, y), color in rear.items() if color == WHITE}
        self.assertEqual({self.y + y for y in rows}, set(range(52, 72)))
        # Use the existing linked meter's painted extent as the centerline
        # reference, independent of the padding around either drawing.
        bar = self.render(slot=0)
        bar_rows = {y for (_, y), color in bar.items() if color == WHITE}
        self.assertEqual(min(rows) + max(rows), min(bar_rows) + max(bar_rows))
        for display, x, y in [(1, 602 + EVF_ORIGIN[0], 28 + EVF_ORIGIN[1]), (0, 602, 46)]:
            self.evf = display
            self.assertEqual(self.send(83), ["hide", "move", "show"] * 2)
            self.assertEqual([op[1:] for op in self.log if op[0] == "move"],
                             [(r, x, y) for r in LAYERS])
            self.assertEqual(self.send(83), [])
            self.assertEqual(self.render(), rear)

    def test_menu_info_playback_and_viewfinder(self):
        self.c.write(0x26A530, struct.pack("<Q", WINDOW))
        self.assertEqual(self.send(81), [])
        self.c.write(0x26A530, bytes(8))
        self.assertEqual(self.send(), ["show"] * 2)
        self.evf = 1
        self.assertEqual(self.send(), ["hide", "move", "show"] * 2)
        self.assertEqual(self.log[1][2:], (self.x + EVF_ORIGIN[0], 28 + EVF_ORIGIN[1]))
        self.info = 0
        self.assertEqual(self.send(), ["hide"] * 2)
        self.info, self.evf = 1, 0
        self.assertEqual(self.send(), ["move", "show"] * 2)
        self.assertEqual(self.log[0][2:], (self.x, self.y))
        self.c.write(REGION + 8, bytes(4))
        self.assertEqual(self.send(), ["hide"] * 2)
        self.c.write(0x1054D8, struct.pack("<Q", 17))
        self.assertEqual(self.send(83), [])

    def test_digit_size_spacing_and_fixed_percent(self):
        digits = {}
        for level in range(101):
            with self.subTest(level=level):
                self.send(level)
                pixels = self.render()
                self.assertEqual(len(pixels), 64 * 32)
                ink = {p for p, color in pixels.items() if color == WHITE}
                if level == 0:
                    percent = {(x, y) for x, y in ink if x >= 45}
                    self.assertEqual({x for x, _ in percent}, set(range(45, 61)))
                    self.assertEqual({y for _, y in percent}, set(range(6, 26)))
                if level < 10:
                    digit = frozenset((x-31, y) for x, y in ink if x < 45)
                    self.assertEqual({y for _, y in digit}, set(range(6, 26)))
                    self.assertTrue(all(0 <= x < 12 for x, _ in digit))
                    self.assertNotIn(digit, digits.values())
                    digits[str(level)] = digit
                text = str(level)
                left = 45 - 14 * len(text)
                expected = percent | {(left + 14*i + x, y) for i, d in enumerate(text)
                                      for x, y in digits[d]}
                self.assertEqual(ink, expected)
                # The backing shrinks with the number, clearing stale digits.
                for (x, y), color in pixels.items():
                    if (x, y) not in ink:
                        self.assertEqual(color, BLACK if x >= left-3 and 3 <= y < 29 else CLEAR)

    def test_partial_paint_matches_full_raster(self):
        for level in (100, 83, 7, 0):
            self.send(level)
            full = self.render()
            for rect in [(18, 4, 15, 8), (44, 11, 12, 13), (60, 25, 1, 1),
                         (-4, -8, 22, 27), (37, 19, 42, 21), (64, 0, 8, 8), (0, 0, 0, 12)]:
                with self.subTest(level=level, rect=rect):
                    x, y, w, h = rect
                    expected = {(i, j): color for (i, j), color in full.items()
                                if x <= i < x+w and y <= j < y+h}
                    self.assertEqual(self.render(rect), expected)


if __name__ == "__main__":
    if len(sys.argv) > 1 and not sys.argv[1].startswith("-"):
        OUT = Path(sys.argv.pop(1))
    unittest.main()
