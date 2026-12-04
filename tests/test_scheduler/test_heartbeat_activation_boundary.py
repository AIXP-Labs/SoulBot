"""A seed catches up only slots belonging to its current activation clock."""

from dataclasses import asdict
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from soulbot.scheduler import heartbeat, schedule_service
from soulbot.scheduler.cron import CronScheduler
from soulbot.scheduler.heartbeat import HEARTBEAT_OWNER, _should_catch_up, register_heartbeats
from soulbot.scheduler.schedule_service import ScheduleEntry, ScheduleService
from soulbot.scheduler.sqlite_store import SqliteScheduleStore


class Clock(datetime):
    current = datetime(2026, 11, 5, 11, tzinfo=timezone.utc)

    @classmethod
    def now(cls, tz=None):
        return cls.current.astimezone(tz) if tz else cls.current.replace(tzinfo=None)


@pytest.fixture
def setup(tmp_path, monkeypatch):
    Clock.current = datetime(2026, 11, 5, 11, tzinfo=timezone.utc)
    monkeypatch.setattr(heartbeat, 'datetime', Clock)
    monkeypatch.setattr(schedule_service, 'datetime', Clock)
    service = ScheduleService(MagicMock(spec=CronScheduler),
                              store=SqliteScheduleStore(str(tmp_path / 'schedules.db')))
    worker = SimpleNamespace(heartbeat={'cron': '0 23 * * *', 'timezone': 'UTC'})
    return service, worker


@pytest.mark.parametrize('created,now,expected', [
    ('2026-11-05T11:00:00+00:00', '2026-11-05T12:00:00+00:00', False),
    ('2026-11-05T11:00:00+00:00', '2026-11-05T22:59:59+00:00', False),
    ('2026-11-05T11:00:00+00:00', '2026-11-05T23:00:00+00:00', True),
    ('2026-11-05T23:00:00+00:00', '2026-11-05T23:00:01+00:00', False),
    ('2026-11-05T23:00:00+00:00', '2026-11-06T23:00:00+00:00', True),
    ('unknown', '2026-11-06T23:00:00+00:00', False),
])
def test_first_eligible_slot_is_strictly_after_creation(created, now, expected):
    entry = ScheduleEntry(id='hb_worker', trigger_config={'type': 'cron', 'hour': 23,
                                                        'minute': 0, 'timezone': 'UTC'},
                          created_at=created)
    assert _should_catch_up(entry, now=datetime.fromisoformat(now)) is expected


@pytest.mark.parametrize('last,created,effective,expected', [
    ('2026-11-04T01:00:00+00:00', '2026-11-05T11:00:00+00:00', None, False),
    ('2026-11-04T01:00:00+00:00', '2026-11-04T00:00:00+00:00', '2026-11-05T11:00:00+00:00', False),
    ('bad', '2026-11-04T00:00:00+00:00', None, True),
    ('2026-11-05T01:00:00+00:00', '2026-11-04T00:00:00+00:00', None, False),
    (None, '', None, False),
])
def test_latest_reliable_boundary_wins(last, created, effective, expected):
    entry = ScheduleEntry(id='hb_worker', trigger_config={'type': 'cron', 'hour': 0,
                                                        'minute': 0, 'timezone': 'UTC'},
                          last_run=last, created_at=created,
                          task={HEARTBEAT_OWNER: {'effective_since': effective}})
    assert _should_catch_up(entry, now=datetime(2026, 11, 5, 12, tzinfo=timezone.utc)) is expected


