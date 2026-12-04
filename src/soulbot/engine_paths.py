"""Current SoulRun location plus read-only predecessor discovery."""
from pathlib import Path

ENGINE_DIRNAME = 'soulrun_aiap'
LEGACY_ENGINE_DIRNAME = 'soulbot_execute_engine_aiap'
SOULRUN_DATA_DIRNAME = '.soulrun_cache'
ENGINE_SOURCES = {ENGINE_DIRNAME: 'directory', LEGACY_ENGINE_DIRNAME: 'predecessor', SOULRUN_DATA_DIRNAME: 'package'}


def engine_source_id(data_root):
    return ENGINE_SOURCES.get(Path(data_root).name) if data_root is not None else None


def engine_directories(agent_dir):
    if agent_dir is None:
        return ()
    root = Path(agent_dir).resolve()
    return tuple(root / name for name in (ENGINE_DIRNAME, LEGACY_ENGINE_DIRNAME, SOULRUN_DATA_DIRNAME)
                 if (root / name).is_dir())


def program_directory(data_root):
    """Program files are separate only for the explicitly selected package layout."""
    root = Path(data_root).resolve()
    if root.name == SOULRUN_DATA_DIRNAME:
        from soulrun import host
        return host.program_root()
    return root
