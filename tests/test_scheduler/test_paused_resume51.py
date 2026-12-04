"""Reinstall a missing paused Cron job only after an explicit, valid resume."""
from dataclasses import asdict
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from soulbot.scheduler.cron import CronScheduler
from soulbot.scheduler.schedule_service import ScheduleService
from soulbot.scheduler.sqlite_store import SqliteScheduleStore


def restarted_paused(tmp_path, trigger):
    store = SqliteScheduleStore(str(tmp_path / 'schedules.db'))
    original = ScheduleService(cron=CronScheduler(), store=store)
    original.add(trigger=trigger, task={'id': 'user-job', 'message': 'synthetic'},
                 from_agent='Worker', to_agent='Worker', origin_channel='web')
    original.pause('user-job')
    cron = CronScheduler()
    service = ScheduleService(cron=cron, store=store)
    assert service.restore() == 0
    assert cron.get_job('sched:user-job') is None
    return service, cron, store


@pytest.mark.parametrize('trigger', [
    {'type': 'interval', 'minutes': 10}, {'type': 'cron', 'hour': 7, 'minute': 3},
    {'type': 'once', 'run_at': (datetime.now() + timedelta(days=1)).isoformat()},
])
def test_explicit_resume_restores_valid_missing_job(tmp_path, trigger):
    service, cron, store = restarted_paused(tmp_path, trigger)
    assert service.resume('user-job') == {'entry_id': 'user-job', 'status': 'active'}
    job = cron.get_job('sched:user-job')
    assert job is not None and job.status == 'active'
    assert job.kwargs == {'entry_id': 'user-job'}
    assert job.func == service._on_fired
    assert store.get_entry('user-job').status == 'active'
    assert service.get('user-job')['run_count'] == 0
    assert not cron.is_running


@pytest.mark.parametrize('trigger', [
    {'type': 'once', 'delay': 60}, {'type': 'once', 'run_at': (datetime.now() - timedelta(days=1)).isoformat()},
    {'type': 'unsupported'},
])
def test_resume_does_not_invent_deadline_or_execute_bad_trigger(tmp_path, trigger):
    service, cron, store = restarted_paused(tmp_path, {'type': 'interval', 'minutes': 10})
    row = store.get_entry('user-job')
    row.trigger_config = trigger
    store.save_entry(row)
    service = ScheduleService(cron=cron, store=store)
    service.restore()
    with pytest.raises((ValueError, RuntimeError)):
        service.resume('user-job')
    assert cron.get_job('sched:user-job') is None
    assert service.get('user-job')['status'] == store.get_entry('user-job').status == 'paused'
    assert service.get('user-job')['run_count'] == 0


def test_persist_failure_does_not_install_missing_job(tmp_path, monkeypatch):
    service, cron, store = restarted_paused(tmp_path, {'type': 'interval', 'minutes': 10})

    def fail(_entry):
        raise OSError('synthetic persist failure')

    monkeypatch.setattr(store, 'save_entry', fail)
    with pytest.raises(OSError):
        service.resume('user-job')
    assert cron.get_job('sched:user-job') is None
    assert service.get('user-job')['status'] == 'paused'


def test_registration_failure_rolls_back_durable_and_memory_state(tmp_path, monkeypatch):
    service, cron, store = restarted_paused(tmp_path, {'type': 'interval', 'minutes': 10})
    original = cron.add_job

    def fail(*args, **kwargs):
        original(*args, **kwargs)
        raise OSError('synthetic failure after installation')

    monkeypatch.setattr(cron, 'add_job', fail)
    with pytest.raises(OSError):
        service.resume('user-job')
    assert cron.get_job('sched:user-job') is None
    assert service.get('user-job')['status'] == store.get_entry('user-job').status == 'paused'


def test_missing_job_resume_refuses_a_concurrent_foreign_registration(tmp_path, monkeypatch):
    service, cron, store = restarted_paused(tmp_path, {'type': 'interval', 'minutes': 10})
    original = cron.add_job
    def foreign():
        return None

    def race(*args, **kwargs):
        original(args[0], foreign, args[2])
        return original(*args, **kwargs)

    monkeypatch.setattr(cron, 'add_job', race)
    with pytest.raises(ValueError):
        service.resume('user-job')
    assert cron.get_job('sched:user-job').func is foreign
    assert service.get('user-job')['status'] == store.get_entry('user-job').status == 'paused'


def test_missing_host_seed_resume_preserves_owner_and_advances_activation_boundary(tmp_path):
    from soulbot.scheduler.heartbeat import HEARTBEAT_OWNER, register_heartbeats

    store = SqliteScheduleStore(str(tmp_path / 'schedules.db'))
    service = ScheduleService(cron=CronScheduler(), store=store)
    worker = SimpleNamespace(heartbeat={'cron': '0 23 * * *', 'timezone': 'UTC'})
    assert register_heartbeats({'Worker': worker}, service) == (1, [])
    service.pause('hb_Worker')
    before = asdict(store.get_entry('hb_Worker'))
    cron = CronScheduler()
    restarted = ScheduleService(cron=cron, store=store)
    assert restarted.restore() == 0
    restarted.resume('hb_Worker')
    after = asdict(store.get_entry('hb_Worker'))
    assert after['id'] == before['id'] and after['created_at'] == before['created_at']
    assert after['origin_channel'] == before['origin_channel'] == 'heartbeat'
    assert after['run_count'] == 0
    marker = after['task'][HEARTBEAT_OWNER]
    assert marker['schema'] == before['task'][HEARTBEAT_OWNER]['schema']
    assert marker['effective_since'] >= before['task'][HEARTBEAT_OWNER]['effective_since']
    assert marker['changes'][-1]['action'] == 'resumed'
    assert marker['changes'][-1]['previous_status'] == 'paused'
    assert marker['changes'][-1]['status'] == 'active'
    assert cron.get_job('sched:hb_Worker').kwargs == {'entry_id': 'hb_Worker'}
    assert not cron.is_running
