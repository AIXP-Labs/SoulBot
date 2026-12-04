"""Slow target preparation cannot own unrelated Agent admission; commit stays fenced."""
import asyncio
import json
from pathlib import Path
import threading

from httpx2 import ASGITransport, AsyncClient
import pytest

from soulbot.agents import BaseAgent
from soulbot.events import Content, Event, Part
from soulbot.server import api_server, store_client
from soulbot.server.routes import agents as agent_routes
from soulbot.server.routes import stores as store_routes
from soulbot.sessions import InMemorySessionService


class OtherAgent(BaseAgent):
    async def _run_async_impl(self, ctx):
        yield Event(author=self.name, content=Content(role='model', parts=[Part(text='other complete')]))


def make_entry(root, name='Installer63'):
    path = root / name
    path.mkdir()
    (path / 'agent.py').write_text(
        f"from soulbot.agents import LlmAgent\nroot_agent=LlmAgent(name='{name}',model='fixture63',instruction='No model calls.')\n",
        encoding='utf-8')
    return path


def package(path):
    path.mkdir(parents=True)
    entry = 'aisp.aisop.json' if path.name.endswith('_aisp') else 'main.aisop.json'
    (path / entry).write_text(json.dumps([{'role': 'system', 'content': {'protocol': 'AISP V1.0.0'}}]), encoding='utf-8')


async def setup(tmp_path, monkeypatch):
    make_entry(tmp_path)
    ready, release = threading.Event(), threading.Event()
    calls = []

    def download(url, dest, **kwargs):
        calls.append(dest)
        ready.set()
        assert release.wait(10), 'STAGE_FIXTURE_NOT_RELEASED'
        package(dest)
        return 1

    monkeypatch.setattr(api_server, 'download_store_dir', download)
    def no_network(*args, **kwargs):
        raise AssertionError('Real network disabled in package admission controls')
    monkeypatch.setattr(store_client, 'read_url_bytes', no_network)
    app = api_server.create_app(agents_dir=tmp_path,
        agents={'Other63': OtherAgent(name='Other63')},
        session_service=InMemorySessionService(), dev_ui=False)
    await app.state.soulbot_run_manager.start()
    return app, ready, release, calls


async def submit_other(client):
    assert (await client.post('/apps/Other63/users/u/sessions', json={'session_id': 'other'})).status_code == 200
    return await client.post('/runs', json={'app_name': 'Other63', 'user_id': 'u', 'session_id': 'other',
                                          'new_message': {'parts': [{'text': 'constant only'}]}})


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['aiap', 'aisp'])
async def test_slow_target_download_does_not_hold_unrelated_run_admission(tmp_path, monkeypatch, kind):
    app, ready, release, calls = await setup(tmp_path, monkeypatch)
    install = other = None
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
            install = asyncio.create_task(client.post('/' + kind + '-store/install', json={
                'program' if kind == 'aiap' else 'skill': 'new63_' + kind,
                'agent_name': 'Installer63', 'repo': 'o/r'}))
            assert await asyncio.to_thread(ready.wait, 3)
            other = asyncio.create_task(submit_other(client))
            done, _ = await asyncio.wait({other}, timeout=1)
            assert other in done, 'Unrelated Agent admission waited for a remote package download'
            assert other.result().status_code == 202
            assert (await client.get('/health')).status_code == 200
            assert not app.state.soulbot_runtime.agent_mutation_lock.locked()
            assert app.state.soulbot_runtime.package_mutation_lock.locked()
            release.set()
            assert (await install).status_code == 200
        assert len(calls) == 1
        assert (tmp_path / 'Installer63' / kind / ('new63_' + kind)).is_dir()
        assert list(tmp_path.glob('.soulbot-store-stage-*')) == []
    finally:
        release.set()
        await asyncio.gather(*(t for t in (install, other) if t is not None), return_exceptions=True)
        await app.state.soulbot_run_manager.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize('change', ['reload', 'delete', 'delete_recreate'])
async def test_changed_target_is_not_recreated_or_published_to_a_new_registered_owner(tmp_path, monkeypatch, change):
    app, ready, release, _ = await setup(tmp_path, monkeypatch)
    install = None
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
            install = asyncio.create_task(client.post('/aisp-store/install', json={
                'skill': 'new63_aisp', 'agent_name': 'Installer63', 'repo': 'o/r'}))
            assert await asyncio.to_thread(ready.wait, 3)
            if change == 'reload':
                changed = await asyncio.wait_for(client.post('/agents/Installer63/reload'), 3)
            else:
                changed = await asyncio.wait_for(client.delete('/agents/Installer63'), 3)
                if change == 'delete_recreate':
                    def scaffold(name, template, root):
                        return make_entry(Path(root), name)
                    monkeypatch.setattr(agent_routes, 'scaffold_agent', scaffold)
                    assert (await client.post('/agents/create', json={'name': 'Installer63', 'template': 'basic'})).status_code == 200
            assert changed.status_code == 200, changed.json()
            release.set()
            response = await install
            assert response.status_code == 409 and response.json()['detail']['code'] == 'AGENT_RESOURCE_OWNER_CHANGED'
        assert not (tmp_path / 'Installer63/aisp/new63_aisp').exists()
        assert (tmp_path / 'Installer63').exists() is (change != 'delete')
        assert list(tmp_path.glob('.soulbot-store-stage-*')) == []
    finally:
        release.set()
        if install is not None:
            await asyncio.gather(install, return_exceptions=True)
        await app.state.soulbot_run_manager.shutdown()


