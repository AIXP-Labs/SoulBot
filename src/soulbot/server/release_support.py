"""Read-only release checks. Secrets remain in memory, never in receipts/errors.

These helpers do not load Agent dotenv into the server's authentication scope,
spawn a provider, install dependencies, or operate a runtime owner.
"""
from __future__ import annotations

import base64
import hashlib
from importlib import metadata, util
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
from typing import Mapping, Sequence
from urllib import error, parse, request

LATE_CONFIG_KEYS = (
    'CLI_NAME', 'CLAUDE_CLI', 'CODEX_CLI', 'OPENCODE_CLI', 'GEMINI_CLI',
    'OPENCLAW_CLI', 'CODEX_MODEL', 'ACP_ENABLE_FALLBACK', 'ENABLE_FALLBACK',
    'TELEGRAM_BOT_TOKEN', 'SOULBOT_API_KEY', 'SOULBOT_CORS_ORIGINS',
    'PYTHON_DOTENV_DISABLED',
)


class ReleaseCheckError(RuntimeError):
    """Only fixed diagnostic codes cross the public release boundary."""


def file_identity(path: Path) -> dict:
    """Hash ordinary files without dumping their content or following aliases."""
    path = Path(path).absolute()
    for part in (path, *path.parents):
        if part.is_symlink() or (part.exists() and getattr(part.lstat(), 'st_file_attributes', 0) & 0x400):
            raise ReleaseCheckError('RELEASE_FILE_ALIAS')
    if not path.exists():
        return {'path': str(path), 'exists': False, 'sha256': None, 'bytes': None}
    if not path.is_file():
        raise ReleaseCheckError('RELEASE_FILE_NOT_REGULAR')
    before = path.stat()
    digest = hashlib.sha256()
    with path.open('rb') as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b''):
            digest.update(chunk)
    after = path.stat()
    if (before.st_ino, before.st_dev, before.st_size, before.st_mtime_ns) != (
            after.st_ino, after.st_dev, after.st_size, after.st_mtime_ns):
        raise ReleaseCheckError('RELEASE_FILE_CHANGED')
    return {'path': str(path), 'exists': True, 'sha256': digest.hexdigest(), 'bytes': after.st_size}


def config_fingerprints(paths: Sequence[Path], environment: Mapping[str, str] | None = None) -> dict:
    """Pin config bytes plus late environment, including API auth and CORS.

    Only the combined digest is public. This is an integrity receipt, not an
    authentication policy decision or proof of a running process's environment.
    """
    environment = os.environ if environment is None else environment
    values = {key: environment.get(key) for key in LATE_CONFIG_KEYS}
    encoded = json.dumps(values, sort_keys=True, ensure_ascii=True).encode('utf-8')
    return {
        'dotenv_files': {str(Path(p).absolute()): file_identity(p) for p in paths},
        'late_environment_keys': list(LATE_CONFIG_KEYS),
        'late_environment_sha256': hashlib.sha256(encoded).hexdigest(),
    }


def private_api_key(shared_dotenv_paths: Sequence[Path], environment: Mapping[str, str] | None = None) -> str:
    """Mirror override=False shared dotenv layering; never include Agent env.

    Caller passes shared files in actual CLI load order (agents/.env, root/.env).
    Interpolation sees the preceding layers as python-dotenv override=False does.
    No process-global environment mutation is used.
    """
    from dotenv.main import DotEnv
    from dotenv.variables import parse_variables

    effective = dict(os.environ if environment is None else environment)
    try:
        # python-dotenv's load_dotenv checks this before loading each shared
        # file. Preserve a key already present in the process environment.
        for path in shared_dotenv_paths:
            if effective.get('PYTHON_DOTENV_DISABLED', '').casefold() in {'1', 'true', 't', 'yes', 'y'}:
                break
            if not file_identity(path)['exists']:
                continue
            resolved = {}
            for key, value in DotEnv(path, interpolate=False).parse():
                if value is None:
                    continue
                scope = dict(resolved, **effective)
                resolved[key] = ''.join(atom.resolve(scope) for atom in parse_variables(value))
            for key, value in resolved.items():
                effective.setdefault(key, value)
        key = effective.get('SOULBOT_API_KEY', '')
        if key and (not 32 <= len(key) <= 4096 or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in key)):
            raise ReleaseCheckError('RELEASE_AUTH_CONFIG_INVALID')
        return key
    except ReleaseCheckError:
        raise
    except Exception:
        raise ReleaseCheckError('RELEASE_AUTH_CONFIG_UNREADABLE') from None


