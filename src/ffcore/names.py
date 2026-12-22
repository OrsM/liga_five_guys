"""What a player is called."""
from __future__ import annotations

from ffcore.text import norm

__all__ = ["Name"]


class Name:
    """A name as a source wrote it. key is what two names are compared by: accents, case and punctuation never count."""
    __slots__ = ("key",)

    def __init__(self, raw: str | None):
        self.key = norm(raw)


def _selftest() -> None:
    assert Name("Iñigo Vicente").key == Name(" INIGO  VICENTE ").key == "inigo vicente" != Name("Iñigo Martínez").key
    assert Name("").key == Name(None).key == ""
    print("ffcore.names self-test OK")


if __name__ == "__main__":
    _selftest()