@pytest.mark.asyncio
async def test_cancelled_preparation_drains_without_target_publication_or_agent_lock(tmp_path, monkeypatch):
    app, ready, release, _ = await setup(tmp_path, monkeypatch)
    install = None
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
            install = asyncio.create_task(client.post('/aisp-store/install', json={
                'skill': 'new63_aisp', 'agent_name': 'Installer63', 'repo': 'o/r'}))
            assert await asyncio.to_thread(ready.wait, 3)
            install.cancel()
            await asyncio.sleep(.02)
            assert not install.done() and app.state.soulbot_runtime.package_mutation_lock.locked()
            assert not app.state.soulbot_runtime.agent_mutation_lock.locked()
            assert (await asyncio.wait_for(submit_other(client), 3)).status_code == 202
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await install
        assert not (tmp_path / 'Installer63/aisp/new63_aisp').exists()
        assert list(tmp_path.glob('.soulbot-store-stage-*')) == []
    finally:
        release.set()
        if install is not None:
            await asyncio.gather(install, return_exceptions=True)
        await app.state.soulbot_run_manager.shutdown()


def test_failed_publication_restores_original_package_and_owned_stage_cleanup(tmp_path, monkeypatch):
    staging = store_client.create_store_staging_root(tmp_path)
    staged = staging / 'new63_aisp'
    package(staged)
    dest = tmp_path / 'Installer63/aisp/new63_aisp'
    dest.mkdir(parents=True)
    (dest / 'old.txt').write_text('preserve', encoding='utf-8')
    original = Path.rename

    def rename(path, target):
        if path == staged:
            raise OSError('synthetic atomic publication failure')
        return original(path, target)

    monkeypatch.setattr(Path, 'rename', rename)
    with pytest.raises(OSError):
        store_client.publish_staged_store_dir(staged, dest, staging_root=staging, allowed_root=tmp_path, overwrite=True)
    assert (dest / 'old.txt').read_text(encoding='utf-8') == 'preserve'
    assert sorted(p.name for p in dest.iterdir()) == ['old.txt']
    assert list(dest.parent.glob('.new63_aisp.backup-*')) == []
    store_client.cleanup_store_staging_root(staging, allowed_root=tmp_path)
    assert not staging.exists()


def test_unknown_staging_cleanup_is_refused_without_deleting_files(tmp_path):
    foreign = tmp_path / 'unowned'
    foreign.mkdir()
    (foreign / 'keep').write_text('preserve', encoding='utf-8')
    with pytest.raises(store_client.StoreValidationError):
        store_client.cleanup_store_staging_root(foreign, allowed_root=tmp_path)
    assert (foreign / 'keep').read_text(encoding='utf-8') == 'preserve'


@pytest.mark.asyncio
async def test_commit_cancellation_drains_one_publication_and_then_cleans_only_stage(tmp_path, monkeypatch):
    app, ready, release, _ = await setup(tmp_path, monkeypatch)
    commit_started, commit_release = threading.Event(), threading.Event()
    original = store_routes.publish_staged_store_dir
    commits = []

    def commit(*args, **kwargs):
        commit_started.set()
        assert commit_release.wait(10)
        commits.append('commit')
        return original(*args, **kwargs)

    monkeypatch.setattr(store_routes, 'publish_staged_store_dir', commit)
    install = None
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
            install = asyncio.create_task(client.post('/aisp-store/install', json={
                'skill': 'new63_aisp', 'agent_name': 'Installer63', 'repo': 'o/r'}))
            assert await asyncio.to_thread(ready.wait, 3)
            release.set()
            assert await asyncio.to_thread(commit_started.wait, 3)
            install.cancel()
            await asyncio.sleep(.02)
            assert not install.done() and app.state.soulbot_runtime.agent_mutation_lock.locked()
            commit_release.set()
            with pytest.raises(asyncio.CancelledError):
                await install
        assert commits == ['commit']
        assert (tmp_path / 'Installer63/aisp/new63_aisp/aisp.aisop.json').is_file()
        assert list(tmp_path.glob('.soulbot-store-stage-*')) == []
    finally:
        release.set()
        commit_release.set()
        if install is not None:
            await asyncio.gather(install, return_exceptions=True)
        await app.state.soulbot_run_manager.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize('change', ['invalid_stage', 'destination_appeared'])