class _NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Even a same-origin redirect is unexpected for the fixed JSON APIs.
        # Never allow urllib to forward a private Authorization header.
        return None


class PrivateJsonClient:
    """GET-only client: exact origin, no proxies, redirects, cookies or body logs."""

    def __init__(self, base_url: str, *, api_key: str = '', timeout: float = 10,
                 max_bytes: int = 4 * 1024 * 1024):
        try:
            parts = parse.urlsplit(base_url)
            if (parts.scheme not in {'http', 'https'} or not parts.hostname or parts.username is not None
                    or parts.password is not None or parts.query or parts.fragment or parts.path not in {'', '/'}):
                raise ValueError
            _ = parts.port
            if api_key and (not 32 <= len(api_key) <= 4096
                            or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in api_key)):
                raise ValueError
            if timeout <= 0 or not 0 < max_bytes <= 32 * 1024 * 1024:
                raise ValueError
        except Exception:
            raise ReleaseCheckError('RELEASE_HTTP_CONFIG_INVALID') from None
        self._base = base_url.rstrip('/')
        self._key = api_key
        self._timeout = timeout
        self._max_bytes = max_bytes
        self._opener = request.build_opener(request.ProxyHandler({}), _NoRedirect())

    def __repr__(self):
        return f'{type(self).__name__}(authenticated={bool(self._key)})'

    def get(self, route: str):
        try:
            parts = parse.urlsplit(route)
            if (not route.startswith('/') or route.startswith('//') or parts.scheme or parts.netloc
                    or parts.fragment or any(c in route for c in '\r\n\\')):
                raise ReleaseCheckError('RELEASE_ROUTE_INVALID')
            headers = {'Accept': 'application/json'}
            if self._key:
                if self._key.isascii():
                    headers['Authorization'] = 'Bearer ' + self._key
                else:
                    headers['Authorization'] = 'Basic ' + base64.b64encode(
                        ('soulbot:' + self._key).encode('utf-8')).decode('ascii')
            req = request.Request(self._base + route, headers=headers, method='GET')
            with self._opener.open(req, timeout=self._timeout) as response:
                raw = response.read(self._max_bytes + 1)
                if len(raw) > self._max_bytes:
                    raise ReleaseCheckError('RELEASE_RESPONSE_TOO_LARGE')
                return json.loads(raw)
        except ReleaseCheckError:
            raise
        except error.HTTPError as exc:
            # Do not read/log potentially sensitive error bodies or URLs.
            raise ReleaseCheckError(f'RELEASE_HTTP_STATUS_{int(exc.code)}') from None
        except Exception:
            raise ReleaseCheckError('RELEASE_HTTP_FAILED') from None


def _npm_identity(root: Path) -> dict:
    package = root / 'package.json'
    identity = file_identity(package)
    if not identity['exists']:
        return identity
    data = json.loads(package.read_text(encoding='utf-8'))
    return {**identity, 'name': data.get('name'), 'version': data.get('version'),
            'dependencies': data.get('dependencies', {}),
            'optional_dependencies': data.get('optionalDependencies', {})}


def _kernel_identity() -> str:
    """Read kernel identity directly; platform.platform may launch Windows ver."""
    windows_version = getattr(sys, 'getwindowsversion', None)
    if windows_version is not None:
        version = windows_version()
        return f'{sys.platform}-{version.major}.{version.minor}.{version.build}'
    uname = getattr(os, 'uname', None)
    if uname is not None:
        value = uname()
        return f'{value.sysname}-{value.release}-{value.machine}'
    return sys.platform


