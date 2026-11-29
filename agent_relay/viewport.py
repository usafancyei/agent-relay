"""Compact a long drawing stream to the visible terminal cells on reattachment."""

import re
import unicodedata
from collections import deque
from functools import lru_cache
from itertools import groupby, repeat


TOKENS = re.compile(rb"[^\x00-\x1f]+|\x1b\[\??[0-9;:]*[@-~]|\x1b\([B0]|\x1b.|.", re.DOTALL)
RESET = b"\x1b[0m"
DEFAULT = (b"", b"\x1b(B")
BLANK = (" ", DEFAULT)
HOME_CLEAR = re.compile(rb"(?:\x1b\[(?:1;1)?H\x1b\[[02]?J|\x1b\[2J\x1b\[(?:1;1)?H)")
SGR = re.compile(rb"\x1b\[[0-9;:]*m")
BACKGROUND = re.compile(rb"\x1b\[(?:[0-9;:]*[;:])?(?:4[0-8]|10[0-7]|7)(?:[;:][0-9;:]*)?m")
NON_LINEAR = re.compile(rb"\x1b(?!\[[0-9;:]*m|\[\?7[hl]|\([B0])")
SAVED_STATE = re.compile(rb"\x1b(?:[78]|\[[0-9;]+r|\[[0-9;]*[sub])")
POSITIONED = re.compile(rb"\x1b\[([0-9]{1,5});([0-9]{1,5})H((?:\x1b\[[0-9;:]*m)*)([^\x00-\x1f]+)((?:\x1b\[[0-9;:]*m)*)")
ASCII_FOOTPRINT = bytes.maketrans(bytes(range(32, 127)), b"x" * 95)


class UnsupportedDrawing(ValueError):
    """Use the original drawing when it depends on terminal-specific behavior."""


def position(y, x):
    return f"\x1b[{y + 1};{x + 1}H".encode()


def recent_stream(data, height):
    """Discard self-contained old frames or scrolled lines, preserving native glyph widths."""
    start = 0
    if b"J" in data:
        for match in HOME_CLEAR.finditer(data):
            start = match.start()
        if start and SAVED_STATE.search(data):
            start = 0
    if (not start and data.count(b"\r\n") >= height
            and not NON_LINEAR.search(data) and not BACKGROUND.search(data)):
        start = len(data.rsplit(b"\r\n", height)[0]) + 2
    if not start:
        return data
    # A clear or a line break does not reset color or the selected character set.
    last_reset = max(data.rfind(RESET, 0, start), data.rfind(b"\x1b[m", 0, start), 0)
    style = b"".join(SGR.findall(data, last_reset, start))
    if data.rfind(b"\x1b(0", 0, start) > data.rfind(b"\x1b(B", 0, start):
        style += b"\x1b(0"
    wrap = data.rfind(b"\x1b[?7", 0, start)
    if wrap >= 0:
        style += data[wrap:wrap + 5]
    return style + data[start:]


@lru_cache(maxsize=1024)
def cell_widths(ch):
    if unicodedata.category(ch)[0] in "MC" or 0x1f000 <= ord(ch) <= 0x1faff:
        raise UnsupportedDrawing
    width = unicodedata.east_asian_width(ch)
    if width == "A":
        return 1, 2
    cells = 2 if width in ("W", "F") else 1
    return cells, cells


def glyph_columns(raw):
    columns = []
    for ch in raw.decode():
        lo, hi = cell_widths(ch)
        if lo != hi:
            raise UnsupportedDrawing
        columns.append(ch)
        if hi == 2:
            columns.append("")
    return tuple(columns)


def run_widths(footprint):
    if footprint.isascii():
        return len(footprint), len(footprint)
    minimum = maximum = 0
    for ch in footprint.decode():
        lo, hi = cell_widths(ch)
        minimum += lo
        maximum += hi
    return minimum, maximum


