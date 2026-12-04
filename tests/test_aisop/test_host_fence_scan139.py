"""Malformed model fences remain literal without stalling the Runner loop."""
import time
import random
import re

import pytest

from soulbot.runners.runner import _strip_report_fences
from soulbot.runners.text_fences import FENCE_KINDS, TextFenceScanner


def test_repeated_unclosed_glued_fences_have_bounded_scan_time():
    # This 26 KB reply stalled the pre-fix strip alone for more than a second.
    text = ':::report n\nx' * 2000
    started = time.perf_counter()
    assert _strip_report_fences(text) == text
    assert time.perf_counter() - started < 0.5


@pytest.mark.parametrize('kind', FENCE_KINDS)
def test_long_node_and_body_one_character_chunks_have_linear_observation_work(kind):
    text = 'prefix:::' + kind + ' ' + 'n' * 12000 + '\r\n' + 'body' * 4000 + '\r\n:::'
    scanner, received = TextFenceScanner(), {}
    for end in range(1, len(text) + 1):
        for fence in scanner.feed(text, end):
            received.setdefault(fence.start, text[fence.body_start:fence.body_end])
    assert list(received.values()) == ['body' * 4000]
    assert scanner.scanned_chars < 16 * len(text)
    assert _strip_report_fences(text) == 'prefix'


def test_small_fence_combinations_match_original_literal_and_closure_contract():
    kinds = '|'.join(FENCE_KINDS)
    reference = re.compile(r':::(?P<kind>' + kinds + r')[ \t]+(?P<node>\S+)[ \t]*\r?\n(?P<body>.*?)'
        r'(?:\r?\n:::(?!(?:' + kinds + r')[ \t])|(?=\r?\n:::(?:' + kinds + r')[ \t]+\S+[ \t]*\r?\n))', re.S)
    randomizer = random.Random(139)
    pieces = [':::report n\n', 'x', ':::message m\n', '\n', '\r\n', ':::', ':::explain E\r\n',
        ':::gate g\t\n', ':::answer a\n', ':::report \n', ' ', '\t', '\r',
        ':::report n:::report n\n', ':::report n\n:::message b\n']
    for _ in range(2000):
        text = ''.join(randomizer.choices(pieces, k=randomizer.randrange(1, 20)))
        assert _strip_report_fences(text) == reference.sub('', text)
        scanner, actual, expected = TextFenceScanner(), {}, {}
        for end in range(1, len(text) + 1, 3):
            for fence in scanner.feed(text, end):
                actual.setdefault(fence.start, (fence.kind, fence.node, text[fence.body_start:fence.body_end]))
            for match in reference.finditer(text[:end]):
                expected.setdefault(match.start(), (match['kind'], match['node'], match['body']))
            assert actual == expected
