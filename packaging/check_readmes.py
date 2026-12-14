"""List the manuals to ship. Run before installing any application dependencies."""
import ast
import os
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]


def manuals():
    tree = ast.parse((ROOT / "i18n.py").read_bytes())
    languages = next(ast.literal_eval(node.value) for node in tree.body
                     if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name)
                     and node.targets[0].id == "LANGUAGES")
    names = ["README.md"]
    for code in languages:
        if not re.fullmatch(r"[a-zA-Z0-9_-]+", code):
            raise ValueError(f"Invalid language code {code!r}")
        if code != "en":
            names.append(f"manual/README.{code}.md")
    for name in names:
        path = ROOT / name
        if not path.is_file() or path.is_symlink():
            raise ValueError(f"Write a localized {name} before building.")
        content = path.read_text(encoding="utf-8")
        if not re.search(r"^## ", content, re.MULTILINE):
            raise ValueError(f"Missing guide sections in {name}")
        for other in names:
            relative = Path(os.path.relpath(other, path.parent.relative_to(ROOT))).as_posix()
            if other != name and f"]({relative})" not in content.split("## ", 1)[0]:
                raise ValueError(f"Add a link to {other} near the top of {name}.")
    return names


if __name__ == "__main__":
    print(*manuals(), sep="\n")
