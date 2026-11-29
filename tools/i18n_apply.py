"""Apply translation edits: python3 tools/i18n_apply.py <spec.py>

The spec defines FILE (path under web/src) and EDITS = [(old, new, {english: french, ...}), ...]. Each `old` must occur
exactly once in the file (or N times when given as (old, N)). French texts are merged into web/src/locales/fr.json."""
import json, os, sys

root = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "web", "src")
spec: dict = {}
exec(open(sys.argv[1]).read(), spec)
path = os.path.join(root, spec["FILE"])
src = open(path).read()
fr_path = os.path.join(root, "locales", "fr.json")
fr = json.load(open(fr_path))
errors = []
for old, new, entries in spec["EDITS"]:
    count = 1
    if isinstance(old, tuple):
        old, count = old
    n = src.count(old)
    if n != count:
        errors.append(f"{n}x (want {count}): {old[:100]!r}")
        continue
    src = src.replace(old, new)
    for en, f in (entries or {}).items():
        if en in fr and fr[en] != f:
            errors.append(f"conflict for {en!r}: {fr[en]!r} vs {f!r}")
        fr[en] = f
if errors:
    print("\n".join(errors))
    sys.exit(1)
imports = spec.get("IMPORT")
if imports and imports not in src:
    # after the last import line
    lines = src.split("\n")
    last = max(i for i, l in enumerate(lines) if l.startswith("import "))
    lines.insert(last + 1, imports)
    src = "\n".join(lines)
open(path, "w").write(src)
json.dump(dict(sorted(fr.items(), key=lambda kv: kv[0].lower())), open(fr_path, "w"), ensure_ascii=False, indent=1)
open(fr_path, "a").write("\n")
print(f"{spec['FILE']}: {len(spec['EDITS'])} edits, fr.json has {len(fr)} entries")
