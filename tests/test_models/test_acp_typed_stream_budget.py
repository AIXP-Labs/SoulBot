"""Actual connector + synthetic transport controls; never starts CLI/model."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager

import pytest
from soulacp import ACPConfig
from soulacp.adapters.base_client import ACPClientBase

from soulbot.models import acp_llm
from soulbot.models.acp_llm import ACPLlm, _query_stream_with_activity

from .conftest import errors, make_request


class Connector(ACPClientBase):
    def __init__(self, directory, updates):
        super().__init__(ACPConfig(provider='claude', model='claude-acp/offline', cwd=str(directory),
            inherit_parent_env=False, timeout_prompt=2, timeout_stream=1,
            retry_base_delay=0.001, enable_fallback=True))
        self.updates = updates
        self.session_id = 'offline-budget-session'
        self.calls = 0
        self.cleanup_calls = 0

    def _get_acp_command(self):
        raise AssertionError('NO_REAL_CLI')

    async def _initialize(self):
        raise AssertionError('NO_REAL_INITIALIZATION')

    async def _cancel_after_timeout(self):
        self.cleanup_calls += 1

    async def _rpc(self, method, params, timeout=None):
        assert method == 'session/prompt'
        self.calls += 1
        for kind, text in self.updates:
            self._handle_stream_update({'params': {'sessionId': self.session_id, 'update': {
                'sessionUpdate': kind, 'content': {'type': 'text', 'text': text}}}})
        return {'stopReason': 'end_turn'}


class Pool:
    def __init__(self, client):
        self.client = client
        self._config = client.config
        self.acquisitions = 0

    @asynccontextmanager
    async def acquire(self, session_id=None):
        self.acquisitions += 1
        yield self.client, self.client.session_id


@pytest.fixture
def limits(monkeypatch):
    for name, value in {'_ACP_TYPED_TOTAL_CHUNKS': 8, '_ACP_TYPED_TOTAL_BYTES': 32,
                        '_ACP_PENDING_EVENTS': 32, '_ACP_PENDING_TEXT_BYTES': 32}.items():
        monkeypatch.setattr(acp_llm, name, value, raising=False)
    monkeypatch.setenv('SOULBOT_ACP_STREAM_TRACE', 'off')


def install(monkeypatch, client, *, show_thoughts=True):
    pool = Pool(client)
    monkeypatch.setattr(ACPLlm, '_get_pool', lambda self, **kwargs: pool)
    monkeypatch.setattr(ACPLlm, '_get_claude_pool', classmethod(lambda cls, **kwargs: pool))
    monkeypatch.setattr(ACPLlm, '_get_config', lambda self, **kwargs: pool._config)
    monkeypatch.setattr(ACPLlm, '_provider_session_store', None)
    llm = ACPLlm(model=client.config.model)
    llm._settings_snapshot = llm._settings_snapshot.model_copy(update={'show_thoughts': show_thoughts})
    fallback_calls = []

    async def fallback(self, *args, **kwargs):
        fallback_calls.append(True)
        raise AssertionError('BUDGET_MUST_NOT_FALL_BACK')
        yield

    monkeypatch.setattr(ACPLlm, '_query_fallback', fallback)
    return llm, pool, fallback_calls


@pytest.mark.asyncio
@pytest.mark.parametrize('channel', ['agent_thought_chunk', 'agent_message_chunk'])
@pytest.mark.parametrize('updates', [[('CHANNEL', 'X')]*9, [('CHANNEL', '中文')]*6])
async def test_actual_connector_total_budget_is_non_replayable(monkeypatch, tmp_path, limits, channel, updates):
    client = Connector(tmp_path, [(channel, text) for _, text in updates])
    llm, pool, fallback = install(monkeypatch, client)
    responses = [response async for response in llm.generate_content_async(make_request(), stream=True)]
    failure = errors(responses)[-1]
    assert failure.error_code == 'ACP_RESPONSE_BUDGET_EXCEEDED'
    assert failure.error_details['request_may_have_started'] is True
    assert failure.error_details['error_class'] == 'host_typed_stream_budget'
    assert client.calls == pool.acquisitions == 1 and not fallback
    assert not any(not response.partial and response.content and not response.error_code for response in responses)
    assert client._update_callback is None


@pytest.mark.asyncio
async def test_combined_channels_share_cumulative_budget(monkeypatch, tmp_path, limits):
    client = Connector(tmp_path, [('agent_thought_chunk', '12345678')]*3 + [('agent_message_chunk', '12345678')]*2)
    llm, _, _ = install(monkeypatch, client)
    responses = [r async for r in llm.generate_content_async(make_request(), stream=True)]
    assert errors(responses)[-1].error_code == 'ACP_RESPONSE_BUDGET_EXCEEDED'


@pytest.mark.asyncio
async def test_hidden_thoughts_still_have_raw_budget(monkeypatch, tmp_path, limits):
    client = Connector(tmp_path, [('agent_thought_chunk', 'HIDDEN')]*8)
    llm, _, _ = install(monkeypatch, client, show_thoughts=False)
    responses = [r async for r in llm.generate_content_async(make_request(), stream=True)]
    assert errors(responses)[-1].error_code == 'ACP_RESPONSE_BUDGET_EXCEEDED'
    assert not any(r.content and any(part.thought for part in r.content.parts) for r in responses)


@pytest.mark.asyncio
@pytest.mark.parametrize('limit_name,value', [('_ACP_PENDING_EVENTS', 2), ('_ACP_PENDING_TEXT_BYTES', 3)])
async def test_slow_consumer_queue_budget_preserves_accepted_prefix(monkeypatch, tmp_path, limits, limit_name, value):
    monkeypatch.setattr(acp_llm, limit_name, value)
    client = Connector(tmp_path, [('agent_message_chunk', '12')]*6)
    llm, _, fallback = install(monkeypatch, client)
    responses = [r async for r in llm.generate_content_async(make_request(), stream=True)]
    assert errors(responses)[-1].error_code == 'ACP_RESPONSE_BUDGET_EXCEEDED'
    public = ''.join(part.text or '' for r in responses if r.partial and r.content for part in r.content.parts if not part.thought)
    assert public and '121212121212'.startswith(public)
    assert client.calls == 1 and not fallback


@pytest.mark.asyncio
async def test_under_budget_order_and_final_raw_bytes_unchanged(monkeypatch, tmp_path, limits):
    client = Connector(tmp_path, [('agent_thought_chunk', '想'), ('agent_message_chunk', 'A'),
                                  ('agent_thought_chunk', 'B'), ('agent_message_chunk', '答')])
    llm, _, _ = install(monkeypatch, client)
    responses = [r async for r in llm.generate_content_async(make_request(), stream=True)]
    assert not errors(responses)
    final = next(r for r in responses if not r.partial and r.content)
    assert [part.text for part in final.content.parts] == ['想', 'A', 'B', '答']
    assert [bool(part.thought) for part in final.content.parts] == [True, False, True, False]


@pytest.mark.asyncio
async def test_no_callback_client_also_has_total_budget(monkeypatch, limits):
    class Untyped:
        closed = False

        async def query_stream(self, prompt):
            try:
                for _ in range(10):
                    yield '12345'
            finally:
                self.closed = True

    client = Untyped()
    with pytest.raises(Exception) as caught:
        _ = [item async for item in _query_stream_with_activity(client, 'offline')]
    failure = acp_llm._structured_acp_failure(caught.value, provider='claude', model='offline', prompt_started=True)
    assert failure[0] == 'ACP_RESPONSE_BUDGET_EXCEEDED' and failure[-1] is False
    assert client.closed


@pytest.mark.asyncio
async def test_caller_cancellation_is_not_replaced_by_budget_failure(monkeypatch, tmp_path, limits):
    client = Connector(tmp_path, [])
    entered = asyncio.Event()

    async def wait_rpc(*args, **kwargs):
        entered.set()
        await asyncio.Event().wait()

    client._rpc = wait_rpc
    llm, _, fallback = install(monkeypatch, client)

    async def consume():
        return [r async for r in llm.generate_content_async(make_request(), stream=True)]

    task = asyncio.create_task(consume())
    await asyncio.wait_for(entered.wait(), 1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 1)
    assert client._update_callback is None and not fallback


@pytest.mark.asyncio
async def test_default_thought_chunk_budget_with_actual_connector(tmp_path, monkeypatch):
    monkeypatch.setenv('SOULBOT_ACP_STREAM_TRACE', 'off')
    count = acp_llm._ACP_TYPED_TOTAL_CHUNKS + 1
    client = Connector(tmp_path, [('agent_thought_chunk', 'T')]*count)
    observed = 0
    with pytest.raises(Exception) as caught:
        async for kind, value in _query_stream_with_activity(client, 'offline'):
            if kind == 'thought_text':
                observed += 1
    failure = acp_llm._structured_acp_failure(caught.value, provider='claude', model='offline', prompt_started=True)
    assert failure[0] == 'ACP_RESPONSE_BUDGET_EXCEEDED' and failure[-1] is False
    assert observed <= acp_llm._ACP_TYPED_TOTAL_CHUNKS
    assert client.calls == 1 and client._update_callback is None


@pytest.mark.asyncio
async def test_cumulative_budget_still_applies_when_queue_is_continuously_drained(monkeypatch, tmp_path, limits):
    monkeypatch.setattr(acp_llm, '_ACP_PENDING_EVENTS', 2)
    client = Connector(tmp_path, [])

    async def updates(method, params, timeout=None):
        client.calls += 1
        for _ in range(10):
            client._handle_stream_update({'params': {'sessionId': client.session_id, 'update': {
                'sessionUpdate': 'agent_message_chunk', 'content': {'type': 'text', 'text': 'x'}}}})
            await asyncio.sleep(0.001)
        return {'stopReason': 'end_turn'}

    client._rpc = updates
    llm, _, _ = install(monkeypatch, client)
    responses = [r async for r in llm.generate_content_async(make_request(), stream=True)]
    failure = errors(responses)[-1]
    assert failure.error_details['limit'] == 'total_text_chunks'
    assert failure.error_details['partial_output_chars'] == 8
    assert failure.error_details['streamed_partial_chars'] == 8


@pytest.mark.asyncio
async def test_budget_error_metadata_never_retains_thought_or_message_bodies(monkeypatch, tmp_path, limits):
    marker = 'DO_NOT_PERSIST_RAW_BODY'
    client = Connector(tmp_path, [('agent_message_chunk', marker)]*3)
    llm, _, _ = install(monkeypatch, client)
    responses = [r async for r in llm.generate_content_async(make_request(), stream=True)]
    failure = errors(responses)[-1]
    assert marker not in str(failure.error_details) + str(failure.error_message)
    assert failure.error_details['partial_output_chars'] == len(marker)


@pytest.mark.asyncio
async def test_task_factory_failure_detaches_callback_and_closes_unstarted_generator(monkeypatch, tmp_path, limits):
    client = Connector(tmp_path, [])
    stream = _query_stream_with_activity(client, 'offline')

    def reject(coro):
        raise RuntimeError('SYNTHETIC_TASK_FACTORY_FAILURE')

    with monkeypatch.context() as patch:
        patch.setattr(acp_llm.asyncio, 'create_task', reject)
        with pytest.raises(RuntimeError, match='TASK_FACTORY_FAILURE'):
            await anext(stream)
    assert client._update_callback is None and client.calls == 0


@pytest.mark.asyncio
async def test_connector_originated_cancellation_is_propagated_without_hanging(limits):
    class Cancelled:
        callback = None

        def set_update_callback(self, callback):
            self.callback = callback

        async def query_stream(self, prompt):
            raise asyncio.CancelledError()
            yield

    client = Cancelled()
    with pytest.raises(asyncio.CancelledError):
        async with asyncio.timeout(1):
            _ = [item async for item in _query_stream_with_activity(client, 'offline')]
    assert client.callback is None


@pytest.mark.asyncio
@pytest.mark.skipif(
    not hasattr(asyncio, 'eager_task_factory'),
    reason='This runtime does not provide asyncio.eager_task_factory',
)
async def test_eager_task_factory_overflow_keeps_error_and_cleanup(monkeypatch, tmp_path, limits):
    client = Connector(tmp_path, [('agent_thought_chunk', '12345678')]*9)
    loop = asyncio.get_running_loop()
    previous = loop.get_task_factory()
    loop.set_task_factory(asyncio.eager_task_factory)
    try:
        llm, _, fallback = install(monkeypatch, client)
        responses = [r async for r in llm.generate_content_async(make_request(), stream=True)]
        assert errors(responses)[-1].error_code == 'ACP_RESPONSE_BUDGET_EXCEEDED'
        assert client._update_callback is None and client.calls == 1 and not fallback
    finally:
        loop.set_task_factory(previous)
