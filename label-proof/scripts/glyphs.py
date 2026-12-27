"""Resolve installed fonts and compose mixed-script runs on common baselines."""
import sys
sys.dont_write_bytecode = True

import importlib.util
import os
import struct
from functools import lru_cache
from pathlib import Path

try:
    from fontTools.ttLib import TTFont, TTLibError
except ImportError:
    TTFont = None


@lru_cache(maxsize=1)
def font_dirs():
    roots = [Path("/usr/share/fonts"), Path("/usr/local/share/fonts"),
             Path("/Library/Fonts"), Path("/System/Library/Fonts")]
    if os.name == "nt":
        roots = [Path(os.environ.get("WINDIR", "C:/Windows"))/"Fonts"]
    # Some minimal Python installations ship DejaVu only as plotting data.
    try:
        module = importlib.util.find_spec("matplotlib")
    except (ValueError, ImportError):
        module = None
    if module and module.origin:
        roots.append(Path(module.origin).parent/"mpl-data"/"fonts"/"ttf")
    return [root.resolve() for root in roots if root.is_dir()]


@lru_cache(maxsize=32)
def installed(name):
    """Only look up font files. Never search arbitrary filesystem locations."""
    path = Path(name)
    if path.suffix.lower() not in (".ttf", ".ttc", ".otf", ".otc"):
        return None
    for root in font_dirs():
        if path.is_absolute():
            if root in path.resolve().parents and path.is_file():
                return path
        elif name == path.name and not any(c in name for c in "*?[]"):
            match = next((p for p in root.rglob(name)
                          if p.is_file() and root in p.resolve().parents), None)
            if match:
                return match
    return None


def sfnt_coverage(path, index):
    """Read Unicode subtables from an SFNT face, including faces in a TTC."""
    with open(path, "rb") as data:
        def read_at(offset, fmt):
            data.seek(offset)
            return struct.unpack(fmt, data.read(struct.calcsize(fmt)))

        face = 0
        if data.read(4) == b"ttcf":
            if not 0 <= index < read_at(8, ">I")[0]:
                return None
            face, = read_at(12+4*index, ">I")
        elif index:
            return None
        for n in range(read_at(face+4, ">H")[0]):
            tag, offset, length = read_at(face+12+n*16, ">4s4xII")
            if tag == b"cmap":
                if length > 32*1024*1024:
                    return None
                data.seek(offset)
                table = data.read(length)
                break
        else:
            return None
    count, = struct.unpack_from(">H", table, 2)
    records = (struct.unpack_from(">HHI", table, 4+i*8) for i in range(count))
    candidates = [(platform, encoding, offset) for platform, encoding, offset in records
                  if platform == 0 or (platform == 3 and encoding in (1, 10))]
    # Prefer the full Unicode map when the same face also has a BMP-only table.
    for _, _, offset in sorted(candidates, key=lambda r: (r[1] == 10, r[1]), reverse=True):
        fmt, = struct.unpack_from(">H", table, offset)
        result = set()
        if fmt in (12, 13):
            groups, = struct.unpack_from(">I", table, offset+12)
            previous = -1
            for n in range(groups):
                lo, hi, glyph = struct.unpack_from(">III", table, offset+16+12*n)
                if not previous < lo <= hi <= 0x10ffff:
                    return None
                previous = hi
                if glyph or fmt == 12:
                    result.update(range(lo + (glyph == 0), hi+1))
        elif fmt == 4:
            length, _, doubled = struct.unpack_from(">HHH", table, offset+2)
            view = memoryview(table)[offset:offset+length]
            previous = -1
            for n in range(doubled//2):
                pos = 14 + 2*n
                hi, = struct.unpack_from(">H", view, pos)
                lo, = struct.unpack_from(">H", view, pos+2+doubled)
                if not previous < lo <= hi:
                    return None
                previous = hi
                delta, = struct.unpack_from(">h", view, pos+2+2*doubled)
                address = pos+2+3*doubled
                jump, = struct.unpack_from(">H", view, address)
                for code in range(lo, hi+1):
                    glyph = code
                    if jump:
                        glyph, = struct.unpack_from(">H", view, address+jump+2*(code-lo))
                        if not glyph:
                            continue
                    if (glyph+delta) & 0xffff:
                        result.add(code)
        if result:
            return frozenset(result)
    return None


@lru_cache(maxsize=16)
def cmap(path, index, mtime_ns, size):
    """Cache by file identity and face. Probe FreeType only for unsupported tables."""
    if TTFont is not None:
        try:
            with TTFont(path, fontNumber=index, lazy=True) as face:
                mapping = face.getBestCmap()
                if mapping:
                    return frozenset(code for code, name in mapping.items() if name != ".notdef")
        except (OSError, TTLibError, ValueError, KeyError, IndexError, struct.error):
            pass
    try:
        return sfnt_coverage(path, index)
    except (OSError, ValueError, struct.error):
        return None


def coverage(font):
    path = getattr(font, "path", None)
    if isinstance(path, (str, Path)):
        try:
            info = Path(path).stat()
            return cmap(str(path), getattr(font, "index", 0), info.st_mtime_ns, info.st_size)
        except OSError:
            pass
    return None


def supports(font, codes, char):
    if codes is not None:
        return ord(char) in codes
    if char == " ":
        return True
    try:
        ink = font.getmask(char)
        missing = font.getmask(chr(0x10ffff))
        return bool(ink.getbbox() and (ink.size != missing.size or bytes(ink) != bytes(missing)))
    except (UnicodeError, OSError, ValueError):
        return False


def plan_runs(text, faces):
    """Pick a face for each code point, keeping kerning within adjacent runs."""
    loaded, choices, lines = [], {}, [[]]
    for char in text:
        if char == "\n":
            lines.append([])
            continue
        if char not in choices:
            index = 0
            while True:
                if index == len(loaded):
                    try:
                        font, family = next(faces)
                    except StopIteration:
                        raise ValueError(f"No approved font covers {char!r} (U+{ord(char):04X})") from None
                    loaded.append((font, family, coverage(font)))
                font, family, codes = loaded[index]
                if supports(font, codes, char):
                    choices[char] = index
                    break
                index += 1
        index = choices[char]
        runs = lines[-1]
        if runs and runs[-1][0] == index:
            runs[-1][1] += char
        else:
            runs.append([index, char])
    return lines, loaded


def layout(text, faces, size, align):
    """Return ink bounds and baseline coordinates relative to the ink origin."""
    lines, loaded = plan_runs(text, faces)
    shaped = []
    for runs in lines:
        if not runs:
            raise ValueError("Empty line in the lettering plan")
        advance, spans, bounds = 0, [], []
        for index, chunk in runs:
            font, family, _ = loaded[index]
            x = round(advance)
            l, t, r, b = font.getbbox(chunk, anchor="ls")
            bounds.append((x+l, t, x+r, b))
            spans.append((x, chunk, font, family))
            advance += font.getlength(chunk)
        left, top = min(b[0] for b in bounds), min(b[1] for b in bounds)
        right, bottom = max(b[2] for b in bounds), max(b[3] for b in bounds)
        shaped.append((left, top, right-left, bottom-top, spans))
    width, height, output = max(line[2] for line in shaped), 0, []
    for left, top, length, extent, spans in shaped:
        if output:
            height += max(1, round(size * .18))
        offset = {"left":0, "center":(width-length)//2, "right":width-length}[align]
        for x, chunk, font, family in spans:
            output.append((x-left+offset, height-top, chunk, font, family))
        height += extent
    return width, height, output
