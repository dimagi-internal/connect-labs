"""Builds render.jsx (the workflow's render code) from src/*.jsx, in file-name order."""

import pathlib

here = pathlib.Path(__file__).parent
parts = [p.read_text(encoding="utf-8").rstrip("\n") for p in sorted((here / "src").glob("*.jsx"))]
out = "\n".join(parts) + "\n"
(here / "render.jsx").write_text(out, encoding="utf-8", newline="")
print(f"render.jsx: {len(out):,} characters from {len(parts)} files")
