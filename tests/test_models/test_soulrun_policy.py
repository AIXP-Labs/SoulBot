"""Only exact installed-package runtime fragments are excluded from policy equality."""
import pytest

from soulbot.models.acp_llm import _engine_turn_policy, _ensure_claude_system_prompt, _ClaudeSystemPromptChanged
from soulrun import host, _slim


def prompt(message='hello',mode='fresh',cache='same-cache'):
    program=_slim.entry_program(message,cache_dir=cache,entry_mode=mode)
    return ('FIXED HOST POLICY\n\n[CURRENT TIME]\n2026-10-27T12:00:00+00:00\n\n'
            '[EXECUTION CONTEXT]\nturn_id: 1\ncache_dir: '+cache+'\ncache_name: 1\ntrace_id: fixed-trace\n'
            'session_id: fixed-session\nentry_mode: '+mode+'\n\n[EXECUTE ENGINE ENTRY]\nFixed entry.\n\n'
            '[LOADED AISOP: engine_node.aisop.json]\n```json\n'+program+'\n```')


def test_generated_reentry_preserves_token_and_forwards_the_actual_fragment():
    before=prompt()
    after=prompt('1','resume')
    p0,r0=_engine_turn_policy(before)
    p1,r1=_engine_turn_policy(after)
    assert p0 and p0==p1 and r0!=r1
    assert _slim.entry_program('1',cache_dir='same-cache',entry_mode='resume') in r1


@pytest.mark.parametrize('change',['instruction','cache','source','duplicate','failure'])
def test_unknown_or_changed_policy_cannot_keep_the_previous_token(monkeypatch,change):
    before=prompt()
    original=_engine_turn_policy(before)[0]
    after=before
    if change=='instruction':
        after += '\nNEW TRUSTED INSTRUCTION'
    elif change=='cache':
        after=prompt(cache='another-cache')
    elif change=='source':
        after=before.replace('ASSERT RUN','ASSERT EVIL',1)
    elif change=='duplicate':
        after+='\n[LOADED AISOP: engine_node.aisop.json]\n```json\n[]\n```'
    else:
        def failed(*args,**kwargs):raise RuntimeError('source verification failed')
        monkeypatch.setattr(host,'project_slim_policy',failed)
    assert _engine_turn_policy(after)[0] != original


@pytest.mark.asyncio
async def test_native_preservation_still_requires_the_exact_verified_token():
    from types import SimpleNamespace
    client=SimpleNamespace(_soulbot_system_prompt_ref='old-physical-prompt')
    old=prompt()
    new=prompt('1','resume')
    policy=_engine_turn_policy(old)[0]
    await _ensure_claude_system_prompt(client,'same-parent',new,engine_policy_ref=policy)
    with pytest.raises(_ClaudeSystemPromptChanged):
        await _ensure_claude_system_prompt(client,'same-parent',new+'\nCHANGED POLICY',engine_policy_ref=policy)
