"""Build isolated live instructions from the Engine's actual output contract."""
from __future__ import annotations

import json
from pathlib import Path


def artifact_instruction(contract_path: Path, envelope: str, expected: str) -> str:
    if envelope == "human_output_v5":
        contract = json.loads(contract_path.read_bytes())
        rule = contract["public_emission_protocol"]["robot_block"]
    elif envelope == "human_output_v4":
        rule = (
            "Both five-dot guards are required public content, not prompt delimiters. "
            "The first line is the opening guard, then an empty line, then the supplied heading. "
            "Keep the supplied anchor footer and closing guard exactly as written."
        )
    else:
        raise ValueError(f"Unsupported acceptance envelope: {envelope}")
    return (
        "This is an isolated output artifact, not an Engine or business execution. "
        "Use no tools. Emit the supplied text exactly in the message channel. "
        "Do not add a preamble, code fence, analysis or trailing text. "
        "Apply this authoritative envelope rule:\n" + rule
        + "\nThe following artifact includes both required guards; preserve every content line.\n"
        + expected
    )