def prune_overwritten(data, height, width):
    """Remove absolute-position writes hidden at either ambiguous character width."""
    covered = {}
    widths = lru_cache(maxsize=128)(run_widths)
    kept = []
    next_start = end = len(data)
    for match in reversed(list(POSITIONED.finditer(data))):
        if match.end() != next_start:
            covered.clear()  # A scroll, cursor save or other intervening operation.
        next_start = match.start()
        y, x = int(match[1]) - 1, int(match[2]) - 1
        shape = match[4].translate(ASCII_FOOTPRINT)
        try:
            minimum, maximum = widths(shape)
        except ValueError:
            covered.clear()
            continue
        if not (0 <= y < height and 0 <= x and x + maximum <= width):
            covered.clear()  # A wrap could scroll the whole viewport.
            continue
        # A write can erase the other half of a neighboring wide glyph. Both
        # neighbors must also be covered before dropping the physical write.
        left, right = max(0, x - 1), min(width, x + maximum + 1)
        required = ((1 << (right - left)) - 1) << left
        row, last = covered.get(y, (0, None))
        footprint = (x, shape)
        if row & required == required or last == footprint:
            kept.extend((data[match.end():end], match[3] + match[5]))
            end = match.start()
        else:
            covered[y] = (row | (((1 << minimum) - 1) << x), footprint)
    if not kept:
        return data
    kept.append(data[:end])
    return b"".join(reversed(kept))


