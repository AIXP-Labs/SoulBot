"""L2 audit-block parsing contracts."""

from soulbot.l2_splitter import split_l2


def test_split_l2_accepts_standard_audit_block():
    result = split_l2(
        'answer\n```json\n{"Real Done Flow":true,"L0":{"state":"done"}}\n```'
    )

    assert result.l1 == "answer"
    assert result.l0 == {"state": "done"}
    assert result.l2_json


def test_split_l2_rejects_duplicate_keys_without_removing_text():
    text = (
        'answer\n```json\n'
        '{"Real Done Flow":true,"L0":{"state":"first","state":"second"}}\n'
        '```'
    )

    result = split_l2(text)

    assert result.l1 == text
    assert result.l2_json == ""
    assert result.l0 == {}
