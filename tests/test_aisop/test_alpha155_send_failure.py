import copy
from tests.test_aisop.test_alpha129_native_bridge import fixture, start, terminal, update


def test_failed_send_message_binds_only_failed_delivery(monkeypatch):
    obj, seen = fixture(monkeypatch)
    core = __import__('soulbot.engine_hooks', fromlist=['importlib']).importlib.import_module('lib.engine_core')
    core.record_dispatch_resume_failure = lambda *args, **kw: seen.append(('failure', args, kw))
    start(obj, name='SendMessage', call='send', to='child-01234567', message='bootstrap')
    event = update('SendMessage', 'send', status='failed')
    before = copy.deepcopy(event)
    obj.note(event)
    assert event == before
    assert [row[0] for row in seen] == ['start', 'failure']
    assert seen[-1][2]['agent_id'] == 'child-01234567'
    assert seen[-1][2]['tool_call_id'] == 'send'


def test_successful_ack_and_unbound_error_are_not_failure_authority(monkeypatch):
    obj, seen = fixture(monkeypatch)
    core = __import__('soulbot.engine_hooks', fromlist=['importlib']).importlib.import_module('lib.engine_core')
    core.record_dispatch_resume_failure = lambda *args, **kw: seen.append(('failure', args, kw))
    obj.note(update('SendMessage', 'unbound', status='failed'))
    start(obj, name='SendMessage', call='send', to='child-01234567', message='bootstrap')
    terminal(obj, 'SendMessage', 'send', dict(success=True))
    assert [row[0] for row in seen] == ['start']
