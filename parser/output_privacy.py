"""Boolean-only output checks; never report matched private names or paths."""
import hashlib
import html
import json
import re
import unicodedata
from urllib.parse import unquote


def canonical(value):
    value = html.unescape(unquote(value))
    # Also inspect escaped JSON fragments stored inside strings.
    value = re.sub(r'\\u([0-9a-fA-F]{4})', lambda m: chr(int(m[1], 16)), value)
    value = unicodedata.normalize('NFKC', value).casefold()
    return ''.join(c for c in value if c.isalnum())


def excluded_names_absent(value, exclusions):
    """Scan every key and string, including snippets and hash-map keys.

    Fold punctuation/spacing/case/Unicode/URL escapes; inspect both literal
    names and the full/24-character SHA-256 name digests used by this project.
    The only public return value is a boolean.
    """
    needles = set()
    for name in exclusions:
        needles.add(canonical(name))
        hashed = hashlib.sha256(name.encode()).hexdigest()
        needles.update((hashed, hashed[:24]))
    needles.discard('')

    def clean(item):
        if isinstance(item, str):
            text = canonical(item)
            return not any(n in text for n in needles)
        if isinstance(item, dict):
            return all(clean(k) and clean(v) for k, v in item.items())
        if isinstance(item, (list, tuple)):
            return all(clean(v) for v in item)
        return True

    return clean(value)