def test_creation_and_ordinary_restart_preserve_boundary_and_first_due_slot(setup):
    service, worker = setup
    assert register_heartbeats({'worker': worker}, service) == (1, [])
    entry = service._entries['hb_worker']
    assert entry.task[HEARTBEAT_OWNER]['effective_since'] == entry.created_at
    before = asdict(entry)
    Clock.current = datetime(2026, 11, 5, 12, tzinfo=timezone.utc)
    restored = ScheduleService(MagicMock(spec=CronScheduler), store=service._store)
    restored.restore()
    assert register_heartbeats({'worker': worker}, restored) == (0, [])
    assert asdict(restored._entries[entry.id]) == before
    Clock.current = datetime(2026, 11, 5, 23, tzinfo=timezone.utc)
    assert register_heartbeats({'worker': worker}, restored) == (0, ['hb_worker'])


@pytest.mark.parametrize('action', ['clock', 'timezone', 'reenable', 'resume', 'modify-paused', 'modify-clock'])
def test_semantic_activation_starts_a_new_boundary(setup, action):
    service, worker = setup
    register_heartbeats({'worker': worker}, service)
    if action in ('resume', 'modify-paused'):
        service.pause('hb_worker')
    if action == 'reenable':
        service._reconcile_heartbeat_seed('worker', None)
    Clock.current = datetime(2026, 11, 6, 12, tzinfo=timezone.utc)
    if action in ('clock', 'timezone'):
        if action == 'clock':
            worker.heartbeat['cron'] = '0 9 * * *'
        else:
            worker.heartbeat['timezone'] = 'America/New_York'
        register_heartbeats({'worker': worker}, service)
    elif action == 'reenable':
        register_heartbeats({'worker': worker}, service)
    elif action == 'resume':
        service.resume('hb_worker')
    else:
        service.modify('hb_worker', {'type': 'cron', 'hour': 9 if action == 'modify-clock' else 23,
                                     'minute': 0, 'timezone': 'UTC'})
    current = service._entries['hb_worker']
    assert current.task[HEARTBEAT_OWNER]['effective_since'] == Clock.current.isoformat()
    assert not _should_catch_up(current, now=Clock.current)
    assert service._store.get_entry(current.id).task == current.task


@pytest.mark.parametrize('old_marker', [False, True])
def test_legacy_none_to_local_migration_uses_creation_without_resetting_clock(setup, old_marker):
    service, worker = setup
    worker.heartbeat.pop('timezone')
    service.add(trigger={'type': 'cron', 'hour': 23, 'minute': 0},
                task={'id': 'hb_worker', 'message': 'heartbeat wakeup'},
                origin_channel='heartbeat', from_agent='worker', to_agent='worker')
    created = service._entries['hb_worker'].created_at
    if old_marker:
        service._entries['hb_worker'].task[HEARTBEAT_OWNER] = {
            'schema': 'host.heartbeat_seed.v1', 'changes': [], 'disabled_by_config': False}
    Clock.current = datetime(2026, 11, 6, 12, tzinfo=timezone.utc)
    register_heartbeats({'worker': worker}, service)
    entry = service._entries['hb_worker']
    assert entry.task[HEARTBEAT_OWNER]['effective_since'] == created
    service.modify(entry.id, {**entry.trigger_config, 'hour': '23', 'day_of_week': '0-6'})
    assert service._entries[entry.id].task[HEARTBEAT_OWNER]['effective_since'] == created


def test_activation_failure_rolls_back_marker_and_bounded_audit(setup):
    service, worker = setup
    register_heartbeats({'worker': worker}, service)
    service.pause('hb_worker')
    before = asdict(service._entries['hb_worker'])
    Clock.current = datetime(2026, 11, 6, 12, tzinfo=timezone.utc)
    service._cron.resume_job.return_value = False
    with pytest.raises(RuntimeError, match='resumed'):
        service.resume('hb_worker')
    assert asdict(service._entries['hb_worker']) == before
    assert asdict(service._store.get_entry('hb_worker')) == before
    service._cron.resume_job.return_value = True
    service.resume('hb_worker')
    for i in range(110):
        service.modify('hb_worker', {'type': 'cron', 'hour': i % 2, 'timezone': 'UTC'})
    assert len(service._entries['hb_worker'].task[HEARTBEAT_OWNER]['changes']) == 100
