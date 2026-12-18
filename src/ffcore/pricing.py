"""The market's constants: what price_fold's momentum and price trend, and the auction looks, read; and `drifted`, the one price of a value that drifts."""
from __future__ import annotations

CLIP = 20.0
PRICE_WINDOW = 50
AUCTION_MIN = 30
# How much each of a player's last three value changes (newest first) says of the
# next: the game's price rule (plan 5.6; fitted 0.35/0.33/0.18, no more lags help).
PRICE_W0 = 0.4
PRICE_W1 = 0.4
PRICE_W2 = 0.2
PRICE_FOCUS = 20e6


def drifted(value: float, drift: float, night: int) -> float:
    """What a player of `value` is worth `night` nights from now (0 is tonight) when his value changes by `drift` (a fraction) a night: never below
    0. Nonincreasing in the night when drift is negative."""
    return max(0.0, value * (1.0 + drift * night))


def _selftest() -> None:
    for value in (0.0, 1e6, 3.7e7):
        for d in (-0.2, -0.01, 0.0, 0.03):
            assert drifted(value, d, 0) == value and all(drifted(value, d, n) >= 0.0 for n in range(8)), "tonight's value is the value; never below 0"
            assert all(drifted(value, d, n + 1) <= drifted(value, d, n) for n in range(8)) or d >= 0, "a falling price never rises with the nights"
    print("ffcore.pricing self-test OK")


if __name__ == "__main__":
    _selftest()
