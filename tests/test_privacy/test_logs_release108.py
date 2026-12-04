"""Synthetic privacy regressions for logs, ignore rules and real Hatch archives."""
from __future__ import annotations
from contextlib import closing

import json
import logging
import sqlite3
import tarfile
import tomllib
import zipfile
from pathlib import Path

import pathspec
import pytest

from soulbot.messaging.sqlite_store import SqliteMessageStore
from soulbot.scheduler.cron import CronScheduler
from soulbot.scheduler.schedule_service import ScheduleService

PROJECT = Path(__file__).resolve().parents[2]
CANARY = "SYNTHETIC108_SECRET_NEVER_REAL"


def test_schedule_admission_logs_only_bounded_trigger_kind(caplog):
    service = ScheduleService(CronScheduler())
    with caplog.at_level(logging.INFO, logger='soulbot.scheduler.schedule_service'):
        ack = service.add({'type': 'once', 'delay': 3600, 'api_key': CANARY,
                           'authorization': 'Bearer ' + CANARY,
                           'endpoint': 'https://synthetic:' + CANARY + '@example.invalid'},
                          task={'id': 'synthetic108', 'message': 'synthetic'})
    assert ack['status'] == 'active'
    assert CANARY not in caplog.text
    assert 'example.invalid' not in caplog.text
    assert 'Schedule created:' in caplog.text and 'OnceTrigger' in caplog.text
    assert service.get('synthetic108')['trigger_config']['api_key'] == CANARY


def test_real_integrity_diagnostic_does_not_disclose_path_or_schema(caplog, tmp_path):
    database = tmp_path / 'SYNTHETIC_PRIVATE_PERSON108' / 'private_messages.db'
    database.parent.mkdir()
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.execute('CREATE TABLE SYNTHETIC_PRIVATE_TABLE108 (v INTEGER CHECK(v > 0))')
        connection.execute('PRAGMA ignore_check_constraints=ON')
        connection.execute('INSERT INTO SYNTHETIC_PRIVATE_TABLE108 VALUES(-1)')
    with caplog.at_level(logging.WARNING, logger='soulbot.messaging.sqlite_store'):
        store = SqliteMessageStore(str(database))
    assert str(database) not in caplog.text
    assert 'SYNTHETIC_PRIVATE_PERSON108' not in caplog.text
    assert 'SYNTHETIC_PRIVATE_TABLE108' not in caplog.text
    assert 'integrity_check' in caplog.text and 'database_ref=' in caplog.text
    assert store.count() == 0


def test_integrity_error_keeps_safe_class_without_message(caplog, tmp_path, monkeypatch):
    database = tmp_path / 'SYNTHETIC_PRIVATE_PERSON108.db'

    class Connection(sqlite3.Connection):
        def execute(self, sql, *args):
            if sql == 'PRAGMA integrity_check':
                raise sqlite3.OperationalError(CANARY + str(database))
            return super().execute(sql, *args)

    def connect(_self):
        connection = sqlite3.connect(database, factory=Connection)
        connection.row_factory = sqlite3.Row
        return connection

    monkeypatch.setattr(SqliteMessageStore, '_connect', connect)
    with caplog.at_level(logging.WARNING, logger='soulbot.messaging.sqlite_store'):
        store = SqliteMessageStore(str(database))
    assert CANARY not in caplog.text and str(database) not in caplog.text
    assert database.name not in caplog.text
    assert 'OperationalError' in caplog.text and 'database_ref=' in caplog.text
    assert store.count() == 0


def test_healthy_integrity_remains_quiet(caplog, tmp_path):
    with caplog.at_level(logging.WARNING, logger='soulbot.messaging.sqlite_store'):
        store = SqliteMessageStore(str(tmp_path / 'healthy.db'))
    assert store.count() == 0
    assert 'integrity_check' not in caplog.text


