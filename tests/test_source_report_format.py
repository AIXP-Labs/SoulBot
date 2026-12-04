"""Producer formatting must preserve evidence and retain source-guard failures."""
from __future__ import annotations

import copy
import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

from soulbot.agents import InvocationContext, LlmAgent, RunConfig
from soulbot.sessions import Session, State
from soulbot.source_report_format import PRODUCER_CONSTRAINT, SourceFormatAmbiguous, main, separate_machine_count

PAIR = 'InterpretHexagram@1: source_verified: labelled=10, checked=10'
CLAUSE = '本轮10项引文通过已捕获内容的支持检查：' + PAIR + '。'
ORIGINAL = '综卦与本卦重合已显名。' + CLAUSE + '该检查不能证明外部原典真伪。'


def payload(text=ORIGINAL):
    return {'node': 'Engine.execute-report', 'status': 'PASS', 'user_summary': text,
            'output': {'facts': 'unchanged'}, 'evidence': {'sources': [{'source_id': 'actual', 'sha256': 'f' * 64}]}}


def span(text, clause=CLAUSE):
    start = text.index(clause)
    return {'start': start, 'end': start + len(clause), 'intent': 'machine-count'}


def diagnostics(value):
    # Other engine tests deliberately load a temporary lib namespace. Validate
    # against the actual installed guard in a fresh process without changing
    # their modules, the installed engine, or any negative-case assertions.
    code = '''
import json, sys
from soulrun import host
support = host.engine('lib.source_support')
proof = {'claim_ids': [], 'source_verified': 0, 'labelled': 0}
upstream = [{'node': 'InterpretHexagram', 'visit': 1, 'claim_ids': ['I28-judgment'],
             'source_verified': 10, 'labelled': 10}]
print(json.dumps(support.public_diagnostics(json.load(sys.stdin), proof,
    upstream=upstream, visit=1, nodes=['Engine.execute-report', 'InterpretHexagram'])))
'''
    completed = subprocess.run([sys.executable, '-B', '-X', 'utf8', '-c', code],
        input=json.dumps(value, ensure_ascii=False), capture_output=True,
        text=True, encoding='utf-8', timeout=15, check=False)
    assert completed.returncode == 0, completed.stderr
    return json.loads(completed.stdout)


def test_real_prefixed_statement_is_separated_without_changing_any_assertion_or_evidence():
    original = payload()
    untouched = copy.deepcopy(original)
    assert diagnostics(original)[0]['code'] == 'SOURCE_VERIFICATION_UNBOUND'
    formatted, receipt = separate_machine_count(original, **span(ORIGINAL))
    assert original == untouched
    assert formatted['user_summary'] == ORIGINAL.replace('检查：', '检查：\n').replace(PAIR + '。', PAIR + '。\n')
    assert formatted['evidence'] == original['evidence'] and formatted['output'] == original['output']
    assert diagnostics(formatted) == []
    restored = formatted['user_summary']
    for edit in reversed(receipt['edits']):
        # Offsets refer to original text, so calculate the corresponding new offset.
        shifted = edit['offset'] + sum(1 for other in receipt['edits'] if other['offset'] < edit['offset'])
        assert restored[shifted] == '\n'
        restored = restored[:shifted] + restored[shifted + 1:]
    assert restored == ORIGINAL
    assert receipt['verification'].startswith('NOT_PERFORMED')


@pytest.mark.parametrize('change', [
    lambda value: value.replace('checked=10', 'checked=11'),
    lambda value: value.replace('InterpretHexagram@1', 'InventedNode@1'),
])
def test_normalized_wrong_counts_and_fake_holder_still_fail_the_actual_guard(change):
    clause = change(CLAUSE)
    original = payload(clause)
    formatted, _ = separate_machine_count(original, **span(clause, clause))
    assert diagnostics(formatted)[0]['code'] == 'SOURCE_VERIFICATION_UNBOUND'


