"""docs/05SoulRun 80 C1: one agent that cannot be loaded is left out; the host starts with the others.

The engine's tools use plain module names, so one process holds one engine. An agent that still carries an engine
folder of its own (made from an older template) cannot be loaded beside the agents that run on SoulRun
(ENGINE_NAME_CLASH): it is the one left out - whatever the folder names' order - and nothing its failed import added
stays in the process. Each case runs in a fresh interpreter (the engine's module names are process-wide)."""
import pytest

from tests.test_server.test_soulrun_backend import cold

LEGACY_AGENT = """import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent / 'soulrun_aiap' / 'python_tools'))
import stop_decision  # noqa: E402,F401 - the older template imported engine modules from its own folder
from soulbot.agents import LlmAgent  # noqa: E402
root_agent = LlmAgent(name='{name}', model='test')
"""
SOULRUN_AGENT = "from soulbot.agents import LlmAgent\nroot_agent = LlmAgent(name='{name}', model='test', engine_backend='soulrun')\n"

STARTUP = '''
import json, sys
from pathlib import Path
from fastapi.testclient import TestClient
from soulbot.server.api_server import create_app
from soulbot.sessions import InMemorySessionService
folder = Path(sys.argv[1]); legacy = folder / sys.argv[2]
app = create_app(agents_dir=folder, session_service=InMemorySessionService(), dev_ui=False)
runtime = app.state.soulbot_runtime
stop = sys.modules.get('stop_decision')
print(json.dumps(dict(
    runners=sorted(runtime.runners),
    errors=TestClient(app).get('/agents/load-errors').json(),
    path_left=[p for p in sys.path if p.startswith(str(legacy))],
    module_left=bool(stop and str(legacy) in str(getattr(stop, '__file__', ''))))))
'''


def _agents(tmp_path, legacy: str, soulrun: str):
    tools = tmp_path / legacy / 'soulrun_aiap' / 'python_tools'
    (tools / 'lib').mkdir(parents=True)
    (tools / 'lib' / '__init__.py').write_text('', encoding='utf-8')
    (tools / 'prepare_cache.py').write_text('ORIGIN = "legacy"\n', encoding='utf-8')
    (tools / 'stop_decision.py').write_text('ORIGIN = "legacy"\n', encoding='utf-8')
    for name, text in ((legacy, LEGACY_AGENT), (soulrun, SOULRUN_AGENT)):
        (tmp_path / name / 'aiap').mkdir(parents=True, exist_ok=True)
        (tmp_path / name / 'agent.py').write_text(text.format(name=name), encoding='utf-8')
    broken = tmp_path / 'Broken'
    broken.mkdir()
    (broken / 'agent.py').write_text('import a_module_that_is_not_there  # noqa: F401\n', encoding='utf-8')


@pytest.mark.parametrize('legacy, soulrun', [('Alpha', 'Zed'), ('Zeta', 'Main')])
def test_an_agent_with_its_own_engine_is_left_out_beside_soulrun_agents(tmp_path, legacy, soulrun):
    _agents(tmp_path, legacy, soulrun)
    result = cold(STARTUP, tmp_path, legacy)
    assert result['runners'] == [soulrun]                       # the host started, with the SoulRun agent
    errors = {row['name']: row for row in result['errors']['agents']}
    assert set(errors) == {legacy, 'Broken'}
    assert errors[legacy]['code'] == 'ENGINE_NAME_CLASH' and errors[legacy]['error'] == 'ValueError'
    assert 'engine folder of its own' in errors[legacy]['hint']
    assert errors['Broken'] == dict(name='Broken', error='ModuleNotFoundError', code=None, hint=None)
    assert result['path_left'] == [] and result['module_left'] is False   # nothing of the failed import stays
    assert all(str(tmp_path) not in str(row) for row in result['errors']['agents'])   # no paths in the reasons


def test_a_failure_that_is_not_about_loading_one_agent_is_still_raised(tmp_path):
    (tmp_path / 'Odd').mkdir()
    (tmp_path / 'Odd' / 'agent.py').write_text('raise RuntimeError("the host itself is broken")\n', encoding='utf-8')
    result = cold('''
import json, sys
from pathlib import Path
from soulbot.server.api_server import create_app
from soulbot.sessions import InMemorySessionService
try:
    create_app(agents_dir=Path(sys.argv[1]), session_service=InMemorySessionService(), dev_ui=False)
except RuntimeError:
    print(json.dumps(dict(raised=True)))
else:
    print(json.dumps(dict(raised=False)))
''', tmp_path)
    assert result == dict(raised=True)


def test_soulrun_agents_are_loaded_first_whatever_their_names(tmp_path):
    for name, text in (('Aaa', LEGACY_AGENT), ('Bbb', SOULRUN_AGENT), ('Ccc', SOULRUN_AGENT)):
        (tmp_path / name).mkdir()
        (tmp_path / name / 'agent.py').write_text(text.format(name=name), encoding='utf-8')
    (tmp_path / 'Ddd.py').write_text('import soulrun  # noqa: F401\n', encoding='utf-8')
    from soulbot.server.agent_loader import AgentLoader
    loader = AgentLoader(tmp_path)
    assert [n for n in loader.list_agents() if loader.is_soulrun_entry(n)] == ['Bbb', 'Ccc', 'Ddd']
    assert not loader.is_soulrun_entry('Aaa')
