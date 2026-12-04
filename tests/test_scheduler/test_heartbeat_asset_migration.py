"""Only complete selected standard heartbeat assets may bypass a model."""
from copy import deepcopy
from dataclasses import asdict
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from pydantic import Field

from soulbot.agents import LlmAgent
from soulbot.cli import _build_schedule_pipeline
from soulbot.events import Content, Event, Part
from soulbot.heartbeat_program import read_heartbeat_program
from soulbot.scheduler.cron import CronScheduler
from soulbot.scheduler.heartbeat import empty_heartbeat_skip_reason, register_heartbeats
from soulbot.scheduler import heartbeat as heartbeat_module
from soulbot.scheduler.schedule_service import ScheduleEntry, ScheduleService
from soulbot.scheduler.sqlite_store import SqliteScheduleStore
from soulbot.sessions import InMemorySessionService

ROOT = Path(__file__).resolve().parents[2]
NEW_NAME = 'heartbeat.aisp.aisop.json'
LEGACY_NAME = 'heartbeat.aisop.json'
NEW = ROOT / 'src/soulbot/templates/basic' / NEW_NAME
LEGACY = ROOT / 'tests/fixtures/heartbeat_legacy_v2.aisop.json'


def owner():
    return ScheduleEntry(id='hb_worker', trigger_config={'type': 'cron', 'hour': 0, 'minute': 0},
        task={'id': 'hb_worker', 'message': 'heartbeat wakeup'}, origin_channel='heartbeat',
        from_agent='worker', to_agent='worker')


def worker():
    return SimpleNamespace(heartbeat={'cron': '0 0 * * *', 'aisop': 'heartbeat'})


@pytest.mark.parametrize('shape', ['new', 'new_bom', 'new_compact', 'legacy', 'both_new_custom', 'bad_new', 'new_directory'])
def test_selected_new_and_legacy_standard_digest_gate(tmp_path, shape):
    directory = tmp_path / 'worker'
    directory.mkdir()
    if shape in ('legacy', 'both_new_custom', 'bad_new', 'new_directory'):
        (directory / LEGACY_NAME).write_bytes(LEGACY.read_bytes())
    if shape in ('new', 'new_bom', 'new_compact'):
        raw = NEW.read_bytes()
        if shape == 'new_compact':
            raw = json.dumps(json.loads(raw), separators=(',', ':'), ensure_ascii=False).encode('utf-8')
        (directory / NEW_NAME).write_bytes(b'\xef\xbb\xbf' + raw if shape == 'new_bom' else raw)
    elif shape == 'both_new_custom':
        document = json.loads(NEW.read_bytes())
        document[0]['content']['recurring_tasks'] = [{'id': 'custom', 'enabled': True, 'action': 'keep my work'}]
        (directory / NEW_NAME).write_text(json.dumps(document), encoding='utf-8')
    elif shape == 'bad_new':
        (directory / NEW_NAME).write_text('{broken', encoding='utf-8')
    elif shape == 'new_directory':
        (directory / NEW_NAME).mkdir()
    reason = empty_heartbeat_skip_reason(owner(), worker(), tmp_path)
    assert reason == ('host_empty_standard_heartbeat' if shape in ('new', 'new_bom', 'new_compact', 'legacy') else None)


@pytest.mark.parametrize('change', ['task', 'rule', 'unknown', 'entry_order', 'function'])
def test_new_full_document_changes_never_reuse_standard_empty_decision(tmp_path, change):
    directory = tmp_path / 'worker'
    directory.mkdir()
    document = json.loads(NEW.read_bytes())
    if change == 'task':
        document[0]['content']['recurring_tasks'] = [{'id': 'custom', 'enabled': False, 'action': 'preserve task'}]
    elif change == 'rule':
        document[1]['content']['aisp_contract']['non_negotiable'][0]['rule'] += ' extra action'
    elif change == 'unknown':
        document[0]['content']['custom_extension'] = {'action': 'extra'}
    elif change == 'entry_order':
        graph = document[1]['content']['aisop']['main']
        assert isinstance(graph, dict) and len(graph) > 1
        keys = list(graph)
        document[1]['content']['aisop']['main'] = {key: graph[key] for key in keys[1:] + keys[:1]}
    else:
        functions = document[1]['content']['functions']
        functions[next(iter(functions))]['step99'] = 'Extra action that must not be skipped.'
    (directory / NEW_NAME).write_text(json.dumps(document, ensure_ascii=False), encoding='utf-8')
    if change == 'entry_order':
        # This is still a loadable custom graph: rejection must come from the
        # complete order-sensitive standard digest, not an invalid-file shortcut.
        loaded = read_heartbeat_program(directory)
        assert loaded is not None
        assert list(loaded[1][1]['content']['aisop']['main']) == keys[1:] + keys[:1]
    assert empty_heartbeat_skip_reason(owner(), worker(), tmp_path) is None