@pytest.mark.parametrize('text,clause', [
    ('示例：' + CLAUSE, CLAUSE),
    ('示例\n' + CLAUSE, CLAUSE),
    ('不要把以下当事实。' + CLAUSE, CLAUSE),
    ('This is a hypothetical example.\n' + CLAUSE, CLAUSE),
    ('Sample:\n' + CLAUSE, CLAUSE),
    (CLAUSE + '以上为示例，并非真实计数。', CLAUSE),
    (CLAUSE + ' These are not actual counts.', CLAUSE),
    ('“' + CLAUSE + '”', CLAUSE),
    ("'\n" + CLAUSE + "\n'", CLAUSE),
    ('「\n\n' + CLAUSE + '\n」', CLAUSE),
    ('```text\n' + CLAUSE + '\n```', CLAUSE),
    ('> ' + CLAUSE, CLAUSE),
    (CLAUSE.replace(PAIR, PAIR + ' [InterpretHexagram@1/FAKE]'), CLAUSE.replace(PAIR, PAIR + ' [InterpretHexagram@1/FAKE]')),
    (CLAUSE.replace('本轮10项', '本轮11项'), CLAUSE.replace('本轮10项', '本轮11项')),
])
def test_ambiguous_quoted_negated_or_invented_extra_id_input_is_not_promoted(text, clause):
    original = payload(text)
    before = copy.deepcopy(original)
    with pytest.raises(SourceFormatAmbiguous):
        separate_machine_count(original, **span(text, clause))
    assert original == before


def test_atomic_fake_id_and_non_explicit_intent_are_not_rewritten():
    original = payload('InterpretHexagram@1/FAKE source_verified')
    assert diagnostics(original)[0]['code'] == 'SOURCE_VERIFICATION_UNBOUND'
    with pytest.raises(SourceFormatAmbiguous):
        separate_machine_count(original, start=0, end=len(original['user_summary']), intent='machine-count')
    with pytest.raises(SourceFormatAmbiguous):
        separate_machine_count(payload(), **{**span(ORIGINAL), 'intent': 'automatic'})


def test_cli_preserves_original_raw_bytes_and_returns_auditable_new_file(tmp_path, capsys):
    source = tmp_path / 'report.original.json'
    raw = json.dumps(payload(), ensure_ascii=False).encode()
    source.write_bytes(raw)
    selection = span(ORIGINAL)
    assert main(['--input-file', str(source), '--intent', 'machine-count', '--start', str(selection['start']), '--end', str(selection['end'])]) == 0
    receipt = json.loads(capsys.readouterr().out)
    assert source.read_bytes() == raw
    assert receipt['original_sha256'] == hashlib.sha256(raw).hexdigest()
    target = Path(receipt['formatted_path'])
    formatted = json.loads(target.read_bytes())
    assert diagnostics(formatted) == []
    assert receipt['formatted_sha256'] == hashlib.sha256(target.read_bytes()).hexdigest()


def test_cli_refuses_ambiguous_payload_without_output_or_original_changes(tmp_path, capsys):
    source = tmp_path / 'example.json'
    text = '示例\n' + CLAUSE
    raw = json.dumps(payload(text), ensure_ascii=False).encode()
    source.write_bytes(raw)
    selected = span(text)
    assert main(['--input-file', str(source), '--intent', 'machine-count', '--start', str(selected['start']), '--end', str(selected['end'])]) == 2
    assert json.loads(capsys.readouterr().err)['status'] == 'SOURCE_FORMAT_REFUSED'
    assert list(tmp_path.iterdir()) == [source]
    assert source.read_bytes() == raw


@pytest.mark.asyncio
@pytest.mark.parametrize('backend,context,expected', [
    (None, {}, False), ('soulrun', {}, True),
    ('soulrun', {'origin_channel': 'heartbeat'}, False),
    ('soulrun', {'channel': 'heartbeat'}, False),
])
async def test_request_contract_only_affects_soulrun_report_producers(backend, context, expected):
    agent = LlmAgent(name='demo', model='unused', instruction='original {name}', engine_backend=backend)
    session = Session(app_name='demo', user_id='u', state=State({'name': 'Ada'}))
    request = await agent._build_request(InvocationContext(session=session, agent=agent, run_config=RunConfig(context=context)))
    assert request.system_instruction.startswith('original Ada')
    assert (PRODUCER_CONSTRAINT in request.system_instruction) is expected
