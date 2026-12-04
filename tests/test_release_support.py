"""Release boundary checks: private auth, drift, actual ABI and no CLI starts."""
import io
import json
import hashlib
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from urllib.error import HTTPError

import pytest

from soulbot.server import release_support as release


KEY = 'private-release-key-' + 'a' * 32


def actual_shared_loader_digest(paths, environment):
    # Exercise the real loader without ever installing new keys into pytest's
    # process environment (delenv cannot track keys a third-party loader adds).
    code = '''
import hashlib, json, os, sys
sys.path.insert(0, sys.argv[1])
from soulbot.server.config import load_dotenv
for path in json.loads(sys.argv[2]):
    load_dotenv(path)
print(hashlib.sha256(os.environ.get('SOULBOT_API_KEY', '').encode()).hexdigest())
'''
    result = subprocess.run([sys.executable, '-B', '-X', 'utf8', '-c', code,
        str(Path(__file__).resolve().parents[1] / 'src'), json.dumps([str(path) for path in paths])],
        env=environment, capture_output=True, text=True, check=True)
    return result.stdout.strip()


class Opener:
    def __init__(self, body=b'{"ok":true}', exc=None):
        self.body, self.exc, self.requests = body, exc, []

    def open(self, req, timeout):
        self.requests.append((req, timeout))
        if self.exc:
            raise self.exc
        return io.BytesIO(self.body)


def test_private_get_uses_header_without_logging_secret():
    client = release.PrivateJsonClient('http://127.0.0.1:2026', api_key=KEY)
    opener = Opener()
    client._opener = opener
    assert client.get('/health') == {'ok': True}
    req, _ = opener.requests[0]
    assert req.method == 'GET' and req.get_header('Authorization') == 'Bearer ' + KEY
    assert KEY not in repr(client) and KEY not in req.full_url


def test_unicode_key_uses_ascii_basic_transport():
    import base64
    key = '私密' * 20
    client = release.PrivateJsonClient('http://localhost', api_key=key)
    opener = Opener()
    client._opener = opener
    assert client.get('/health') == {'ok': True}
    header = opener.requests[0][0].get_header('Authorization')
    assert header.isascii()
    assert base64.b64decode(header.split()[1]).decode('utf-8') == 'soulbot:' + key


@pytest.mark.parametrize('route', ['//evil.test/health', 'https://evil.test/', '/\\evil', '/health\r\nX: y'])
def test_get_refuses_credentials_to_unapproved_origin(route):
    client = release.PrivateJsonClient('http://127.0.0.1:2026', api_key=KEY)
    opener = Opener()
    client._opener = opener
    with pytest.raises(release.ReleaseCheckError, match='RELEASE_ROUTE_INVALID'):
        client.get(route)
    assert opener.requests == []


def test_redirect_is_disabled_even_for_same_origin():
    assert release._NoRedirect().redirect_request(None, None, 302, '', {}, 'http://evil.test') is None


@pytest.mark.parametrize('base', ['http://u:private@host', 'http://host?key=private', 'file:///tmp', 'http://host/path'])
def test_unsafe_base_rejects_without_echo(base):
    with pytest.raises(release.ReleaseCheckError) as info:
        release.PrivateJsonClient(base)
    assert str(info.value) == 'RELEASE_HTTP_CONFIG_INVALID'


@pytest.mark.parametrize('exception', [HTTPError('http://secret.example', 401, KEY, {}, io.BytesIO(KEY.encode())),
                                       ValueError(KEY)])
def test_private_get_does_not_export_error_body_or_headers(exception):
    client = release.PrivateJsonClient('http://localhost', api_key=KEY)
    client._opener = Opener(exc=exception)
    with pytest.raises(release.ReleaseCheckError) as info:
        client.get('/health')
    assert KEY not in str(info.value) and 'secret.example' not in str(info.value)


def test_response_budget():
    client = release.PrivateJsonClient('http://localhost', max_bytes=10)
    client._opener = Opener(b' ' * 11)
    with pytest.raises(release.ReleaseCheckError, match='RELEASE_RESPONSE_TOO_LARGE'):
        client.get('/health')


