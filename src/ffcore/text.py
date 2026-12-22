
from __future__ import annotations

import re
import unicodedata
from functools import lru_cache

__all__ = ["norm"]

_TO_SPACE = str.maketrans({".": " ", "-": " ", "_": " ", "/": " ", ",": " "})
_DELETE = str.maketrans({"'": "", "\u2019": "", "`": "", "\u00b4": ""})

_WS = re.compile(r"\s+")


@lru_cache(maxsize=None)
def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s)
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = s.lower().translate(_DELETE).translate(_TO_SPACE)
    return _WS.sub(" ", s).strip()


def norm(s: object) -> str:
    if s is None:
        return ""
    return _norm(s if type(s) is str else str(s))


def _selftest() -> None:
    assert norm("Álvaro  Fernández-O'Neil") == "alvaro fernandez oneil"

    print("ffcore.text self-test OK")


if __name__ == "__main__":
    _selftest()
