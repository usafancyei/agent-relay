import random
import re
import unittest
from unittest.mock import patch

from agent_relay.screen import Screen, frame_bytes
from agent_relay.viewport import compact_frame


class ViewportTests(unittest.TestCase):
    def test_recent_lines_preserve_unicode_and_active_rendition(self):
        lines = [f"第 {i} 行 👩‍💻".encode() for i in range(100)]
        data = b"\x1b[33m" + b"\r\n".join(lines)
        self.assertEqual(compact_frame(data, (4, 80)), b"\x1b[33m" + b"\r\n".join(lines[-4:]))

    def test_latest_full_redraw_on_both_screens_and_cache_refresh(self):
        screen = Screen()
        screen.observe(b"old-primary\x1b[H\x1b[2Jprimary\x1b[?1049h")
        screen.observe(b"old-alt\x1b[2J\x1b[Hdraft\x1b[3;4H\x1b[6n")
        with patch("agent_relay.screen.compact_frame", wraps=compact_frame) as compact:
            frame = screen.restore((24, 80))
            self.assertNotIn(b"old-", frame)
            self.assertIn(b"primary", frame)
            self.assertIn(b"draft\x1b[3;4H", frame)
            self.assertNotIn(b"\x1b[6n", frame)
            self.assertEqual(screen.restore((24, 80)), frame)
            self.assertEqual(compact.call_count, 2)
            screen.observe(b"new")
            self.assertIn(b"new", screen.restore((24, 80)))
            self.assertEqual(compact.call_count, 3)
            self.assertIn(b"old-primary", screen.restore())
            self.assertIn(b"old-alt", screen.restore())
            screen.restore((30, 90))
            self.assertEqual(compact.call_count, 5)
            screen.observe(b"\x1b[?1049l\x1b[?1049hfresh")
            self.assertNotIn(b"draft", screen.restore((24, 80)))

    def test_overwrites_keep_cells_style_and_edit_position(self):
        old = b"obsolete" * 100
        data = old + b"\x1b[2J\x1b[1;1H" + b"\rprogress" * 100
        data += b"\r\x1b[K\x1b[31m" + "草稿xyz".encode() + b"\x1b[0m\x1b[2D"
        frame = compact_frame(data, (3, 10))
        self.assertLess(len(frame), 100)
        self.assertIn(b"\x1b[31m" + "草稿xyz".encode(), frame)
        self.assertNotIn(b"progress", frame)
        self.assertIn(b"\x1b[1;6H", frame)

    def test_long_wrapped_output_and_pending_wrap(self):
        data = b"a" * 1000 + b"12345678"
        frame = compact_frame(data, (2, 8))
        self.assertLess(len(frame), 64)
        self.assertIn(b"\x1b[2;1H12345678", frame)
        self.assertTrue(frame.endswith(b"\x1b[2;8H8"))

    def test_cursor_save_and_partial_wide_overwrite_use_native_replay(self):
        data = b"\x1b7" + b"X" * 100 + b"\x1b[2J\x1b[H\x1b8draft"
        self.assertEqual(compact_frame(data, (2, 8)), data)
        data = b"x" * 100 + b"\r" + "中".encode() + b"\x1b[2G!"
        self.assertEqual(compact_frame(data, (2, 8)), data)

    def test_split_utf8_is_resumed_after_the_frame_and_queries(self):
        for cut in (1, 2):
            glyph = "中".encode()
            screen = Screen()
            screen.observe(b"ready\x1b[6n" + glyph[:cut], lambda _: None)
            self.assertTrue(screen.restore((2, 8)).endswith(b"ready"))
            self.assertEqual(screen.queries, b"\x1b[6n")
            self.assertEqual(screen.pending, glyph[:cut])
            screen.observe(glyph[cut:])
            self.assertTrue(screen.restore((2, 8)).endswith(b"ready" + glyph))
            self.assertFalse(screen.pending)

    def test_wrap_disabled_compacts_and_survives_alternate_buffer_entry(self):
        screen = Screen()
        screen.observe(b"\x1b[?7l" + b"1234567890" * 20 + b"\x1b[?1049h" + b"abcdef" * 30)
        for frame, expected in ((screen.restore((2, 8)), b"12345670"),
                                (screen.replay((2, 8)), b"abcdefaf")):
            self.assertIn(b"\x1b[?7l\x1b[1;1H" + expected + b"\x1b[1;8H", frame)
            self.assertLess(len(frame), 160)
        screen.observe(b"\r\nold\r\nrecent\r\ndraft")
        self.assertEqual(screen.replay((2, 8)), b"\x1b[?7lrecent\r\ndraft")

    def test_reenable_wrap_at_margin_and_continue_on_next_row(self):
        data = b"\x1b[?7l" + b"123456" * 40 + b"\x1b[?7hXY"
        frame = compact_frame(data, (2, 4))
        self.assertIn(b"\x1b[?7h\x1b[1;1H123X\x1b[2;1HY", frame)
        self.assertTrue(frame.endswith(b"\x1b[2;2H"))

    def test_truncation_and_subsequent_clear_keep_disabled_wrap(self):
        with patch("agent_relay.screen.LIMIT", 64):
            screen = Screen()
            screen.observe(b"\x1b[?1049h\x1b[?7l" + b"x" * 90)
            self.assertTrue(screen.history.startswith(b"\x1b[?7l"))
            screen.observe(b"\x1b[2J\x1b[Hnew")
            self.assertTrue(screen.replay().startswith(b"\x1b[?7l"))

    def test_frame_sanitization_keeps_printable_utf8_and_removes_c1(self):
        self.assertEqual(frame_bytes("中文\u009b©".encode() + b"\xff"), "中文©�".encode())

    def test_positioned_updates_preserve_both_client_glyph_widths(self):
        rng = random.Random(1)
        data = "".join(f"\x1b[{rng.randrange(1, 13)};{rng.randrange(1, 60)}H"
                       f"{rng.choice('•─…')} item{rng.randrange(1000)}" for _ in range(6000)).encode()
        frame = compact_frame(data, (12, 80))
        self.assertLess(len(frame), len(data) // 4)

        def display(stream, ambiguous_width):
            rows = [[" "] * 80 for _ in range(12)]
            for y, x, run in re.findall(r"\x1b\[(\d+);(\d+)H([^\x1b]+)", stream.decode()):
                row = rows[int(y) - 1]
                col = int(x) - 1
                for char in run:
                    width = 1 if char.isascii() else ambiguous_width
                    if row[col] == "":
                        row[col - 1] = " "
                    if col + width < 80 and row[col + width] == "":
                        row[col + width] = " "
                    row[col:col + width] = [char] if width == 1 else [char, ""]
                    col += width
            return rows, y, col

        for width in (1, 2):
            self.assertEqual(display(frame, width), display(data, width))

    def test_pruning_keeps_color_changes_and_stops_at_scrolls_and_wraps(self):
        paint = b"\x1b[2;2H"
        bullet = "•".encode()
        old = paint + b"\x1b[31m" + bullet + b"old"
        new = paint + bullet + b"new"
        for barrier in (b"\n", b"\x1b[3;8H" + bullet, b"\x1b[2;3H" + "🙂".encode()):
            frame = compact_frame(old + barrier + new * 30, (3, 8))
            self.assertIn(old + barrier, frame)
        frame = compact_frame(old + new * 30, (3, 8))
        self.assertEqual(frame, b"\x1b[31m" + new)