def test_auth_shared_precedence_interpolation_and_no_global_mutation(tmp_path, monkeypatch):
    shared, root = tmp_path / 'agents.env', tmp_path / 'root.env'
    shared.write_text('SHARED=' + KEY + '\nSOULBOT_API_KEY=${SHARED}\n', encoding='utf-8')
    root.write_text('SOULBOT_API_KEY=' + 'b' * 40 + '\n', encoding='utf-8')
    monkeypatch.delenv('SOULBOT_API_KEY', raising=False)
    assert release.private_api_key([shared, root], {}) == KEY
    assert release.private_api_key([shared, root], {'SOULBOT_API_KEY': 'c' * 40}) == 'c' * 40
    assert release.private_api_key([shared, root], {'SOULBOT_API_KEY': ''}) == ''
    assert 'SOULBOT_API_KEY' not in release.os.environ


def test_auth_agent_file_not_implicitly_loaded(tmp_path):
    (tmp_path / 'Soul_Agent').mkdir()
    (tmp_path / 'Soul_Agent/.env').write_text('SOULBOT_API_KEY=' + KEY, encoding='utf-8')
    assert release.private_api_key([tmp_path / '.env'], {}) == ''


@pytest.mark.parametrize('flag', ['1', 'TRUE', 't', 'yes', 'Y', '0', 'false', ' true '])
def test_auth_matches_actual_disabled_dotenv_loader(tmp_path, flag):
    shared = tmp_path / '.env'
    shared.write_text('SOULBOT_API_KEY=' + KEY + '\n', encoding='utf-8')
    initial = dict(release.os.environ)
    initial.pop('SOULBOT_API_KEY', None)
    initial['PYTHON_DOTENV_DISABLED'] = flag
    actual = actual_shared_loader_digest([tmp_path], initial)
    assert hashlib.sha256(release.private_api_key([shared], initial).encode()).hexdigest() == actual


def test_dotenv_disable_keeps_process_key_and_is_pinned(tmp_path):
    path = tmp_path / '.env'
    path.write_text('SOULBOT_API_KEY=' + KEY)
    assert release.private_api_key([path], {'SOULBOT_API_KEY': KEY, 'PYTHON_DOTENV_DISABLED': '1'}) == KEY
    assert release.config_fingerprints([path], {'PYTHON_DOTENV_DISABLED': '0'}) != release.config_fingerprints(
        [path], {'PYTHON_DOTENV_DISABLED': '1'})


def test_first_shared_layer_can_disable_following_layer(tmp_path):
    shared, root = tmp_path / 'shared', tmp_path / 'root'
    shared.mkdir()
    root.mkdir()
    (shared / '.env').write_text('PYTHON_DOTENV_DISABLED=1\n')
    (root / '.env').write_text('SOULBOT_API_KEY=' + KEY + '\n')
    initial = dict(release.os.environ)
    initial.pop('SOULBOT_API_KEY', None)
    initial.pop('PYTHON_DOTENV_DISABLED', None)
    assert actual_shared_loader_digest([shared, root], initial) == hashlib.sha256(b'').hexdigest()
    assert release.private_api_key([shared / '.env', root / '.env'], initial) == ''


def test_real_loader_comparison_leaves_parent_auth_settings_unchanged(tmp_path, monkeypatch):
    path = tmp_path / '.env'
    path.write_text('SOULBOT_API_KEY=' + KEY + '\nPYTHON_DOTENV_DISABLED=1\n')
    monkeypatch.setenv('SOULBOT_API_KEY', 'parent-private-key-' + 'p' * 40)
    monkeypatch.setenv('PYTHON_DOTENV_DISABLED', 'false')
    def parent_digest():
        return hashlib.sha256(json.dumps({key: release.os.environ.get(key) for key in
            ('SOULBOT_API_KEY', 'PYTHON_DOTENV_DISABLED')}, sort_keys=True).encode()).hexdigest()
    before = parent_digest()
    initial = dict(release.os.environ)
    initial.pop('SOULBOT_API_KEY', None)
    initial.pop('PYTHON_DOTENV_DISABLED', None)
    assert actual_shared_loader_digest([tmp_path], initial) == hashlib.sha256(KEY.encode()).hexdigest()
    assert parent_digest() == before


