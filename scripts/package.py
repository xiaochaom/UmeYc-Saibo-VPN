#!/usr/bin/env python3
"""Package this Decky plugin for local installation."""

import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

root = Path(__file__).resolve().parent.parent
name = json.loads((root / "plugin.json").read_text(encoding="utf-8"))["name"]
required = (
    "plugin.json",
    "package.json",
    "main.py",
    "dist/index.js",
    "bin/sing-box",
    "README.md",
    "PROGRESS.md",
)
for relative in required:
    if not (root / relative).is_file():
        raise SystemExit(f"Missing {relative}; build the frontend first")

output = root / "out" / f"{name}.zip"
output.parent.mkdir(exist_ok=True)
with ZipFile(output, "w", ZIP_DEFLATED) as archive:
    for relative in required:
        archive.write(root / relative, f"{name}/{relative}")
print(output)