class Viewport:
    def __init__(self, height, width):
        self.height, self.width = height, width
        self.rows = deque([[] for _ in range(height)])
        self.y = self.x = 0
        self.style = DEFAULT
        self.wrap = None  # Default is enabled. Restore explicit mode changes.
        self.short_runs = lru_cache(maxsize=128)(glyph_columns)

    def newline(self):
        if self.y == self.height - 1:
            if BACKGROUND.search(self.style[0]):
                raise UnsupportedDrawing
            self.rows.popleft()
            self.rows.append([])
        else:
            self.y += 1

    def put(self, cells):
        row = self.rows[self.y]
        # A write into half of an existing wide glyph is terminal-dependent.
        end = self.x + len(cells)
        if any(i < len(row) and not row[i][0] for i in (self.x, end)):
            raise UnsupportedDrawing
        if self.x > len(row):
            row.extend([BLANK] * (self.x - len(row)))
        row[self.x:end] = cells
        self.x = end

    def text(self, raw):
        # Copy ASCII runs by row. Bulk logs should not need Python work per cell.
        if raw.isascii():
            text = raw.decode("ascii")
            if self.wrap is False:
                room = self.width - self.x
                if len(text) > room:
                    text = text[:room - 1] + text[-1]
                self.put(list(zip(text, [self.style] * len(text))))
                self.x = min(self.x, self.width - 1)
                return
            start = 0
            while start < len(text):
                if self.x == self.width:
                    self.x = 0
                    self.newline()
                end = min(len(text), start + self.width - self.x)
                self.put(list(zip(text[start:end], [self.style] * (end - start))))
                start = end
            return
        # UTF-8 byte length bounds the cell count. These runs fit without a
        # wrap, so update the row once, including mixed Chinese and ASCII text.
        if len(raw) <= min(192, self.width - self.x):
            self.put(list(zip(self.short_runs(raw), repeat(self.style))))
            if self.wrap is False:
                self.x = min(self.x, self.width - 1)
            return
        for ch in raw.decode("utf-8"):
            # Emoji clusters, combining sequences and ambiguous-width glyphs
            # can occupy different cells on the SSH client. Preserve their bytes.
            lo, hi = cell_widths(ch)
            if lo != hi:
                raise UnsupportedDrawing
            cells = [(ch, self.style)]
            if hi == 2:
                if self.width == 1 or self.x == self.width - 1:
                    raise UnsupportedDrawing
                cells.append(("", self.style))
            if self.x + len(cells) > self.width:
                self.x = 0
                self.newline()
            self.put(cells)
            if self.wrap is False:
                self.x = min(self.x, self.width - 1)

    def erase(self, start, end):
        row = self.rows[self.y]
        if self.style != DEFAULT or any(i < len(row) and not row[i][0] for i in (start, end)):
            raise UnsupportedDrawing
        if end >= len(row):
            del row[start:]
        else:
            row[start:end] = [BLANK] * (end - start)

    def apply(self, token):
        if token[0] >= 32:
            self.text(token)
            return
        if token in (b"\x1b[?7l", b"\x1b[?7h"):
            self.wrap = token.endswith(b"h")
            self.x = min(self.x, self.width - 1)
            return
        if token.startswith(b"\x1b("):
            self.style = (self.style[0], token)
            return
        if token.endswith(b"m") and token.startswith(b"\x1b["):
            sgr = self.style[0] + token
            if token in (b"\x1b[m", RESET):
                sgr = b""
            elif len(sgr) > 256:
                raise UnsupportedDrawing
            self.style = (sgr, self.style[1])
            return
        # A column just beyond the edge represents VT's pending autowrap.
        self.x = min(self.x, self.width - 1)
        if token == b"\n":
            self.newline()
        elif token == b"\r":
            self.x = 0
        elif token == b"\b":
            self.x = max(0, self.x - 1)
        elif token == b"\t":
            self.x = min(self.width - 1, (self.x // 8 + 1) * 8)
        elif token.startswith(b"\x1b["):
            params = [int(n or b"0") for n in token[2:-1].split(b";")]
            n, op = params[0], token[-1:]
            step = n or 1
            if op in (b"H", b"f") and len(params) <= 2:
                self.y = min(self.height, step) - 1
                self.x = min(self.width, (params[1] or 1) if len(params) == 2 else 1) - 1
            elif len(params) != 1:
                raise UnsupportedDrawing
            elif op in (b"A", b"F"):
                self.y = max(0, self.y - step)
                if op == b"F":
                    self.x = 0
            elif op in (b"B", b"E"):
                self.y = min(self.height - 1, self.y + step)
                if op == b"E":
                    self.x = 0
            elif op == b"C":
                self.x = min(self.width - 1, self.x + step)
            elif op == b"D":
                self.x = max(0, self.x - step)
            elif op in (b"G", b"`"):
                self.x = min(self.width, step) - 1
            elif op == b"d":
                self.y = min(self.height, step) - 1
            elif op == b"K" and n in (0, 1, 2):
                self.erase(self.x if n == 0 else 0, self.x + 1 if n == 1 else self.width)
            elif op == b"J" and n in (0, 1, 2) and self.style == DEFAULT:
                if n == 2:
                    self.rows = deque([[] for _ in range(self.height)])
                elif n == 0:
                    self.erase(self.x, self.width)
                    for y in range(self.y + 1, self.height):
                        self.rows[y] = []
                else:
                    self.erase(0, self.x + 1)
                    for y in range(self.y):
                        self.rows[y] = []
            elif op == b"r" and not n:
                self.x = self.y = 0
            else:
                raise UnsupportedDrawing
        else:
            raise UnsupportedDrawing

    def render(self):
        frame = bytearray()
        if self.wrap is not None:
            frame.extend(b"\x1b[?7h" if self.wrap else b"\x1b[?7l")
        style = DEFAULT

        def rendition(value):
            nonlocal style
            if style[0] != value[0]:
                frame.extend(RESET + value[0])
            if style[1] != value[1]:
                frame.extend(value[1])
            style = value

        for y, row in enumerate(self.rows):
            if row:
                frame.extend(position(y, 0))
                for value, group in groupby(row, key=lambda cell: cell[1]):
                    rendition(value)
                    frame.extend("".join(ch for ch, _ in group).encode())
        if self.x == self.width:
            # Positioning the cursor alone would lose a pending wrap.
            row = self.rows[self.y]
            x = self.width - 1 if row[-1][0] else self.width - 2
            frame.extend(position(self.y, x))
            rendition(row[x][1])
            frame.extend(row[x][0].encode())
        else:
            frame.extend(position(self.y, self.x))
        rendition(self.style)
        return bytes(frame)


def compact_frame(data, size):
    height, width = size
    if not (0 < height and 0 < width and height * width <= 100_000):
        return data
    data = recent_stream(data, height)
    if len(data) <= height * width and data.count(b"\n") < height:
        return data
    if not data.isascii() and b"H" in data:
        data = prune_overwritten(data, height, width)
    viewport = Viewport(height, width)
    try:
        for match in TOKENS.finditer(data):
            viewport.apply(match[0])
    except ValueError:
        return data
    frame = viewport.render()
    return frame if len(frame) < len(data) else data
