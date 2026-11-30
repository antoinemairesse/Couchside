"""Texts in English and French: the API's (couchside/i18n.py) and the web app's (web/src/locales/fr.json).

The scans keep French complete: a new t("…") without its translation fails here instead of showing English to a
French profile."""
from __future__ import annotations

import ast
import json
import re

import pytest

from conftest import API_DIR, REPO_DIR
from couchside import extras, requests
from couchside.i18n import FR, number, t, tn

PACKAGE = API_DIR / "couchside"
WEB_SRC = REPO_DIR / "web" / "src"
PLACEHOLDER = re.compile(r"\{(\w*)\}")


def placeholders(s: str) -> set[str]:
    return set(PLACEHOLDER.findall(s))


# ---------- t() / tn() / number() ----------

def test_t_english_is_the_key():
    """In English the source text comes back as it is, placeholders filled."""
    assert t("Unknown title") == "Unknown title"
    assert t("{title} is available", title="Dune") == "Dune is available"


def test_t_french(fr):
    """In French the FR text is used, placeholders filled."""
    assert t("Unknown title") == "Titre inconnu"
    assert t("{title} is available", title="Dune") == "Dune est disponible"


def test_t_french_falls_back_to_english(fr):
    """A text without translation stays English rather than failing."""
    assert t("Some text nobody translated") == "Some text nobody translated"


def test_tn_english():
    """English: only 1 is singular."""
    assert tn(1, "{n} episode", "{n} episodes") == "1 episode"
    assert tn(0, "{n} episode", "{n} episodes") == "0 episodes"
    assert tn(2, "{n} episode", "{n} episodes") == "2 episodes"


def test_tn_french(fr):
    """French: 0 and 1 are singular."""
    assert tn(0, "{n} episode", "{n} episodes") == "0 épisode"
    assert tn(1, "{n} episode", "{n} episodes") == "1 épisode"
    assert tn(3, "{n} episode", "{n} episodes") == "3 épisodes"


def test_number_decimal_mark(fr):
    """Numbers drop trailing zeros and use the profile's decimal mark."""
    assert number(2.5) == "2,5"
    assert number(3.0) == "3"


def test_number_english():
    """English keeps the dot."""
    assert number(2.5) == "2.5"


# ---------- the API's French ----------

def _api_literals() -> set[str]:
    """Every string literal passed to t() (first argument) or tn() (2nd and 3rd) in couchside/*.py."""
    found: set[str] = set()
    for path in sorted(PACKAGE.glob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name):
                continue
            args = node.args[:1] if node.func.id == "t" else node.args[1:3] if node.func.id == "tn" else []
            found |= {a.value for a in args if isinstance(a, ast.Constant) and isinstance(a.value, str)}
    return found


def test_api_scan_finds_texts():
    """The scan itself works (guards against a silently empty scan)."""
    assert len(_api_literals()) > 100


def test_every_api_text_has_french():
    """Every t("…") / tn(…) literal of the API has its French in i18n.FR."""
    missing = sorted(_api_literals() - set(FR))
    assert not missing, f"missing in i18n.FR: {missing}"


SAME_IN_FRENCH = {"HDR"}      # written the same in both languages: no FR entry needed


def test_api_tables_have_french():
    """Texts passed to t() through tables (request states, issue kinds, transcode reasons…) are translated too."""
    texts = (list(requests.STATUS_TEXT.values()) + list(requests.DOWNLOAD_TEXT.values())
             + [label for _, label in extras.ISSUE_KINDS.values()] + list(extras.SEERR_STATUS.values())
             + list(extras.MEDIA_STATUS.values()) + list(extras.REASONS.values()))
    missing = sorted({x for x in texts if x not in FR} - SAME_IN_FRENCH)
    assert not missing, f"missing in i18n.FR: {missing}"


def test_api_french_keeps_placeholders():
    """Each French text has the same {placeholders} as its English (else .format() raises KeyError)."""
    wrong = [k for k, v in FR.items() if placeholders(k) != placeholders(v)]
    assert not wrong, wrong


def test_api_french_no_empty_or_conflicting():
    """No empty French text, and a key listed twice says the same thing both times."""
    assert not [k for k, v in FR.items() if not v.strip()]
    tree = ast.parse((PACKAGE / "i18n.py").read_text(encoding="utf-8"))
    fr_dict = next(n.value for n in ast.walk(tree) if isinstance(n, ast.AnnAssign)
                   and getattr(n.target, "id", None) == "FR")
    seen: dict[str, str] = {}
    for k, v in zip(fr_dict.keys, fr_dict.values):
        assert seen.setdefault(k.value, v.value) == v.value, f"FR key {k.value!r} has two different translations"


# ---------- the web app's French ----------

JS_STRING = r"'(?:[^'\\\n]|\\.)*'" + "|" + r'"(?:[^"\\\n]|\\.)*"'
WEB_T = re.compile(r"(?<![\w.$])t\(\s*(" + JS_STRING + r")\s*[,)]")
WEB_TN = re.compile(r"(?<![\w.$])tn\([^'\"\n]*?,\s*(" + JS_STRING + r")\s*,\s*(" + JS_STRING + r")")
# Literals the scan picks up that are not interface texts (keep this short).
WEB_IGNORE: set[str] = set()


def _js_unquote(lit: str) -> str:
    body = lit[1:-1]
    escapes = {"n": "\n", "t": "\t", "\\": "\\", "'": "'", '"': '"'}
    return re.sub(r"\\(u[0-9a-fA-F]{4}|.)",
                  lambda m: chr(int(m.group(1)[1:], 16)) if m.group(1).startswith("u") and len(m.group(1)) == 5
                  else escapes.get(m.group(1), m.group(1)), body)


def _web_literals() -> set[str]:
    found: set[str] = set()
    for path in sorted(WEB_SRC.rglob("*.ts*")):
        lines = [ln for ln in path.read_text(encoding="utf-8").splitlines()
                 if not ln.lstrip().startswith(("//", "*", "/*"))]          # t('…') quoted in comments
        code = "\n".join(lines)
        found |= {_js_unquote(m) for m in WEB_T.findall(code)}
        for one, many in WEB_TN.findall(code):
            found |= {_js_unquote(one), _js_unquote(many)}
    return found - WEB_IGNORE


@pytest.fixture(scope="module")
def web_fr() -> dict[str, str]:
    path = WEB_SRC / "locales" / "fr.json"
    if not path.exists():
        pytest.skip("web/ is not here")
    return json.loads(path.read_text(encoding="utf-8"))


def test_web_fr_json_is_flat_strings(web_fr):
    """web/src/locales/fr.json is valid JSON: an object of non-empty strings."""
    assert isinstance(web_fr, dict) and web_fr
    assert all(isinstance(k, str) and isinstance(v, str) and v.strip() for k, v in web_fr.items())


def test_web_scan_finds_texts(web_fr):
    """The web scan itself works (guards against a silently empty scan)."""
    assert len(_web_literals()) > 300


def test_every_web_text_has_french(web_fr):
    """Every t('…') / tn(…) literal in web/src has its French in fr.json."""
    missing = sorted(_web_literals() - set(web_fr))
    assert not missing, f"missing in web/src/locales/fr.json: {missing}"


def test_web_french_keeps_placeholders(web_fr):
    """Each French text of the web app has the same {placeholders} as its English."""
    wrong = [k for k, v in web_fr.items() if placeholders(k) != placeholders(v)]
    assert not wrong, wrong
