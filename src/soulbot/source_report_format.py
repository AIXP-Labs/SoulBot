"""Explicit producer-only formatting of a declared machine count statement.

Never verifies sources, invents IDs/counts, or rewrites accepted reports/ACP.
Only newline insertions are allowed; the original payload file is preserved.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import re
import sys
import uuid
from pathlib import Path

from ._json import loads_strict

PRODUCER_CONSTRAINT = (
    '[SOURCE SUPPORT REPORT FORMAT]\n'
    'Only when preparing a SoulRun report: keep every asserted source_verified machine count on its own line, '
    'using the exact accepted occurrence and counts: <Node>@<visit>: source_verified: labelled=N, checked=M. '
    'N/M are placeholders for real accepted machine counts, never examples to copy as evidence. '
    'Do not prefix/suffix that line with prose, quotation, examples, negation, IDs, or another assertion. '
    'Alternatively bind an asserted label to exact accepted qualified atomic claim IDs. '
    'Never fabricate/correct counts or IDs, or treat captured-content support as external truth. '
    'For an existing uncommitted Engine.execute-report user_summary, an explicit machine-count formatting helper is available: '
    'python -m soulbot.source_report_format --input-file <original-report.json> --intent machine-count '
    '--start <character-offset> --end <exclusive-character-offset>. '
    'Select one complete affirmative machine-count clause including its terminal punctuation. '
    'The helper is deliberately narrow; quote/example/negation/ambiguous input is refused. '
    'Retain the original file and capture the JSON receipt (original SHA and edit coordinates); '
    'only a successfully returned new payload may be submitted to the ordinary engine guard. '
    'No accepted payload, evidence, stream or warning is silently rewritten. '
    'The helper only inserts newlines, does not grant source_verified, and wrong counts/IDs remain subject to the unchanged guard. '
    'If a native CLI bypasses this contract, keep its original diagnostic; do not suppress it. '
    'This conditional formatting instruction does not authorize starting Engine for a text-only question.'
)

_PAIR = (r'(?P<node>[A-Za-z0-9_./-]+)@(?P<visit>[1-9][0-9]{0,5})\s*[:：]\s*'
         r'source_verified\s*[:：]?\s*labelled\s*[:=：]?\s*(?P<labelled>[0-9]{1,12})\s*[/,，]\s*'
         r'checked\s*[:=：]?\s*(?P<checked>[0-9]{1,12})')
_STATEMENT = re.compile(
    r'(?P<prefix>(?:(?:本轮)?(?P<prose_count>[0-9]{1,12})项引文通过已捕获内容的支持检查'
    r'|机器来源计数|Machine source counts)\s*[:：]\s*)?'
    + r'(?P<pair>' + _PAIR + r')(?P<terminal>[。；;]?)'
)
_NONASSERTIVE = re.compile(
    r'示例|示意|示范|样例|反例|引用|否认|错误写法|假设|虚构|未核验|未验证|未通过|不要|不应|不得|并非|不代表'
    r'|\b(?:example|sample|illustration|demo|demonstration|quoted?|quotation|fictional|hypothetical)\b'
    r'|\b(?:do\s+not|not\s+(?:an?|actual))\b', re.I
)
_MAX_INPUT_BYTES = 1024 * 1024


class SourceFormatAmbiguous(ValueError):
    """Leave the original assertion and its ordinary engine diagnostic intact."""


def separate_machine_count(payload: dict, *, start: int, end: int, intent: str) -> tuple[dict, dict]:
    """Separate one explicitly selected affirmative clause, without changing any characters.

    Offsets address the original user_summary in Python Unicode characters.
    Unsupported contexts are refused, never guessed or globally searched.
    """
    if intent != 'machine-count' or not isinstance(payload, dict) or payload.get('node') != 'Engine.execute-report':
        raise SourceFormatAmbiguous('Explicit uncommitted Engine.execute-report machine-count intent is required')
    text = payload.get('user_summary')
    if not isinstance(text, str) or type(start) is not int or type(end) is not int or not 0 <= start < end <= len(text):
        raise SourceFormatAmbiguous('Invalid user_summary character span')
    selected = text[start:end]
    if '\n' in selected or '\r' in selected or (start and text[start - 1] not in '\n\r。；;'):
        raise SourceFormatAmbiguous('Select one whole clause, not an embedded quotation or substring')
    match = _STATEMENT.fullmatch(selected)
    if match is None or (end < len(text) and not match['terminal'] and text[end] not in '\r\n'):
        raise SourceFormatAmbiguous('Unsupported or ambiguous machine-count clause')
    # Guard a whole paragraph, not only the selected substring: examples/quotes
    # on a preceding line must not become an affirmative count by reformatting.
    last_break = text.rfind('\n\n', 0, start)
    paragraph_start = last_break + 2 if last_break >= 0 else 0
    next_break = text.find('\n\n', end)
    paragraph_end = next_break if next_break >= 0 else len(text)
    context = text[paragraph_start:paragraph_end]
    fences = re.findall(r'(?m)^\s*(?:```|~~~)', text[:start])
    if len(fences) % 2 or _NONASSERTIVE.search(context) or any(token in selected for token in ('`', '"', '“', '”', '>')):
        raise SourceFormatAmbiguous('Quoted, example, negated or fenced context is not a machine assertion')
    before = text[:start]
    if any(before.count(token) % 2 for token in ('"', "'", '`')) or any(
        before.count(left) != before.count(right) for left, right in (('“', '”'), ('‘', '’'), ('「', '」'), ('『', '』'))
    ):
        raise SourceFormatAmbiguous('Unclosed quotation context')
    if match['prose_count'] is not None and int(match['prose_count']) != int(match['labelled']):
        raise SourceFormatAmbiguous('Prose and declared labelled count disagree; do not repair evidence')
    result = copy.deepcopy(payload)
    edits = []
    if match['prefix']:
        edits.append({'field': 'user_summary', 'offset': start + match.start('pair'), 'insert': '\n'})
    if end < len(text) and text[end] not in '\r\n':
        edits.append({'field': 'user_summary', 'offset': end, 'insert': '\n'})
    formatted = text
    for edit in reversed(edits):
        formatted = formatted[:edit['offset']] + edit['insert'] + formatted[edit['offset']:]
    result['user_summary'] = formatted
    return result, {
        'schema': 'soulbot.source-report-format.v1', 'intent': intent,
        'verification': 'NOT_PERFORMED; unchanged engine source guard remains authoritative',
        'coordinate_system': 'zero-based Python Unicode characters in original user_summary',
        'edits': edits, 'evidence_unchanged': result.get('evidence') == payload.get('evidence'),
        'original_text_sha256': hashlib.sha256(text.encode('utf-8')).hexdigest(),
        'formatted_text_sha256': hashlib.sha256(formatted.encode('utf-8')).hexdigest(),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input-file', required=True, type=Path)
    parser.add_argument('--intent', required=True, choices=['machine-count'])
    parser.add_argument('--start', required=True, type=int)
    parser.add_argument('--end', required=True, type=int)
    args = parser.parse_args(argv)
    target = None
    try:
        source = args.input_file
        if source.is_symlink() or not source.is_file() or source.stat().st_size > _MAX_INPUT_BYTES:
            raise SourceFormatAmbiguous('Expected a regular bounded original report file')
        raw = source.read_bytes()
        if len(raw) > _MAX_INPUT_BYTES:
            raise SourceFormatAmbiguous('Original report exceeds formatting budget')
        original = loads_strict(raw.decode('utf-8-sig'))
        output, receipt = separate_machine_count(original, start=args.start, end=args.end, intent=args.intent)
        encoded = (json.dumps(output, ensure_ascii=False, indent=2, allow_nan=False) + '\n').encode('utf-8')
        if source.read_bytes() != raw:
            raise SourceFormatAmbiguous('Original report changed during formatting')
        target = source.with_name(source.stem + '.source-format-' + uuid.uuid4().hex + '.json')
        with target.open('xb') as handle:
            handle.write(encoded)
        receipt.update(original_path=str(source.resolve()), original_sha256=hashlib.sha256(raw).hexdigest(),
                       formatted_path=str(target.resolve()), formatted_sha256=hashlib.sha256(encoded).hexdigest())
        print(json.dumps(receipt, ensure_ascii=False))
        return 0
    except (OSError, ValueError, TypeError, RecursionError):
        if target is not None:
            try:
                target.unlink(missing_ok=True)
            except OSError:
                pass
        print(json.dumps({'status': 'SOURCE_FORMAT_REFUSED', 'original_not_modified_by_helper': True,
                          'instruction': 'Keep original report/evidence and its unchanged engine diagnostic.'}), file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