async def test_prepared_package_failure_cannot_overwrite_new_or_original_target(tmp_path, monkeypatch, change):
    app, ready, release, calls = await setup(tmp_path, monkeypatch)
    install = None
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
            install = asyncio.create_task(client.post('/aisp-store/install', json={
                'skill': 'new63_aisp', 'agent_name': 'Installer63', 'repo': 'o/r'}))
            assert await asyncio.to_thread(ready.wait, 3)
            dest = tmp_path / 'Installer63/aisp/new63_aisp'
            if change == 'invalid_stage':
                def reject_stage(*args, **kwargs):
                    raise store_client.StoreClientError('synthetic invalid prepared package')
                monkeypatch.setattr(store_routes, 'publish_staged_store_dir', reject_stage)
            else:
                dest.mkdir(parents=True)
                (dest / 'keep.txt').write_text('different writer', encoding='utf-8')
            release.set()
            response = await install
            assert response.status_code == (502 if change == 'invalid_stage' else 409)
        assert len(calls) == 1 and list(tmp_path.glob('.soulbot-store-stage-*')) == []
        if change == 'invalid_stage':
            assert not dest.exists()
        else:
            assert sorted(p.name for p in dest.iterdir()) == ['keep.txt']
            assert (dest / 'keep.txt').read_text(encoding='utf-8') == 'different writer'
    finally:
        release.set()
        if install is not None:
            await asyncio.gather(install, return_exceptions=True)
        await app.state.soulbot_run_manager.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize('cancel', [False, True])
async def test_old_backup_collection_is_outside_agent_lock_and_cancelled_cleanup_drains(tmp_path, monkeypatch, cancel):
    app, _ready, release, _calls = await setup(tmp_path, monkeypatch)
    dest = tmp_path / 'Installer63/aisp/new63_aisp'
    dest.mkdir(parents=True)
    (dest / 'old.txt').write_text('old package', encoding='utf-8')
    collection_started, collection_release = threading.Event(), threading.Event()
    original = store_routes.cleanup_retired_store_backup
    collected = []

    def collect(backup, **kwargs):
        collected.append(backup.path)
        collection_started.set()
        assert collection_release.wait(10)
        return original(backup, **kwargs)

    monkeypatch.setattr(store_routes, 'cleanup_retired_store_backup', collect)
    install = None
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
            release.set()
            install = asyncio.create_task(client.post('/aisp-store/install', json={
                'skill': 'new63_aisp', 'agent_name': 'Installer63', 'repo': 'o/r', 'overwrite': True}))
            assert await asyncio.to_thread(collection_started.wait, 3)
            assert not app.state.soulbot_runtime.agent_mutation_lock.locked()
            assert not install.done() and (dest / 'aisp.aisop.json').is_file()
            assert (collected[0] / 'old.txt').read_text(encoding='utf-8') == 'old package'
            assert (await asyncio.wait_for(submit_other(client), 3)).status_code == 202
            if cancel:
                install.cancel()
                await asyncio.sleep(.02)
                assert not install.done()
            collection_release.set()
            if cancel:
                with pytest.raises(asyncio.CancelledError):
                    await install
            else:
                assert (await install).status_code == 200
        assert len(collected) == 1 and not collected[0].exists()
        assert (dest / 'aisp.aisop.json').is_file()
        assert list(tmp_path.glob('.soulbot-store-stage-*')) == []
    finally:
        release.set()
        collection_release.set()
        if install is not None:
            await asyncio.gather(install, return_exceptions=True)
        await app.state.soulbot_run_manager.shutdown()


def test_replaced_retired_backup_is_not_recursively_deleted(tmp_path):
    staging = store_client.create_store_staging_root(tmp_path)
    staged = staging / 'new63_aisp'
    package(staged)
    dest = tmp_path / 'Installer63/aisp/new63_aisp'
    dest.mkdir(parents=True)
    (dest / 'old.txt').write_text('old package', encoding='utf-8')
    retired = store_client.publish_staged_store_dir(staged, dest, staging_root=staging, allowed_root=tmp_path, overwrite=True)
    assert retired is not None
    original = retired.path.with_name('saved-original')
    retired.path.rename(original)
    retired.path.mkdir()
    (retired.path / 'keep').write_text('foreign replacement', encoding='utf-8')
    with pytest.raises(store_client.StoreValidationError):
        store_client.cleanup_retired_store_backup(retired, allowed_root=tmp_path)
    assert (retired.path / 'keep').read_text(encoding='utf-8') == 'foreign replacement'
    assert (original / 'old.txt').read_text(encoding='utf-8') == 'old package'
    store_client.cleanup_store_staging_root(staging, allowed_root=tmp_path)