PRIVATE_FILES = [
    'settings.json.bak', 'settings.json.backup', 'settings.json.backup-178',
    'private.backup-178/public.json',
    '.env', '.env.production', '.env.test', '.env.staging',
    'private.pem', 'private.key', 'private.p12', 'private.pfx', 'private.pkcs12',
    'id_rsa', 'id_ed25519', 'credentials.json', 'service-account-fixture.json', '.netrc',
    '.ssh/config', '.aws/credentials', '.azure/token.json', '.config/gcloud/credentials.db',
    '.codex/auth.json', '.claude/.credentials.json',
    'runtime.log', 'runtime.log.1', 'runtime.pid', 'messages.db', 'messages.db-wal',
    'messages.sqlite', 'messages.sqlite3', '_spans.jsonl', '_spans-20260101.jsonl.gz',
    '_acp_stream_trace.jsonl', '_acp_stream_trace.jsonl.1', '.execution_cache/cache.json',
]
PUBLIC_FILES = ['.env.example', '.env.sample', '.env.template', 'public_config.json',
                'data/lookup.json', 'auth.py', 'credentials.py', 'public.crt', 'algorithm.py']


@pytest.mark.parametrize('relative', ['.env.production', '.env.test', 'private.p12',
                                      '.ssh/config', '.aws/credentials', '_acp_stream_trace.jsonl.1'])
def test_ignore_protects_private_files(relative):
    spec = pathspec.GitIgnoreSpec.from_lines((PROJECT / '.gitignore').read_text().splitlines())
    assert spec.match_file('src/synthetic108/' + relative)


@pytest.mark.parametrize('relative', PUBLIC_FILES)
def test_ignore_keeps_exact_examples_and_ordinary_source(relative):
    spec = pathspec.GitIgnoreSpec.from_lines((PROJECT / '.gitignore').read_text().splitlines())
    assert not spec.match_file('src/synthetic108/' + relative)


@pytest.mark.parametrize('vcs_ignore_available', [False, True])
def test_real_wheel_and_sdist_exclude_private_files_without_relying_on_VCS(tmp_path, monkeypatch,
                                                                         vcs_ignore_available):
    from hatchling.build import build_sdist, build_wheel

    configuration = tomllib.loads((PROJECT / 'pyproject.toml').read_text())
    excludes = configuration.get('tool', {}).get('hatch', {}).get('build', {}).get('exclude', [])
    package = tmp_path / 'p'
    source = package / 'src/synthetic108'
    source.mkdir(parents=True)
    (source / '__init__.py').write_text('__version__ = "1.0.0"\n')
    for name in PRIVATE_FILES + PUBLIC_FILES:
        target = source / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(CANARY if name in PRIVATE_FILES else 'public placeholder')
    (package / 'pyproject.toml').write_text(
        '[build-system]\nrequires=["hatchling"]\nbuild-backend="hatchling.build"\n'
        '[project]\nname="synthetic108"\nversion="1.0.0"\n'
        '[tool.hatch.build]\nexclude=' + json.dumps(excludes) + '\n'
        '[tool.hatch.build.targets.wheel]\npackages=["src/synthetic108"]\n'
        '[tool.hatch.build.targets.sdist]\ninclude=["/src"]\n')
    if vcs_ignore_available:
        (package / '.gitignore').write_bytes((PROJECT / '.gitignore').read_bytes())
    monkeypatch.chdir(package)
    wheel = package / 'dist' / build_wheel(str(package / 'dist'))
    sdist = package / 'dist' / build_sdist(str(package / 'dist'))
    with zipfile.ZipFile(wheel) as archive:
        wheel_members = archive.namelist()
        assert all(CANARY.encode() not in archive.read(name) for name in wheel_members)
    with tarfile.open(sdist) as archive:
        sdist_members = archive.getnames()
        for member in archive.getmembers():
            if member.isfile():
                assert CANARY.encode() not in archive.extractfile(member).read()
    for name in PRIVATE_FILES:
        assert 'synthetic108/' + name not in wheel_members
        assert 'synthetic108-1.0.0/src/synthetic108/' + name not in sdist_members
    for name in PUBLIC_FILES:
        assert 'synthetic108/' + name in wheel_members
        assert 'synthetic108-1.0.0/src/synthetic108/' + name in sdist_members