def environment_identity(environment: Mapping[str, str] | None = None) -> dict:
    """Installed identities without invoking a CLI or reading auth/config stores.

    This records actual installed package versions and critical raw artifacts.
    It does not claim that versions alone reconstruct local edits or credentials.
    """
    from soulacp.binary import find_binary_in_environment

    environment = os.environ if environment is None else environment
    try:
        executable_image = Path(sys.executable).resolve(strict=True)
    except (OSError, RuntimeError):
        raise ReleaseCheckError('RELEASE_PYTHON_EXECUTABLE_UNREADABLE') from None
    distributions = []
    for dist in sorted(metadata.distributions(), key=lambda d: (d.metadata['Name'] or '').lower()):
        name = dist.metadata['Name']
        receipts = []
        for entry in dist.files or []:
            if str(entry).endswith(('.dist-info/METADATA', '.dist-info/RECORD', '.dist-info/direct_url.json')):
                # direct_url may carry credentials; only its raw digest is read.
                receipts.append(file_identity(Path(dist.locate_file(entry))))
        distributions.append({'name': name, 'version': dist.version, 'receipts': receipts})
    artifacts = []
    for module in ('soulacp', 'soulacp.binary', 'soulacp.adapters.codex_client',
                   'soulacp.adapters.base_client', 'soulrun', 'soulrun.host', 'soulrun._engine'):
        spec = util.find_spec(module)
        if spec and spec.origin:
            artifacts.append({'role': module, **file_identity(Path(spec.origin))})
    npm_packages = []
    bridge = find_binary_in_environment(['codex-acp'], environment)
    if bridge:
        path = Path(bridge)
        artifacts.append({'role': 'codex_acp_launcher', **file_identity(path)})
        root = path.parent / 'node_modules/@agentclientprotocol/codex-acp'
        if (root / 'package.json').is_file():
            npm_packages.append(_npm_identity(root))
            for entry in sorted((root / 'dist').rglob('*.js')):
                artifacts.append({'role': 'codex_acp_javascript', **file_identity(entry)})
            embedded = root / 'node_modules/@openai/codex'
            npm_packages.append(_npm_identity(embedded))
            for entry in sorted((embedded / 'bin').glob('*.js')):
                artifacts.append({'role': 'embedded_codex_launcher', **file_identity(entry)})
            # npm places the selected platform package beside @openai/codex.
            for package in sorted(embedded.parent.glob('codex-*')):
                if not package.is_dir():
                    continue
                npm_packages.append(_npm_identity(package))
                for entry in sorted(package.rglob('*')):
                    if entry.is_file() and (entry.name in {'codex', 'codex.exe', 'rg', 'rg.exe'}):
                        artifacts.append({'role': 'embedded_codex_native', **file_identity(entry)})
    node = find_binary_in_environment(['node'], environment)
    if node:
        artifacts.append({'role': 'node_executable', **file_identity(Path(node))})
    # Engine code is vendored inside the wheel; package version alone misses edits.
    soulrun = util.find_spec('soulrun')
    if soulrun and soulrun.origin:
        engine = Path(soulrun.origin).parent / 'soulrun_aiap'
        for entry in sorted(engine.rglob('*')):
            if entry.is_file() and (entry.suffix == '.py' or entry.name.endswith('.aisop.json')):
                artifacts.append({'role': 'embedded_soulrun_engine', **file_identity(entry)})
    profile = environment.get('SOULBOT_CODEX_RUNTIME_PROFILE')
    if profile:
        # No profile JSON, HOME/config/auth content, or command text is exported.
        artifacts.append({'role': 'private_runtime_profile', **file_identity(Path(profile))})
        value = json.loads(Path(profile).read_text(encoding='utf-8-sig'))
        for role in ('cli', 'helper', 'node'):
            component = value.get(role)
            if isinstance(component, dict) and isinstance(component.get('path'), str):
                artifacts.append({'role': 'profile_' + role, **file_identity(Path(component['path']))})
        for component in value.get('files', []):
            if isinstance(component, dict) and isinstance(component.get('path'), str):
                artifacts.append({'role': 'profile_component', **file_identity(Path(component['path']))})
    override = environment.get('CODEX_PATH')
    if override and Path(override).is_absolute():
        artifacts.append({'role': 'codex_path_override', **file_identity(Path(override))})
    return {'schema': 'soulbot.release_environment.v1', 'python': {
        'version': platform.python_version(), 'implementation': platform.python_implementation(),
        'platform': _kernel_identity(),
        # POSIX venvs normally select Python through a symlink. Only this
        # runtime-owned entrypoint is resolved; source/SDK aliases stay denied.
        'executable_entrypoint': str(Path(sys.executable).absolute()),
        'executable': file_identity(executable_image)},
        'distributions': distributions, 'npm_packages': npm_packages, 'artifacts': artifacts,
        'limits': ['identity manifest; no credential or model execution attestation',
                   'unlisted optional CLI providers are not qualified by this manifest']}


