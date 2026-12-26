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
COUNT, LABEL = 0x3D, 0xF430
SOURCE, VALUE, TEMPORARY = 0x680000, 0x690000, 0x6A0000
STYLE = {0x300: struct.pack("<I", 0), 0x400: struct.pack("<I", 1),
         0xE00: struct.pack("<I", 7), 0x1500: b"\xfe",
         0x800: struct.pack("<I", 0x50000001), 0xF00: struct.pack("<I", 0x50000001)}


class BatteryTest(unittest.TestCase):
    def setUp(self):
        c = self.c = Camera(OUT)
        self.regions, self.clients, self.created = [], [], []
        self.info, self.evf, self.count_visible = 1, 0, 1
        self.now = 1
        self.requests, self.reads, self.style_reads = [], [], []
        self.cache_bytes = 96
        self.fail_create, self.fail_caption, self.redraws = False, False, 0
        self.mount(WINDOW)
        self.widget(SOURCE)
        c.stub(0xE05BB730, self.read_cache)
        c.stub(0xE05BAC50, self.request)
        c.stub(0xE139D440, lambda *_: self.now)
        c.stub(0xE05195A0, lambda *_: 0)
        c.stub(0x7B122C, self.create_region)
        c.stub(0x7B1C20, lambda *args: self.clients.append(args) or 73)
        c.stub(0xE0B81050, self.register)
        c.stub(0xE06F5C60, lambda *_: self.info)
        c.stub(0xE07B7CD0, lambda source, *_: TEMPORARY if source == 9 else 0)
        c.stub(0xE064E020, lambda *_: self.evf)
        for address, fn in {
            0xE0B85CF0: self.lookup, 0xE0B896E0: self.create_label,
            0xE0B85B30: self.get_prop, 0xE0B85A80: self.set_prop,
            0xE07706B0: self.measure, 0xE0B858D0: self.resize,
            0xE0B856A0: self.move, 0xE064DE10: self.show, 0xE0B85E60: self.repaint,
        }.items():
            c.stub(address, fn)
        # Native windows own the display transform, compositing and glyphs.
        for address in (0xE0B830B0, 0xE0B94850, 0xE0B94810, 0xE0B94180, 0xE0B93C90,
                        0xE0B93F40, 0xE0B940B0, 0xE0B8D3D0, 0xE0B8D3F0):
            c.stub(address, lambda *_, a=address: self.fail(f"Unexpected raw graphics API {a:#x}"))
        c.call(0x7B352C, 0, 0, 0, 0)  # actual temp_gui_complete registration
        self.assertEqual(c.read(0x7B4A40, 8), struct.pack("<Q", 0x620000))
        self.assertEqual(self.regions, [(334, 46, 44, 32, i) for i in (0, 1)])

    def mount(self, window):
        self.window, self.label = window, 0
        self.visible, self.text = False, None
        self.style, self.widths = {}, []
        self.x = self.y = self.w = self.h = None
        self.c.write(0x1054D8, struct.pack("<Q", window))
        if window > 3 and not window & 1:
            self.c.write(window, struct.pack("<QQ", 0xE2CC5B50, REGION))
            self.c.write(REGION, struct.pack("<QI", 0xE2CF69E8, 1))

    def widget(self, ptr, kind=14):
        # Wrapper and item layout used by burst/menu_settings.inc.
        self.c.write(ptr, struct.pack("<QQ", 0xE2CF5FB8, ptr + 0x100))
        self.c.write(ptr + 0x100, struct.pack("<I", kind))
        return ptr

    def arg(self, index):
        return self.c.u.reg_read(UC_ARM64_REG_X0 + index)

    def create_region(self, x, y, w, h):
        self.regions.append((x, y, w, h, self.arg(6)))
        self.assertLessEqual(len(self.regions), 2, "only the two original burst regions should exist")
        return 0x600000 + 0x100 * len(self.regions)

    def register(self, client, context, *_):
        self.client = client
        self.assertEqual(context, 0)
        return 0x620000

    def check_window(self, window):
        self.assertEqual(window, self.window)
        self.assertTrue(window > 3 and not window & 1, "use of a destroyed window")

    def lookup(self, window, item, *_):
        self.check_window(window)
        return {COUNT: SOURCE, LABEL: self.label}.get(item, 0)

    def check_label(self, window, item):
        self.check_window(window)
        self.assertEqual(item, LABEL, "native widgets must be left alone")
        self.assertIn(self.label, self.created, "attempted to modify a foreign or missing widget")

    def create_label(self, window, kind, x, y):
        self.check_window(window)
        self.assertEqual((kind, self.arg(6)), (14, LABEL))
        self.assertFalse(self.label, "occupied widget ID")
        if self.fail_create:
            return 3
        self.label = self.widget(0x700000 + len(self.created) * 0x1000)
        self.created.append(self.label)
        self.x, self.y, self.w, self.h = x, y, self.arg(4), self.arg(5)
        return self.label

    def get_prop(self, window, key, address, size):
        self.check_window(window)
        item = self.arg(4)
        if key == 1:
            visible = self.count_visible if item == COUNT else self.visible
            raw = None if visible is None else struct.pack("<I", visible)
        else:
            if item == COUNT:
                self.style_reads.append(key)
            raw = (STYLE if item == COUNT else self.style).get(key)
        if raw is None:
            return 0x19
        self.c.write(VALUE, raw)
        self.c.write(address, struct.pack("<Q", VALUE))
        self.c.write(size, struct.pack("<H", len(raw)))
        return 0

    def set_prop(self, window, key, address, size):
        self.check_label(window, self.arg(4))
        raw = self.c.read(address, size)
        if key == 11:
            if self.fail_caption:
                return 0x19
            self.assertRegex(raw, rb"^(?:100|[1-9]?[0-9])%\x00\Z")
            self.text = raw[:-1].decode("ascii")
        else:
            self.assertIn(key, STYLE)
            self.assertEqual(size, len(STYLE[key]))
            self.style[key] = raw
        return 0

    def measure(self, window, item, *_):
        self.check_label(window, item)
        self.assertIsNotNone(self.text)
        # Deliberately vary the width even for values of the same length.
        width = sum(8 if ch == "1" else 16 if ch == "%" else 13 for ch in self.text)
        self.widths.append(width)
        return width

    def resize(self, window, w, h, item):
        self.check_label(window, item)
        self.w, self.h = w, h

    def move(self, window, x, y, item):
        self.check_label(window, item)
        self.x, self.y = x, y

    def show(self, window, item, visible, _):
        self.check_label(window, item)
        self.visible = bool(visible)

    def repaint(self, window, *_):
        self.check_window(window)
        self.redraws += 1

    def assert_display(self, level):
        self.assertTrue(self.visible)
        self.assertEqual(self.text, f"{level}%")
        self.assertTrue(self.widths)
        self.assertGreaterEqual(self.w, self.widths[-1])
        self.assertEqual((self.x + self.w, self.y, self.h), (666, 28 if self.evf else 46, 32))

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

    def send(self, level=None, count=1, size=96, prop=REPORT, event=EVENT):
        packet = 0
        if level is not None:
            self.c.write(DATA, struct.pack("<IB91x", count, level))
            self.c.write(MESSAGE, struct.pack("<IIQII", prop, 0, DATA, 0, size))
            packet = MESSAGE
        before = self.redraws
        self.assertEqual(self.c.call(self.client, 0, event, 9, packet, 0), 73)
        self.assertEqual(self.clients[-1], (0, event, 9, packet))
        return self.redraws - before

    def test_visibility_and_report_validation(self):
        self.assertEqual(self.send(98, event=0x800), 0)
        self.assertEqual(self.send(2, prop=0x80030004), 0)
        self.assertEqual(self.send(0, count=0), 0)
        self.assertEqual(self.send(33, size=4), 0)
        self.assertEqual(self.send(101), 0)
        self.assertEqual(self.send(0), 1)
        self.assert_display(0)
        self.assertEqual(self.send(0), 0)
        self.assertEqual(self.send(54), 1)
        self.assertEqual(self.send(50, count=2), 1)
        self.assertFalse(self.visible)
        self.assertEqual(self.send(100), 1)
        self.assertEqual(self.send(255), 1)
        self.assertFalse(self.visible)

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
        self.assertEqual(self.send(), 0)
        self.cache_bytes = 96
        self.c.call("battery_tick", 10300)
        self.assertEqual(self.send(), 1)
        self.assert_display(83)
        self.assertEqual(self.reads, [REPORT, REPORT])
        self.assertEqual(self.requests, [])
        self.info = 0
        self.assertEqual(self.send(), 1)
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
        self.assertEqual(self.send(), 1)
        self.assert_display(83)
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
        self.assertEqual(self.send(90), 1)
        self.now += 110000000
        self.assertEqual(self.send(90), 0)
        self.now += 110000000
        self.assertEqual(self.send(), 0)
        self.now += 10000000
        self.assertEqual(self.send(), 1)
        self.assertEqual(self.send(89), 1)

    def test_native_text_and_right_alignment(self):
        widths = set()
        for level in range(101):
            with self.subTest(level=level):
                self.assertEqual(self.send(level), 1)
                self.assert_display(level)
                widths.add(self.w)
                self.assertEqual(self.send(level), 0)
        self.assertGreater(len(widths), 1)
        self.assertEqual(len(self.created), 1)
        for key in (0x300, 0x400, 0xE00, 0x1500):
            self.assertIn(key, self.style_reads)
            self.assertEqual(self.style.get(key), STYLE[key])

    def test_non_text_counter_uses_native_defaults(self):
        self.widget(SOURCE, kind=1)
        self.assertEqual(self.send(42), 1)
        self.assert_display(42)
        self.assertFalse(self.style_reads)
        self.assertEqual(self.style[0xE00], struct.pack("<I", 1))
        self.assertEqual(self.style[0x800], STYLE[0x800])

    def test_caption_error_does_not_leave_stale_charge(self):
        self.send(100)
        self.fail_caption = True
        self.assertEqual(self.send(99), 1)
        self.assertFalse(self.visible)
        self.assertEqual(self.send(), 0)
        self.fail_caption = False
        self.assertEqual(self.send(), 1)
        self.assert_display(99)
        self.assertEqual(len(self.created), 1)

    def test_viewfinder_and_rear_use_window_coordinates(self):
        self.assertEqual(self.send(83), 1)
        self.assert_display(83)
        for self.evf in (1, 0):
            self.assertEqual(self.send(), 1)
            self.assert_display(83)
            self.assertEqual(self.send(83), 0)
        self.assertEqual(len(self.created), 1)

    def test_info_temporary_overlay_and_top_row(self):
        self.send(76)
        self.info = 0
        self.assertEqual(self.send(), 1)
        self.assertFalse(self.visible)
        self.c.write(TEMPORARY, struct.pack("<I", 1))
        self.assertEqual(self.send(), 1)
        self.assert_display(76)
        self.count_visible = 0
        self.assertEqual(self.send(), 1)
        self.assertFalse(self.visible)
        self.assertEqual(self.send(75), 0)
        self.count_visible = 1
        self.assertEqual(self.send(), 1)
        self.assert_display(75)
        self.c.write(TEMPORARY, bytes(4))
        self.send()
        self.assertFalse(self.visible)
        self.info = 1
        self.count_visible = None  # field unavailable on another layout
        self.send()
        self.assert_display(75)

    def test_menu_and_inactive_region(self):
        self.send(81)
        for menu in (0x26A530, 0x26A600, 0x26B7C0):
            self.c.write(menu, struct.pack("<Q", WINDOW + 0x1000))
            self.send()
            self.assertFalse(self.visible)
            self.c.write(menu, bytes(8))
            self.send()
            self.assert_display(81)
        self.c.write(REGION + 8, bytes(4))
        self.send()
        self.assertFalse(self.visible)
        self.c.write(REGION + 8, struct.pack("<I", 1))
        self.send()
        self.assert_display(81)

    def test_native_visibility_reset_and_item_rebuild(self):
        self.send(63)
        self.visible = False
        self.assertEqual(self.send(), 1)
        self.assert_display(63)
        self.info = 0
        self.send()
        self.visible = True
        self.assertEqual(self.send(), 1)
        self.assertFalse(self.visible)
        self.info = 1
        self.label = 0
        self.assertEqual(self.send(), 1)
        self.assert_display(63)
        self.assertEqual(len(self.created), 2)

    def test_detached_region_does_not_receive_gui_calls(self):
        self.send(37)
        self.c.write(WINDOW + 8, struct.pack("<Q", 17))
        self.assertEqual(self.send(36), 0)
        self.assertEqual(self.text, "37%")
        self.c.write(WINDOW + 8, struct.pack("<Q", REGION))
        self.assertEqual(self.send(), 1)
        self.assert_display(36)
        self.assertEqual(len(self.created), 1)

    def test_window_destruction_and_recreation(self):
        self.send(80)
        self.assert_display(80)
        # Destruction can be followed by a different or recycled window address.
        for window in (WINDOW + 0x1000, WINDOW + 0x1000):
            previous = self.label
            self.mount(17)
            self.assertEqual(self.send(), 0)
            self.mount(window)
            self.assertEqual(self.send(), 1)
            self.assertNotEqual(previous, self.label)
            self.assert_display(80)
        self.assertEqual(len(self.created), 3)

    def test_occupied_id_is_not_adopted(self):
        self.label = self.widget(0x6B0000)
        self.assertEqual(self.send(53), 0)
        self.assertEqual(self.send(51), 0)
        self.assertFalse(self.created)
        self.assertIsNone(self.text)

    def test_allocation_failure_preserves_original_client(self):
        self.fail_create = True
        self.assertEqual(self.send(53), 0)
        self.assertEqual(self.send(51), 0)
        self.assertFalse(self.created)
        self.assertFalse(self.visible)
        self.fail_create = False
        self.mount(WINDOW + 0x1000)
        self.send(49)
        self.assert_display(49)


if __name__ == "__main__":
    if len(sys.argv) > 1 and not sys.argv[1].startswith("-"):
        OUT = Path(sys.argv.pop(1))
    unittest.main()
