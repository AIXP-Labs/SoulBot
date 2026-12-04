"""Read small, optional Host publication metadata; never infer execution fitness."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
import re

from ._json import loads_strict

_UNAVAILABLE = {"state": "unavailable", "release_id": None, "source_sha256": None,
                "frontend_sha256": None, "built_at": None, "published_at": None}


def _timestamp(value: object) -> bool:
    if not isinstance(value, str) or len(value) > 40:
        return False
    try:
        return datetime.fromisoformat(value.replace('Z', '+00:00')).utcoffset() is not None
    except (ValueError, OverflowError):
        return False


def load_host_release(path: Path | None = None) -> dict:
    """A valid manifest is recorded metadata, not proof its sources still match."""
    path = path or Path(__file__).with_name('host_release.json')
    try:
        with path.open('rb') as stream:
            raw = stream.read(8193)
        if len(raw) > 8192:
            return dict(_UNAVAILABLE)
        item = loads_strict(raw.decode('utf-8-sig'))
        if not isinstance(item, dict) or item.get('schema') != 'soulbot.host_release.v1':
            return dict(_UNAVAILABLE)
        release = item.get('release_id')
        if not isinstance(release, str) or re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,79}', release) is None:
            return dict(_UNAVAILABLE)
        for key in ('source_sha256', 'frontend_sha256'):
            if not isinstance(item.get(key), str) or re.fullmatch(r'[0-9a-f]{64}', item[key]) is None:
                return dict(_UNAVAILABLE)
        if not _timestamp(item.get('built_at')) or (item.get('published_at') is not None
                                                  and not _timestamp(item['published_at'])):
            return dict(_UNAVAILABLE)
        return {"state": "recorded", **{key: item.get(key) for key in _UNAVAILABLE if key != 'state'}}
    except (OSError, UnicodeError, ValueError, RecursionError):
        return dict(_UNAVAILABLE)
