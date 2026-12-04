"""Cold-import controls for the CLI's shared dotenv source boundary."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest
import soulbot


_PACKAGE = Path(soulbot.__file__).resolve().parent
_SOURCE_MARKER = '[project]\nname = "soulbot"\n'
_LAYOUTS = {
    "source": "checkout/src",
    "windows_wheel": "venv/Lib/site-packages",
    "posix_wheel": "venv/lib/python3.12/site-packages",
}
_KEYS = (
    "SOULBOT136_SOURCE_ONLY",
    "SOULBOT136_SHARED_ONLY",
    "SOULBOT136_SHARED_OVER_SOURCE",
    "SOULBOT136_PROCESS_OVER_ALL",
    "SOULBOT136_CWD_ONLY",
)

# Install the guards before importing the copied package. This child neither
# starts a CLI command nor permits transport, native launches or credential I/O.
_CHILD = r'''
import json, os, sys
from pathlib import Path

package_root, agents, allowed_json = sys.argv[1:]
allowed = set(json.loads(allowed_json))
probes = set()

def path_key(path):
    return os.path.normcase(os.path.abspath(os.fsdecode(path)))

def check_path(path):
    if not isinstance(path, (str, bytes, os.PathLike)):
        return
    name = os.path.basename(os.fsdecode(path))
    if name == '.env':
        key = path_key(path)
        probes.add(key)
        if key not in allowed:
            raise AssertionError('CLI probed an unverified dotenv source')
    if name in {'auth.json', 'credentials.json', '.credentials.json', '.netrc'}:
        raise AssertionError('Cold dotenv control attempted credential I/O')

def audit(event, args):
    if event in {'subprocess.Popen', 'os.system', 'os.startfile', 'os.exec',
                 'os.posix_spawn', 'socket.connect', 'socket.bind'}:
        raise AssertionError('Cold dotenv control attempted external/native action: ' + event)
    if event == 'open':
        check_path(args[0])

sys.addaudithook(audit)
real_stat, real_lstat = os.stat, os.lstat
def checked_stat(path, *args, **kwargs):
    check_path(path)
    return real_stat(path, *args, **kwargs)
def checked_lstat(path, *args, **kwargs):
    check_path(path)
    return real_lstat(path, *args, **kwargs)
os.stat, os.lstat = checked_stat, checked_lstat

import soulbot.cli as cli
origin = Path(cli.__file__).absolute()
expected = Path(package_root).absolute() / 'soulbot' / 'cli.py'
assert origin == expected, (origin, expected)
cli._load_dotenv_hierarchical(agents)
keys = json.loads(os.environ['SOULBOT136_KEYS'])
print(json.dumps({'origin': str(origin), 'values': {k: os.environ.get(k) for k in keys},
                  'dotenv_probes': sorted(probes)}))
'''


def _layout(tmp_path: Path, layout: str, marker: str | None = _SOURCE_MARKER):
    package_root = tmp_path / _LAYOUTS[layout]
    shutil.copytree(
        _PACKAGE,
        package_root / "soulbot",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".env", ".env.*"),
    )
    # This is precisely the old unconditional parents[2] fallback. Even a wheel
    # ancestor with a matching project marker must not become a source checkout.
    fallback = package_root.parent
    if marker is not None:
        (fallback / "pyproject.toml").write_text(marker, encoding="utf-8")
    (fallback / ".env").write_text(
        "SOULBOT136_SOURCE_ONLY=source\n"
        "SOULBOT136_SHARED_OVER_SOURCE=source\n"
        "SOULBOT136_PROCESS_OVER_ALL=source\n",
        encoding="utf-8",
    )
    agents = tmp_path / "explicit shared agents"
    agents.mkdir()
    (agents / ".env").write_text(
        "SOULBOT136_SHARED_ONLY=shared\n"
        "SOULBOT136_SHARED_OVER_SOURCE=shared\n"
        "SOULBOT136_PROCESS_OVER_ALL=shared\n",
        encoding="utf-8",
    )
    cwd = tmp_path / "unrelated cwd"
    cwd.mkdir()
    (cwd / ".env").write_text("SOULBOT136_CWD_ONLY=unrelated\n", encoding="utf-8")
    return package_root, fallback, agents, cwd


def _cold_probe(package_root, fallback, agents, cwd, *, source_allowed):
    allowed = [agents / ".env"]
    if source_allowed:
        allowed.append(fallback / ".env")
    allowed_keys = [os.path.normcase(os.path.abspath(path)) for path in allowed]
    # Only bootstrap variables enter the child; provider settings and inherited
    # private configuration do not participate in these entirely fake fixtures.
    environment = {
        key: os.environ[key]
        for key in ("SYSTEMROOT", "WINDIR", "PATH", "PATHEXT", "COMSPEC")
        if key in os.environ
    }
    environment.update(
        PYTHONPATH=str(package_root),
        PYTHONDONTWRITEBYTECODE="1",
        PYTHONNOUSERSITE="1",
        TEMP=str(cwd),
        TMP=str(cwd),
        SOULBOT136_KEYS=json.dumps(_KEYS),
        SOULBOT136_PROCESS_OVER_ALL="process",
        SOULBOT_AGENTS_DIR=str(cwd),
    )
    result = subprocess.run(
        [sys.executable, "-B", "-X", "utf8", "-c", _CHILD,
         str(package_root), str(agents), json.dumps(allowed_keys)],
        cwd=cwd,
        env=environment,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=45,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    observed = json.loads(result.stdout)
    assert observed["origin"] == str(package_root.absolute() / "soulbot" / "cli.py")
    assert observed["values"] == {
        "SOULBOT136_SOURCE_ONLY": "source" if source_allowed else None,
        "SOULBOT136_SHARED_ONLY": "shared",
        "SOULBOT136_SHARED_OVER_SOURCE": "shared",
        "SOULBOT136_PROCESS_OVER_ALL": "process",
        "SOULBOT136_CWD_ONLY": None,
    }
    assert set(observed["dotenv_probes"]) == set(allowed_keys)


@pytest.mark.parametrize("layout", _LAYOUTS)
def test_cold_layout_uses_only_explicit_shared_and_verified_source(tmp_path, layout):
    _cold_probe(*_layout(tmp_path, layout), source_allowed=layout == "source")


@pytest.mark.parametrize(
    "marker",
    [None, '[project]\nname = "another-project"\n', 'invalid = [',
     '[project]\nname = 136\n', 'project = "soulbot"\n'],
    ids=["missing", "other-checkout", "malformed", "nonstring-name", "nontable-project"],
)
def test_source_shape_without_valid_project_marker_never_probes_fallback(tmp_path, marker):
    _cold_probe(*_layout(tmp_path, "source", marker), source_allowed=False)


def test_verified_source_does_not_depend_on_a_build_backend(tmp_path):
    marker = _SOURCE_MARKER + '\n[build-system]\nbuild-backend = "another.backend"\n'
    _cold_probe(*_layout(tmp_path, "source", marker), source_allowed=True)


def _symlink(link, target, *, directory=False):
    try:
        link.symlink_to(target, target_is_directory=directory)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"symlink creation unavailable: {type(exc).__name__}")


def test_symlink_project_marker_does_not_authorize_source_fallback(tmp_path):
    package_root, fallback, agents, cwd = _layout(tmp_path, "source", None)
    target = tmp_path / "other-project.toml"
    target.write_text(_SOURCE_MARKER, encoding="utf-8")
    _symlink(fallback / "pyproject.toml", target)
    _cold_probe(package_root, fallback, agents, cwd, source_allowed=False)


def test_symlink_source_directory_does_not_authorize_source_fallback(tmp_path):
    package_root, fallback, agents, cwd = _layout(tmp_path, "source")
    physical_source = tmp_path / "physical-source"
    package_root.rename(physical_source)
    _symlink(package_root, physical_source, directory=True)
    _cold_probe(package_root, fallback, agents, cwd, source_allowed=False)
