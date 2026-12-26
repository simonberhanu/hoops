"""One spelling per player. The league site, the rankings and the box scores don't always use the same name
("Alex Sarr" / "Alexandre Sarr"), so every script compares names through norm()."""
import re, unicodedata

# league or box score name -> rankings name (index.html keeps the same list for the app)
ALIAS = {"cameron johnson": "cam johnson", "alex sarr": "alexandre sarr", "nic claxton": "nicolas claxton",
         "herbert jones": "herb jones", "luguentz dort": "lu dort", "ronald holland": "ron holland"}


def norm(s):
    s = unicodedata.normalize("NFD", s or "")
    s = re.sub(r"[^a-z ]", "", "".join(c for c in s if not unicodedata.combining(c)).lower())
    s = " ".join(w for w in s.split() if w not in ("jr", "sr", "ii", "iii", "iv"))
    return ALIAS.get(s, s)
