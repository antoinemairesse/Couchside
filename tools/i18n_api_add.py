"""Merge French texts into api/couchside/i18n.py: python3 tools/i18n_api_add.py <file.json>"""
import ast, json, os, sys
p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "api", "couchside", "i18n.py")
src = open(p).read()
head, _, _ = src.partition("FR: dict[str, str] = {")
cur = ast.literal_eval("{" + src.partition("FR: dict[str, str] = {")[2].rsplit("}", 1)[0] + "}")
new = json.load(open(sys.argv[1]))
for k, v in new.items():
    if k in cur and cur[k] != v:
        print("CONFLICT", repr(k), cur[k], v)
cur.update(new)
body = "".join(f"    {json.dumps(k, ensure_ascii=False)}: {json.dumps(v, ensure_ascii=False)},\n" for k, v in sorted(cur.items(), key=lambda kv: kv[0].lower()))
open(p, "w").write(head + "FR: dict[str, str] = {\n" + body + "}\n")
print(len(cur), "entries")