@pytest.mark.parametrize('key', ['short', 'a' * 32 + '\n', 'a' * 4097])
def test_invalid_auth_is_fail_closed_and_redacted(key):
    with pytest.raises(release.ReleaseCheckError, match='RELEASE_AUTH_CONFIG_INVALID'):
        release.private_api_key([], {'SOULBOT_API_KEY': key})


def test_auth_and_cors_late_environment_are_pinned_without_values(tmp_path):
    path = tmp_path / '.env'
    path.write_text('SOULBOT_API_KEY=' + KEY, encoding='utf-8')
    base = release.config_fingerprints([path], {})
    auth = release.config_fingerprints([path], {'SOULBOT_API_KEY': KEY})
    cors = release.config_fingerprints([path], {'SOULBOT_CORS_ORIGINS': 'https://example.test'})
    assert len({r['late_environment_sha256'] for r in [base, auth, cors]}) == 3
    assert KEY not in json.dumps(auth) and 'https://example.test' not in json.dumps(cors)
    assert base['dotenv_files'][str(path)]['exists'] is True
    path.unlink()
    assert release.config_fingerprints([path], {}) != base


def test_identity_rejects_directory_and_alias(tmp_path):
    with pytest.raises(release.ReleaseCheckError, match='NOT_REGULAR'):
        release.file_identity(tmp_path)
    original, alias = tmp_path / 'real', tmp_path / 'alias'
    original.write_bytes(b'content')
    try:
        alias.symlink_to(original)
    except OSError:
        pytest.skip('symlink privilege unavailable')
    with pytest.raises(release.ReleaseCheckError, match='ALIAS'):
        release.file_identity(alias)


def test_environment_identity_records_selected_embedded_runtime_not_global_codex(tmp_path, monkeypatch):
    import soulacp.binary
    bridge = tmp_path / 'codex-acp.cmd'
    bridge.write_text('shim')
    root = tmp_path / 'node_modules/@agentclientprotocol/codex-acp'
    native = root / 'node_modules/@openai/codex-win32-x64/vendor/codex.exe'
    native.parent.mkdir(parents=True)
    native.write_bytes(b'actual embedded binary')
    for package, name in [(root, '@agentclientprotocol/codex-acp'),
                          (root / 'node_modules/@openai/codex', '@openai/codex'),
                          (root / 'node_modules/@openai/codex-win32-x64', '@openai/codex-win32-x64')]:
        package.mkdir(parents=True, exist_ok=True)
        (package / 'package.json').write_text(json.dumps({'name': name, 'version': '1.2.3'}))
    monkeypatch.setattr(soulacp.binary, 'find_binary_in_environment',
                        lambda names, env: str(bridge) if names == ['codex-acp'] else None)
    monkeypatch.setattr(release.metadata, 'distributions', lambda: [])
    monkeypatch.setattr(release.util, 'find_spec', lambda name: None)
    monkeypatch.setattr(release.subprocess, 'run', lambda *a, **k: pytest.fail('No process may be started'))
    value = release.environment_identity({'CODEX_PATH': str(tmp_path / 'global-codex')})
    selected = [r for r in value['artifacts'] if r['role'] == 'embedded_codex_native']
    assert len(selected) == 1 and selected[0]['path'] == str(native)
    assert selected[0]['sha256'] == release.file_identity(native)['sha256']
    assert len(value['npm_packages']) == 3


