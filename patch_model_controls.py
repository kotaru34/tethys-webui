#!/usr/bin/env python3
"""Compose generic model-control extensions after the pinned transport/discovery overlays."""
import ast
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def apply(root):
    root = Path(root)
    output = {}
    for spec in ("backend_patches.json", "ui_patches.json"):
        manifest = ROOT / "model_controls" / spec
        if not manifest.exists():
            if spec == "ui_patches.json":
                continue
            raise ValueError("Missing backend patch manifest")
        for path, replacements in json.loads(manifest.read_text()).items():
            target = root / path
            source = output.get(target, target.read_text())
            for old, new, count in replacements:
                if source.count(old) != count:
                    raise ValueError(f"{path}: unsupported anchor {old[:120]!r}")
                source = source.replace(old, new)
            if target.suffix == ".py":
                ast.parse(source, filename=str(target))
            output[target] = source
    for name in ("guidance", "store"):
        target = root / f"backend/open_webui/utils/tethys_control_{name}.py"
        if target.exists():
            raise ValueError(f"Refusing to overwrite {target}")
        source = (ROOT / f"model_controls/{name}.py").read_text()
        ast.parse(source)
        output[target] = source
    for target, source in output.items():
        target.write_text(source)


if __name__ == "__main__":
    apply(sys.argv[1])
