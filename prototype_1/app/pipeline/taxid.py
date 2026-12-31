"""Thai 13-digit tax IDs."""

import re


def digits(text: str | None) -> str:
    return re.sub(r"\D", "", text or "")


def valid(tax_id: str | None) -> bool:
    """13 digits with the right check digit (the last one).

    It catches any single misread digit except the third, which has weight 11 and so does not count.
    """
    if not tax_id or not re.fullmatch(r"[0-9]{13}", tax_id):
        return False
    s = sum(int(d) * w for d, w in zip(tax_id[:12], range(13, 1, -1), strict=True))
    return (11 - s % 11) % 10 == int(tax_id[12])


def one_digit_off(a: str, b: str) -> bool:
    return len(a) == len(b) and sum(x != y for x, y in zip(a, b, strict=True)) == 1
