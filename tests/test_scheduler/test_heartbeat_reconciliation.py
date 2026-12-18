"""Host heartbeat seeds follow configuration and skip only a known empty program."""

import json
import shutil
import asyncio
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import pytest
from pydantic import Field

from soulbot.agents import LlmAgent
from soulbot.cli import _build_schedule_pipeline
from soulbot.events import Content, Event, Part
from soulbot.scheduler.cron import CronScheduler
from soulbot.scheduler.heartbeat import _should_catch_up, register_heartbeats
from soulbot.scheduler.schedule_service import ScheduleEntry, ScheduleService
from soulbot.scheduler.sqlite_store import SqliteScheduleStore
from soulbot.scheduler.triggers import CronTrigger
from soulbot.sessions import InMemorySessionService


ROOT = Path(__file__).resolve().parents[2]
TEMPLATE = ROOT / 'tests/fixtures/heartbeat_legacy_v2.aisop.json'
OWNER = '_soulbot_heartbeat_seed'


@pytest.fixture
def service(tmp_path):
    return ScheduleService(MagicMock(spec=CronScheduler),
                           store=SqliteScheduleStore(str(tmp_path / 'schedules.db')))


def agent(**heartbeat):
    return LlmAgent(name='worker', model='test', heartbeat={'cron': '0 0 * * *', 'aisop': 'heartbeat', **heartbeat})


def test_restart_reconciles_cron_and_persists_bounded_change_audit(service):
    worker = agent()
    assert register_heartbeats({'worker': worker}, service)[0] == 1
    entry = service._entries['hb_worker']
    entry.last_run = datetime.now(timezone.utc).isoformat()
    service._persist(entry)
    restored = ScheduleService(MagicMock(spec=CronScheduler), store=service._store)
    restored.restore()
    worker.heartbeat['cron'] = '0 8 * * *'
    assert register_heartbeats({'worker': worker}, restored)[0] == 0
    current = restored._entries['hb_worker']
    assert current.trigger_config['hour'] == 8
    assert current.last_run == entry.last_run
    assert service._store.get_entry('hb_worker').trigger_config == current.trigger_config
    audit = current.task[OWNER]['changes']
    assert audit[-1]['action'] == 'updated'
    register_heartbeats({'worker': worker}, restored)
    assert restored._entries['hb_worker'].task[OWNER]['changes'] == audit


def test_disable_and_reenable_seed_preserve_manual_pause(service):
    worker = agent()
    register_heartbeats({'worker': worker}, service)
    service.pause('hb_worker')
    worker.heartbeat = None
    register_heartbeats({'worker': worker}, service)
    assert service._entries['hb_worker'].status == 'completed'
    assert service._store.get_entry('hb_worker').status == 'completed'
    assert service._entries['hb_worker'].task[OWNER]['disabled_by_config'] is True
    worker.heartbeat = {'cron': '0 8 * * *', 'aisop': 'heartbeat'}
    register_heartbeats({'worker': worker}, service)
    assert service._entries['hb_worker'].status == 'paused'
    assert service._entries['hb_worker'].trigger_config['hour'] == 8


def test_manual_cancellation_is_not_undone_on_restart(service):
    worker = agent()
    register_heartbeats({'worker': worker}, service)
    service.cancel('hb_worker')
    register_heartbeats({'worker': worker}, service)
    assert service._entries['hb_worker'].status == 'completed'


def test_manual_cancellation_while_config_disabled_is_not_undone_by_reenable(service):
    worker = agent()
    register_heartbeats({'worker': worker}, service)
    worker.heartbeat = None
    register_heartbeats({'worker': worker}, service)
    service.cancel('hb_worker')
    restored = ScheduleService(MagicMock(spec=CronScheduler), store=service._store)
    restored.restore()
    worker.heartbeat = {'cron': '0 8 * * *', 'aisop': 'heartbeat'}
    register_heartbeats({'worker': worker}, restored)
    assert restored._entries['hb_worker'].status == 'completed'
    assert service._store.get_entry('hb_worker').status == 'completed'


