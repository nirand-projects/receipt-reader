"""Share an amount over several items. Pure arithmetic in satang."""


def split(amount: int, weights: list[int]) -> list[int]:
    """`amount` divided in proportion to `weights`; the parts always add up to `amount` exactly."""
    total = sum(weights)
    if total <= 0 or min(weights, default=0) < 0:
        raise ValueError("nothing to share the amount over")
    parts = [amount * w // total for w in weights]
    # what rounding left over goes, one satang each, to the parts that lost the most
    order = sorted(range(len(weights)), key=lambda i: (-(amount * weights[i] % total), -weights[i]))
    for i in order[:amount - sum(parts)]:
        parts[i] += 1
    return parts