class CountingAgent(LlmAgent):
    calls: list = Field(default_factory=list, exclude=True)

    async def _run_async_impl(self, ctx):
        self.calls.append(ctx.session.id)
        yield Event(author=self.name, content=Content(parts=[Part(text='[heartbeat:skip]')]))


async def test_new_standard_empty_seed_is_zero_model_with_existing_audit_contract(tmp_path, monkeypatch):
    monkeypatch.setenv('SOULBOT_ENABLE_MESSAGING', 'false')
    directory = tmp_path / 'worker'
    directory.mkdir()
    (directory / NEW_NAME).write_bytes(NEW.read_bytes())
    agent = CountingAgent(name='worker', model='test', heartbeat={'cron': '0 0 * * *', 'aisop': 'heartbeat'})
    _, _, _, service, store, _ = _build_schedule_pipeline(agents={'worker': agent},
        session_service=InMemorySessionService(), agents_dir=str(tmp_path), cli_name='migration-test')
    await service.fire_now('hb_worker')
    assert agent.calls == []
    record = store.query(agent_name='worker')[0]
    assert record['entry_id'] == 'hb_worker' and record['status'] == 'skipped'
    assert record['skipped'] == 1 and record['error'] == ''
    assert record['result'] == '[heartbeat:skip] host_empty_standard_heartbeat'


@pytest.mark.parametrize('state', ['active', 'paused', 'completed'])
def test_asset_filename_change_never_replaces_seed_or_resets_activation(tmp_path, state):
    directory = tmp_path / 'worker'
    directory.mkdir()
    (directory / LEGACY_NAME).write_bytes(LEGACY.read_bytes())
    service = ScheduleService(MagicMock(spec=CronScheduler), store=SqliteScheduleStore(str(tmp_path / 'schedule.db')))
    agent = worker()
    assert register_heartbeats({'worker': agent}, service) == (1, [])
    if state == 'paused':
        service.pause('hb_worker')
    elif state == 'completed':
        service.cancel('hb_worker')
    before = deepcopy(asdict(service._entries['hb_worker']))
    (directory / LEGACY_NAME).unlink()
    (directory / NEW_NAME).write_bytes(NEW.read_bytes())
    assert register_heartbeats({'worker': agent}, service) == (0, [])
    assert asdict(service._entries['hb_worker']) == before
    assert asdict(service._store.get_entry('hb_worker')) == before


@pytest.mark.parametrize('boundary', ['directory_symlink', 'file_symlink', 'directory_junction', 'file_junction', 'outside_root'])
def test_known_link_or_outside_selection_never_calls_the_program_reader(tmp_path, monkeypatch, boundary):
    root = tmp_path / 'agents'
    directory = root / 'worker'
    directory.mkdir(parents=True)
    selected = directory / NEW_NAME
    selected.write_bytes(NEW.read_bytes())
    symlink = Path.is_symlink
    junction = getattr(Path, 'is_junction', lambda path: False)
    if boundary.endswith('symlink'):
        marked = directory if boundary.startswith('directory') else selected
        monkeypatch.setattr(Path, 'is_symlink', lambda path: path == marked or symlink(path))
    elif boundary.endswith('junction'):
        marked = directory if boundary.startswith('directory') else selected
        monkeypatch.setattr(Path, 'is_junction', lambda path: path == marked or junction(path), raising=False)
    else:
        outside = tmp_path / NEW_NAME
        outside.write_bytes(NEW.read_bytes())
        monkeypatch.setattr(heartbeat_module, 'heartbeat_path', lambda path: outside)
    reads = []
    monkeypatch.setattr(heartbeat_module, 'read_heartbeat_program', lambda path: reads.append(path))
    assert empty_heartbeat_skip_reason(owner(), worker(), root) is None
    assert reads == []


def test_changed_selection_after_preflight_boundary_check_is_not_a_fast_skip(tmp_path, monkeypatch):
    directory = tmp_path / 'worker'
    directory.mkdir()
    (directory / NEW_NAME).write_bytes(NEW.read_bytes())
    (directory / LEGACY_NAME).write_bytes(LEGACY.read_bytes())
    calls = []
    def changed(path):
        calls.append(path)
        return directory / LEGACY_NAME, json.loads(LEGACY.read_bytes())
    monkeypatch.setattr(heartbeat_module, 'read_heartbeat_program', changed)
    assert empty_heartbeat_skip_reason(owner(), worker(), tmp_path) is None
    assert calls == [directory]