def test_custom_same_id_and_recursive_once_tasks_are_not_owned(service):
    service.add(trigger={'type': 'cron', 'hour': 3}, task={'id': 'hb_worker', 'message': 'user backup'},
                origin_channel='heartbeat', from_agent='worker', to_agent='worker')
    service.add(trigger={'type': 'once', 'delay': 30}, task={'id': 'followup', 'message': 'recursive work'},
                origin_channel='heartbeat', from_agent='worker', to_agent='worker')
    register_heartbeats({'worker': agent()}, service)
    assert service._entries['hb_worker'].trigger_config == {'type': 'cron', 'hour': 3}
    register_heartbeats({'worker': LlmAgent(name='worker', model='test')}, service)
    assert service._entries['hb_worker'].status == 'active'
    assert service._entries['followup'].status == 'active'
    assert OWNER not in service._entries['hb_worker'].task


def test_legacy_seed_is_migrated_but_custom_payload_is_not(service):
    service.add(trigger={'type': 'cron', 'hour': 0, 'minute': 0},
                task={'id': 'hb_worker', 'message': 'heartbeat wakeup'},
                origin_channel='heartbeat', from_agent='worker', to_agent='worker')
    register_heartbeats({'worker': agent(cron='0 9 * * *')}, service)
    assert service._entries['hb_worker'].trigger_config['hour'] == 9
    assert OWNER in service._entries['hb_worker'].task


def test_missing_agent_disables_only_its_owned_seed(service):
    register_heartbeats({'worker': agent()}, service)
    register_heartbeats({}, service)
    assert service._entries['hb_worker'].status == 'completed'


def test_reconciliation_failure_preserves_previous_durable_seed(service):
    worker = agent()
    register_heartbeats({'worker': worker}, service)
    before = asdict(service._entries['hb_worker'])
    worker.heartbeat['cron'] = '0 8 * * *'
    service._cron.add_job.side_effect = [RuntimeError('synthetic Cron failure'), None]
    with pytest.raises(RuntimeError, match='synthetic Cron failure'):
        register_heartbeats({'worker': worker}, service)
    assert asdict(service._entries['hb_worker']) == before
    assert asdict(service._store.get_entry('hb_worker')) == before


def test_heartbeat_rollback_redacts_both_errors_and_preserves_first_failure(service, caplog):
    worker = agent()
    register_heartbeats({'worker': worker}, service)
    before = asdict(service._entries['hb_worker'])
    worker.heartbeat['cron'] = '0 8 * * *'
    first = RuntimeError("SYNTHETIC_PRIVATE_INSTALL")
    service._cron.add_job.side_effect = [first, RuntimeError("SYNTHETIC_PRIVATE_ROLLBACK")]
    with pytest.raises(RuntimeError) as raised:
        register_heartbeats({'worker': worker}, service)
    assert raised.value is first
    assert asdict(service._store.get_entry('hb_worker')) == before
    records = [r for r in caplog.records if "Failed to restore heartbeat Cron state" in r.getMessage()]
    assert len(records) == 1 and records[0].exc_info is None
    assert "SYNTHETIC_PRIVATE_" not in caplog.text


def test_invalid_new_configuration_does_not_leave_the_old_seed_running(service):
    worker = agent()
    register_heartbeats({'worker': worker}, service)
    worker.heartbeat['timezone'] = 'Unknown/SyntheticZone'
    register_heartbeats({'worker': worker}, service)
    current = service._entries['hb_worker']
    assert current.status == 'completed'
    assert current.task[OWNER]['changes'][-1]['reason'] == 'invalid_configuration'


def test_paused_seed_can_be_resumed_after_restart(tmp_path):
    store = SqliteScheduleStore(str(tmp_path / 'schedules.db'))
    original = ScheduleService(CronScheduler(), store=store)
    worker = agent()
    register_heartbeats({'worker': worker}, original)
    original.pause('hb_worker')
    restored = ScheduleService(CronScheduler(), store=store)
    restored.restore()
    register_heartbeats({'worker': worker}, restored)
    assert restored._cron.get_job('sched:hb_worker').status == 'paused'
    restored.resume('hb_worker')
    assert store.get_entry('hb_worker').status == 'active'


