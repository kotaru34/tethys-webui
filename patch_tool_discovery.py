#!/usr/bin/env python3
"""Compose Tethys discovery after the pinned Community transport overlay."""
import ast
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def apply(root):
    root = Path(root)
    patches = json.loads((ROOT / "tool_discovery/patches.json").read_text())
    output = {}
    for path, replacements in patches.items():
        target = root / path
        text = target.read_text()
        for old, new, count in replacements:
            if text.count(old) != count:
                raise ValueError(f"{path}: unsupported anchor {old[:120]!r}")
            text = text.replace(old, new)
        if target.suffix == ".py":
            ast.parse(text, filename=str(target))
        output[target] = text
    source = (ROOT / "tool_discovery/tethys.py").read_text()
    ast.parse(source)
    target = root / "backend/open_webui/utils/tethys_tool_search.py"
    if target.exists():
        raise ValueError(f"Refusing to overwrite {target}")
    output[target] = source
    for target, text in output.items():
        target.write_text(text)


if __name__ == "__main__":
    apply(sys.argv[1])
