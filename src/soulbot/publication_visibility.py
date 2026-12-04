"""Locate publicly rendered references without changing any original text.

Mirrors the outer-ref contract of Web splitEngineBlocks. Report, thinking and
rendered Engine block bodies are opaque; Markdown code/HTML retain the existing
Web compatibility behavior. tests/fixtures/engine_publication_visibility.json
is exercised by both implementations. Positions are original Unicode offsets.
"""
from __future__ import annotations

import re

_REF = re.compile(r'⟦engine:(\d{1,9})/([^⟧]{1,260})⟧')
_FILE = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.\-]{0,200}\.txt')
_REPORT = re.compile(r':::(report|message|explain|answer|gate)[ \t]+(\S+)[ \t]*')
_INLINE = re.compile(r':::(?:report|message|explain|answer|gate)[ \t]+\S+')
_SUB = re.compile(r'^┈┈┈ \[(?:sub \d+|\d+(?:[./]\d+)+)\]')
_AXIOM = 'Align Axiom 0: Human Sovereignty and Wellbeing'


def _trim(text, start):
    return text.strip(), start + len(text) - len(text.lstrip())


def _lines(text):
    rows = []
    for line in re.finditer(r'([^\r\n]*)(?:\r\n|\r|\n|$)', text):
        raw, start = line[1], line.start()
        if line.start() == line.end() == len(text):
            break
        guards = list(re.finditer(r'·{5,}', raw))
        if not guards:
            rows.append((raw, start))
            continue
        cursor = 0
        for guard in guards:
            before, at = _trim(raw[cursor:guard.start()], start + cursor)
            if before:
                rows.append((before, at))
            for count in range(max(1, len(guard[0]) // 5)):
                rows.append(('·····', start + guard.start() + count * 5))
            cursor = guard.end()
        after, at = _trim(raw[cursor:], start + cursor)
        if after:
            rows.append((after, at))
    return rows


def _marker(line):
    if line.startswith('🤖'):
        return 'human'
    for prefix, kind in [('▶ NEXT-NODE PLAN — ', 'plan'), ('■ NODE — ', 'generic'),
                         ('━━━━━━━━━━ [', 'node'), ('═══ [engine] ', 'node'),
                         ('▣ GATE — ', 'generic'), ('▤ EVIDENCE — ', 'generic'),
                         ('▹ SUB PLAN — ', 'subplan'), ('┈ SUB — ', 'legacy_sub'),
                         ('✖ RUN ENDED — ', 'generic')]:
        if line.startswith(prefix):
            return kind
    return 'sub' if _SUB.match(line) else None


def _axiom(line):
    line = re.sub(r'^(?:[-·]\s*)?', '', line.strip())
    if line.startswith(('⚠️', '🍁')) and '⚓' in line:
        line = line[line.index('⚓'):]
    return line.removeprefix('⚓').startswith(_AXIOM)


def _block_end(lines, index, kind):
    if kind == 'subplan':
        return index + 1, True
    first = lines[index][0]
    for stop in range(index + 1, len(lines)):
        line = lines[stop][0]
        guard, marker = line.strip() == '·····', _marker(line)
        if kind == 'human':
            if line.strip().startswith(('⚠️', '🍁')) and '⚓' in line:
                return stop + 1, True
            if marker:
                return stop, True
        elif kind == 'node':
            rule = '━━━━━━━━━━' if first.startswith('━━━━━━━━━━') else '═══'
            if line.startswith(rule + ' end '):
                return stop + 1, True
            if guard:
                following = next((row for row, _ in lines[stop + 1:] if row.strip() and row.strip() != '·····'), '')
                if _marker(following):
                    return stop, True
        elif kind == 'plan':
            if _axiom(line):
                return stop + 1, True
            if guard or marker:
                return stop, True
        elif kind == 'sub':
            if line.startswith('tc='):
                return stop + 1, True
            if guard or marker:
                return stop, True
        elif kind == 'legacy_sub':
            if not line or marker or guard or not line.startswith('  '):
                return stop, True
        else:
            if line.strip().startswith('· ') and _axiom(line):
                return stop + 1, True
            if marker or guard:
                return stop, True
    return len(lines), False


def _refs(line, start):
    result = []
    for match in _REF.finditer(line):
        name = re.sub(r'（[^）]*）|\([^)]*\)|[\s\u3000]+', '', match[2])
        if _FILE.fullmatch(name):
            result.append(dict(cache=match[1], file=name, ref=f'⟦engine:{match[1]}/{name}⟧', raw=match[0],
                               start=start + match.start(), end=start + match.end()))
    return result


def _scan(text):
    lines, refs, index = _lines(text), [], 0
    while index < len(lines):
        line, start = lines[index]
        if line.strip() == '·····':
            index += 1
            continue
        found = _refs(line, start)
        if found:
            refs.extend(found)
            tail, at = _trim(line[found[-1]['end'] - start:], found[-1]['end'])
            if tail.startswith(':::'):
                lines.insert(index + 1, (tail, at))
            index += 1
            continue
        inline = _INLINE.search(line)
        if inline and inline.start() > 0 and _REPORT.fullmatch(line[inline.start():].strip()):
            lines.insert(index + 1, _trim(line[inline.start():], start + inline.start()))
            index += 1
            continue
        if _REPORT.fullmatch(line.strip()):
            stop = index + 1
            while stop < len(lines):
                body, body_at = _trim(*lines[stop])
                if body.startswith(':::') and not body.startswith(':::thinking') and not _REPORT.fullmatch(body):
                    tail, at = _trim(body[3:], body_at + 3)
                    if tail:
                        lines.insert(stop + 1, (tail, at))
                    break
                close = body.rfind(':::')
                if close > 0 and body.endswith(':::') and not _INLINE.search(body) and ':::thinking' not in body:
                    break
                stop += 1
            if stop == len(lines):
                return refs, False
            index = stop + 1
            continue
        if line.strip() == ':::thinking':
            stop = index + 1
            while stop < len(lines) and lines[stop][0].strip() != ':::':
                stop += 1
            if stop == len(lines):
                return refs, False
            index = stop + 1
            continue
        kind = _marker(line)
        if kind:
            index, closed = _block_end(lines, index, kind)
            if not closed:
                return refs, False
        else:
            index += 1
    return refs, True


def displayed_refs(text):
    return _scan(text)[0]


def safe_end(text):
    if not _scan(text)[1]:
        return False
    tail = re.split(r'[\r\n]', text)[-1]
    opening = tail.rfind('⟦')
    return opening < 0 or '⟧' in tail[opening:] or len(tail) - opening > 300


def visible_chunks(parts):
    chunks, consumed, chunk = [], 0, None
    for part in parts:
        text = part.text or ''
        if part.thought is True or part.function_call or part.function_response:
            chunk = None
        else:
            if chunk is None:
                chunk = [consumed, '']
                chunks.append(chunk)
            chunk[1] += text
        consumed += len(text)
    return chunks


def part_refs(parts):
    return [dict(row, start=start + row['start'], end=start + row['end'])
            for start, text in visible_chunks(parts) for row in displayed_refs(text)]


def safe_boundary(parts, offset):
    return any(start <= offset <= start + len(text) and safe_end(text[:offset - start])
               for start, text in visible_chunks(parts))