def test_environment_identity_does_not_probe_the_platform_through_a_shell(monkeypatch):
    import soulacp.binary

    def denied(*args, **kwargs):
        pytest.fail('Environment identity must not start a platform probe')

    monkeypatch.setattr(release.platform, 'platform', denied)
    monkeypatch.setattr(release.subprocess, 'run', denied)
    monkeypatch.setattr(release.metadata, 'distributions', lambda: [])
    monkeypatch.setattr(release.util, 'find_spec', lambda name: None)
    monkeypatch.setattr(soulacp.binary, 'find_binary_in_environment', lambda *args: None)
    value = release.environment_identity({})
    assert value['python']['platform']
    assert value['python']['version']


def test_environment_identity_accepts_python_symlink_without_accepting_source_alias(tmp_path, monkeypatch):
    import soulacp.binary

    image = tmp_path / 'python-image'
    image.write_bytes(b'synthetic executable identity')
    entrypoint = tmp_path / 'python-entrypoint'
    try:
        entrypoint.symlink_to(image)
    except OSError:
        pytest.skip('symlink privilege unavailable')
    monkeypatch.setattr(release.sys, 'executable', str(entrypoint))
    monkeypatch.setattr(release.metadata, 'distributions', lambda: [])
    monkeypatch.setattr(release.util, 'find_spec', lambda name: None)
    monkeypatch.setattr(soulacp.binary, 'find_binary_in_environment', lambda *args: None)
    value = release.environment_identity({})
    assert value['python']['executable_entrypoint'] == str(entrypoint)
    assert value['python']['executable'] == release.file_identity(image)
    with pytest.raises(release.ReleaseCheckError, match='ALIAS'):
        release.file_identity(entrypoint)


def test_real_installed_private_abi_in_subprocess_does_not_change_parent_modules():
    import sys
    before = {name: id(value) for name, value in sys.modules.items() if name == 'lib' or name.startswith('lib.')}
    result = release.engine_abi_contract()
    assert result['status'] == 'PASS'
    assert set(result['contracts']) == {'_node_key', '_safe_name', '_cache_path_for', 'RunStore'}
    assert before == {name: id(value) for name, value in sys.modules.items() if name == 'lib' or name.startswith('lib.')}


def test_private_abi_failure_is_not_accepted_or_dumped(monkeypatch):
    monkeypatch.setattr(release.subprocess, 'run',
                        lambda *a, **k: SimpleNamespace(returncode=1, stdout=KEY, stderr=KEY))
    with pytest.raises(release.ReleaseCheckError, match='RELEASE_ENGINE_ABI_FAILED') as info:
        release.engine_abi_contract()
    assert KEY not in str(info.value)


@pytest.mark.parametrize('mutation', ['wrong_key', 'unsafe_stem', 'outside_cache'])
def test_private_abi_detects_incompatible_distribution_in_isolated_child(tmp_path, monkeypatch, mutation):
    package = tmp_path / 'soulrun'
    package.mkdir()
    (package / '__init__.py').write_text('from . import host\n')
    core = '''
from pathlib import Path
def _node_key(name, visit): return name if visit == 1 else name + '@v' + str(visit)
def _safe_name(name): return 'safe'
class RunStore:
 def __init__(self, root): self.root = root
 def node_cache_path(self, program, name, visit): return self.root / (name + str(visit))
def _cache_path_for(store, index, entry, visit):
 return store.node_cache_path(index['program']['name'], entry['name'], visit)
'''
    if mutation == 'wrong_key':
        core += '\ndef _node_key(name, visit): return name\n'
    if mutation == 'unsafe_stem':
        core += '\ndef _safe_name(name): return "../escape"\n'
    if mutation == 'outside_cache':
        core += '\ndef _cache_path_for(store, index, entry, visit): return store.root.parent / "escape"\n'
    (package / 'core.py').write_text(core)
    (package / 'host.py').write_text('from . import core\ndef engine(name): return core\n')
    monkeypatch.setattr(release.metadata, 'distribution', lambda name: SimpleNamespace(locate_file=lambda p: tmp_path))
    with pytest.raises(release.ReleaseCheckError, match='RELEASE_ENGINE_ABI_FAILED'):
        release.engine_abi_contract()
