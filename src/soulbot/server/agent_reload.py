"""Stage a single Agent's Host bookkeeping; arbitrary import side effects are not transactions."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import sys

from .. import engine_hooks
from .agent_loader import AgentLoader, _ENV_OVERLAY_LOCK

_MISSING = object()


class AgentReload:
    """Keep the served registries intact until load/prepare/Runner construction succeeds.

    Loading is run off-loop and drained by the route. Commit has no await and
    runs in the same event-loop turn as the served Agent/Runner assignments.
    Only the private import slots still owned by this stage are rolled back.
    """

    def __init__(self, loader: AgentLoader, name: str):
        self.loader = loader
        self.name = name
        self.staged = None
        self.agent = None
        self.before_modules = None
        self.after_modules = {}
        self.before_global = _MISSING
        self.before_engine = loader.engine_dirs.get(name, _MISSING)
        self.settled = False

    def load(self):
        with _ENV_OVERLAY_LOCK:
            if self.before_modules is not None:
                raise RuntimeError('Agent reload stage has already been loaded')
            self.before_modules = self.loader.owned_agent_modules(self.name)
            self.before_global = engine_hooks._ENGINE_DIRS.get(self.name, _MISSING)
            try:
                self.staged = AgentLoader(self.loader.agents_dir, engine_dirs={})
                # Agent reload refreshes that Agent's dotenv, not the runtime's
                # root environment snapshot. No process environment is retained.
                self.staged._root_env = dict(self.loader._root_env)
                self.staged._staging_engine_registry = True
                self.staged.clear_agent_cache(self.name)
                self.agent = self.staged.load_agent(self.name)
                return self.agent
            except BaseException:
                self.after_modules = self.loader.owned_agent_modules(self.name)
                self.rollback()
                raise
            finally:
                if not self.settled:
                    self.after_modules = self.loader.owned_agent_modules(self.name)

    def rollback(self):
        with _ENV_OVERLAY_LOCK:
            if self.settled:
                return
            if self.before_modules is not None:
                for key, staged_module in self.after_modules.items():
                    if sys.modules.get(key, _MISSING) is staged_module:
                        sys.modules.pop(key, None)
                for key, original in self.before_modules.items():
                    # Another loader that has since published a different module
                    # keeps its slot; never overwrite it with this old snapshot.
                    if key not in sys.modules:
                        sys.modules[key] = original
            self.settled = True

    def commit(self):
        with _ENV_OVERLAY_LOCK:
            self._commit()

    @asynccontextmanager
    async def publication(self):
        # Another App may be importing on a worker while holding this process
        # lock. Wait cooperatively, then publish all served dictionaries in one
        # event-loop turn, without an await inside the protected body.
        while not _ENV_OVERLAY_LOCK.acquire(blocking=False):
            await asyncio.sleep(0.01)
        try:
            yield
        finally:
            _ENV_OVERLAY_LOCK.release()

    def _commit(self):
        if self.settled or self.agent is None or self.staged is None:
            raise RuntimeError('Agent reload stage is not ready to commit')
        self.loader._agent_envs[self.name] = self.staged._agent_envs[self.name]
        engine = self.staged.engine_dirs.get(self.name, _MISSING)
        if engine is _MISSING:
            self.loader.engine_dirs.pop(self.name, None)
        else:
            self.loader.engine_dirs[self.name] = engine
        current = engine_hooks._ENGINE_DIRS.get(self.name, _MISSING)
        # An unrelated App's same-name process entry is not ours to replace.
        owned = self.before_global is _MISSING or self.before_global == self.before_engine
        if owned and current == self.before_global:
            if engine is _MISSING:
                engine_hooks._ENGINE_DIRS.pop(self.name, None)
            else:
                engine_hooks._ENGINE_DIRS[self.name] = engine
        self.settled = True
