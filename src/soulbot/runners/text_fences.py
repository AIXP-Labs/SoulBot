"""Incremental Host text-fence observation, with no failed suffix rescans."""
from __future__ import annotations

from dataclasses import dataclass
import re


FENCE_KINDS = ('report', 'message', 'explain', 'answer', 'gate')
_PREFIX = re.compile(r':::(?P<kind>' + '|'.join(FENCE_KINDS) + r')[ \t]+')
_MARKER_WIDTH = 4 + max(map(len, FENCE_KINDS))


@dataclass(frozen=True)
class TextFence:
    kind: str
    node: str
    start: int
    body_start: int
    body_end: int = 0
    end: int = 0


class TextFenceScanner:
    """Scan appended text once; retain offsets instead of an unfinished line.

    A header can occur anywhere on a line. Its node must be the final token,
    so one reverse token scan and one fixed-prefix scan settle that line.
    An unterminated line is only checked for its bounded closer prefix until
    its newline arrives. Thus long nodes and one-character chunks stay linear.
    """

    def __init__(self):
        self.cursor = 0
        self.line_start = 0
        self.active: TextFence | None = None
        self.last_opener: TextFence | None = None
        self.last_marker = -1
        self.scanned_chars = 0

    def _header(self, text: str, newline: int) -> TextFence | None:
        start = self.line_start
        line = text[start:newline]
        self.scanned_chars += len(line)
        if line.endswith('\r'):
            line = line[:-1]
        end = len(line.rstrip(' \t'))
        token = end
        while token and not line[token - 1].isspace():
            token -= 1
        if token == end:
            return None
        for match in _PREFIX.finditer(line, 0, token):
            if match.end() == token:
                return TextFence(match['kind'], line[token:end], start + match.start(), newline + 1)
        return None

    def _marker(self, text: str, end: int, opener: TextFence | None,
                completed: list[TextFence], *, settled: bool = False) -> None:
        start = self.line_start
        prefix = text[start:min(end, start + _MARKER_WIDTH)]
        self.scanned_chars += len(prefix)
        if start == 0 or not prefix.startswith(':::'):
            return
        self.last_marker = start
        active = self.active
        newline = start - 1
        if active is None or newline < active.body_start:
            return
        ordinary_close = not _PREFIX.match(prefix)
        next_opener = opener is not None and opener.start == start
        if not ordinary_close and not next_opener:
            return
        body_end = newline - int(newline > 0 and text[newline - 1] == '\r')
        completed.append(TextFence(active.kind, active.node, active.start, active.body_start,
            body_end, start + 3 if ordinary_close else body_end))
        # A streamed `:::` may later become a known but malformed header.
        # Report its currently valid closure once to the caller, while keeping
        # the pending opener until the line is settled, as a full rescan did.
        if settled:
            self.active = None

    def feed(self, text: str, end: int | None = None) -> list[TextFence]:
        end = len(text) if end is None else end
        completed: list[TextFence] = []
        while self.cursor < end:
            newline = text.find('\n', self.cursor, end)
            stop = end if newline < 0 else newline + 1
            self.scanned_chars += stop - self.cursor
            self.cursor = stop
            if newline < 0:
                break
            opener = self._header(text, newline)
            self._marker(text, newline, opener, completed, settled=True)
            if opener is not None:
                self.last_opener = opener
                if self.active is None:
                    self.active = opener
            self.line_start = stop
        self._marker(text, end, None, completed)
        return completed


def strip_text_fences(text: str) -> str:
    scanner = TextFenceScanner()
    fences = scanner.feed(text)
    if not fences:
        return text
    pieces, start = [], 0
    for fence in fences:
        pieces.append(text[start:fence.start])
        start = fence.end
    pieces.append(text[start:])
    return ''.join(pieces)