async def test_disabled_seed_cannot_fire_from_a_stale_callback(service):
    calls = []
    async def run(*args):
        calls.append(args)
        yield Event(author='worker', content=Content(parts=[Part(text='unexpected')]))
    service._runner_factory = run
    worker = agent()
    register_heartbeats({'worker': worker}, service)
    worker.heartbeat = None
    register_heartbeats({'worker': worker}, service)
    await service.fire_now('hb_worker')
    assert calls == [] and service._entries['hb_worker'].run_count == 0


def test_missed_slot_after_24h20m_is_caught_up_without_elapsed_threshold():
    entry = ScheduleEntry(id='hb_worker', trigger_config={'type': 'cron', 'hour': 0, 'minute': 0,
                                                        'timezone': 'UTC'},
                          last_run='2026-11-05T00:00:00+00:00')
    assert _should_catch_up(entry, now=datetime(2026, 11, 6, 0, 20, tzinfo=timezone.utc)) is True


def test_weekly_schedule_does_not_run_before_its_next_due_slot():
    entry = ScheduleEntry(id='hb_worker', trigger_config={'type': 'cron', 'hour': 9, 'minute': 0,
                                                        'day_of_week': 'mon', 'timezone': 'UTC'},
                          last_run='2026-11-02T09:00:00+00:00')
    assert _should_catch_up(entry, now=datetime(2026, 11, 5, 12, tzinfo=timezone.utc)) is False


@pytest.mark.parametrize('last,now,expected', [
    ('2026-03-08T00:00:00-05:00', '2026-03-09T00:20:00-04:00', True),
    ('2026-11-01T00:00:00-04:00', '2026-11-02T00:20:00-05:00', True),
])
def test_daily_due_slot_across_dst_uses_schedule_not_23_or_25_hours(last, now, expected):
    entry = ScheduleEntry(id='hb_worker', trigger_config={'type': 'cron', 'hour': 0, 'minute': 0,
                                                        'timezone': 'America/New_York'}, last_run=last)
    assert _should_catch_up(entry, now=datetime.fromisoformat(now)) is expected


def test_zoned_cron_skips_nonexistent_spring_slot_and_does_not_repeat_fall_slot():
    ny = ZoneInfo('America/New_York')
    spring = CronTrigger(hour=2, minute=30, timezone='America/New_York')
    assert spring.next_fire_time(datetime(2026, 3, 8, 0, tzinfo=ny)) == datetime(2026, 3, 9, 6, 30, tzinfo=timezone.utc)
    fall = CronTrigger(hour=1, minute=30, timezone='America/New_York')
    first = datetime(2026, 11, 1, 1, 30, tzinfo=ny, fold=0)
    assert fall.next_fire_time(first) == datetime(2026, 11, 2, 6, 30, tzinfo=timezone.utc)
    assert fall.previous_fire_time(datetime(2026, 11, 1, 1, 45, tzinfo=ny, fold=1)) == first.astimezone(timezone.utc)


def test_weekly_lookback_includes_the_slot_before_a_spring_gap():
    trigger = CronTrigger(hour=2, minute=30, day_of_week='sun', timezone='America/New_York')
    now = datetime(2026, 3, 15, 0, tzinfo=ZoneInfo('America/New_York'))
    assert trigger.previous_fire_time(now) == datetime(2026, 3, 1, 7, 30, tzinfo=timezone.utc)


def test_weekly_next_slot_can_skip_a_spring_gap_without_becoming_invalid():
    trigger = CronTrigger(hour=2, minute=30, day_of_week='sun', timezone='America/New_York')
    just_fired = datetime(2026, 3, 1, 2, 30, tzinfo=ZoneInfo('America/New_York'))
    assert trigger.next_fire_time(just_fired) == datetime(2026, 3, 15, 6, 30, tzinfo=timezone.utc)


async def test_scheduler_executes_aware_due_slots_without_naive_time_comparison():
    cron = CronScheduler()
    fired = asyncio.Event()
    async def run():
        fired.set()
    cron.add_job('aware', run, CronTrigger(minute=0, timezone='UTC'))
    cron.get_job('aware').next_run = datetime.now(timezone.utc)
    try:
        await cron.start()
        await asyncio.wait_for(fired.wait(), timeout=2)
    finally:
        await cron.stop()