def engine_abi_contract(*, timeout: float = 30) -> dict:
    """Probe the actual wheel in a fresh interpreter; never purge caller modules."""
    code = r'''
import hashlib, inspect, json, re, tempfile
from pathlib import Path
from soulrun import host
core = host.engine('lib.engine_core')
with tempfile.TemporaryDirectory(prefix='soulbot-abi-') as directory:
    root = Path(directory)
    store = core.RunStore(root)
    for name in ('Start', 'NLU', 'parent/中文', 'A' * 180):
        stem = core._safe_name(name)
        assert isinstance(stem, str) and re.fullmatch(r'[A-Za-z0-9_.-]+', stem) and len(stem) <= 100
    assert core._node_key('NLU', 1) == 'NLU'
    assert core._node_key('NLU', 2) == 'NLU@v2'
    index = {'program': {'name': 'probe'}}
    entry = {'name': 'NLU', 'kind': 'business'}
    for visit in (1, 2):
        actual = core._cache_path_for(store, index, entry, visit)
        assert isinstance(actual, Path) and actual.resolve().is_relative_to(root.resolve())
        assert actual == store.node_cache_path('probe', 'NLU', visit)
    path = Path(core.__file__)
    print(json.dumps({'status': 'PASS', 'module': str(path),
        'module_sha256': hashlib.sha256(path.read_bytes()).hexdigest(),
        'contracts': {name: str(inspect.signature(getattr(core, name))) for name in
            ('_node_key', '_safe_name', '_cache_path_for', 'RunStore')},
        'scope': 'Host inline publication required private ABI; no provider or model started'}))
'''
    # A child avoids Engine name clashes introduced by unrelated test fixtures.
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE='1', PYTHONUTF8='1')
    # -I excludes user-site wheels; explicitly admit the installed distribution
    # root rather than inheriting cwd/PYTHONPATH or the caller's engine aliases.
    installed_root = str(Path(metadata.distribution('soulrun').locate_file('')).resolve())
    code = 'import sys\nsys.path.insert(0, ' + repr(installed_root) + ')\n' + code
    try:
        result = subprocess.run([sys.executable, '-B', '-I', '-X', 'utf8', '-c', code],
                                capture_output=True, text=True, encoding='utf-8', timeout=timeout, env=env)
        if result.returncode:
            raise ReleaseCheckError('RELEASE_ENGINE_ABI_FAILED')
        value = json.loads(result.stdout)
        if value.get('status') != 'PASS':
            raise ReleaseCheckError('RELEASE_ENGINE_ABI_FAILED')
        return value
    except ReleaseCheckError:
        raise
    except Exception:
        raise ReleaseCheckError('RELEASE_ENGINE_ABI_FAILED') from None