def test_long_outage_search_is_bounded_to_one_week_of_recent_slots(monkeypatch):
    entry = ScheduleEntry(id='hb_worker', trigger_config={'type': 'cron', 'hour': 0, 'minute': 0,
                                                        'timezone': 'UTC'}, last_run='2001-01-01T00:00:00+00:00')
    count = 0
    original = CronTrigger._matches
    def matches(self, value):
        nonlocal count
        count += 1
        return original(self, value)
    monkeypatch.setattr(CronTrigger, '_matches', matches)
    assert _should_catch_up(entry, now=datetime(2026, 11, 5, 23, 59, tzinfo=timezone.utc)) is True
    assert count <= 8 * 24 * 60 + 1


class _CountingAgent(LlmAgent):
    calls: list = Field(default_factory=list, exclude=True)
    async def _run_async_impl(self, ctx):
        self.calls.append(ctx.session.id)
        yield Event(author=self.name, content=Content(parts=[Part(text='[heartbeat:skip]')]))


@pytest.mark.parametrize('changed', [False, True, 'extra-action', 'invalid'])
async def test_known_empty_heartbeat_skips_model_but_records_durable_audit(tmp_path, monkeypatch, changed):
    monkeypatch.setenv('SOULBOT_ENABLE_MESSAGING', 'false')
    agent_dir = tmp_path / 'worker'
    agent_dir.mkdir()
    path = agent_dir / 'heartbeat.aisop.json'
    shutil.copyfile(TEMPLATE, path)
    if changed:
        document = json.loads(path.read_text(encoding='utf-8'))
        if changed is True:
            document[0]['content']['recurring_tasks'] = [{'id': 'work', 'enabled': True, 'action': 'do work'}]
        elif changed == 'extra-action':
            document[1]['content']['functions']['Start']['extra'] = 'Perform an extra action.'
        else:
            document = {'unknown': []}
        path.write_text(json.dumps(document), encoding='utf-8')
    worker = _CountingAgent(name='worker', model='test',
                            heartbeat={'cron': '0 0 * * *', 'aisop': 'heartbeat'})
    _, _, _, schedules, hb_store, _ = _build_schedule_pipeline(
        agents={'worker': worker}, session_service=InMemorySessionService(),
        agents_dir=str(tmp_path), cli_name='heartbeat-test')
    await schedules.fire_now('hb_worker')
    assert len(worker.calls) == (1 if changed else 0)
    record = hb_store.query(agent_name='worker')[0]
    assert record['status'] == 'skipped' and record['error'] == ''
    if not changed:
        assert 'host_empty_standard_heartbeat' in record['result']
        assert 'host_empty_standard_heartbeat' in schedules._store.get_entry('hb_worker').last_result


async def test_live_program_changes_and_pending_recursive_work_never_reuse_an_empty_decision(tmp_path, monkeypatch):
    monkeypatch.setenv('SOULBOT_ENABLE_MESSAGING', 'false')
    directory = tmp_path / 'worker'
    directory.mkdir()
    path = directory / 'heartbeat.aisop.json'
    shutil.copyfile(TEMPLATE, path)
    worker = _CountingAgent(name='worker', model='test', heartbeat={'aisop': 'heartbeat', 'cron': '0 0 * * *'})
    _, _, _, schedules, hb_store, _ = _build_schedule_pipeline(
        agents={'worker': worker}, session_service=InMemorySessionService(),
        agents_dir=str(tmp_path), cli_name='heartbeat-test')
    await schedules.fire_now('hb_worker')
    assert worker.calls == []
    schedules.add(trigger={'type': 'once', 'delay': 60}, task={'id': 'followup', 'message': 'recursive action'},
                  origin_channel='heartbeat', from_agent='worker', to_agent='worker')
    await schedules.fire_now('hb_worker')
    assert len(worker.calls) == 1
    await schedules.fire_now('followup')
    assert len(worker.calls) == 2
    document = json.loads(path.read_text(encoding='utf-8'))
    document[0]['content']['recurring_tasks'] = [{'id': 'new', 'action': 'new work'}]
    path.write_text(json.dumps(document), encoding='utf-8')
    await schedules.fire_now('hb_worker')
    assert len(worker.calls) == 3
    assert len(hb_store.query(agent_name='worker')) == 4
