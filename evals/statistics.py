"""The two statistics in the report, written out because each is only a few lines."""

from math import comb, sqrt


def interval(hits: int, total: int, z: float = 1.96) -> tuple[float, float]:
    """95% Wilson interval for a share. Unlike the simple formula, it stays between 0 and 1."""
    if not total:
        return 0.0, 1.0
    share = hits / total
    middle = share + z * z / (2 * total)
    margin = z * sqrt(share * (1 - share) / total + z * z / (4 * total * total))
    scale = 1 + z * z / total
    return (middle - margin) / scale, (middle + margin) / scale


def mcnemar(only_first: int, only_second: int) -> float:
    """Exact p-value for two systems that answered the same questions.

    Only the questions where exactly one system is right carry information. If the systems were
    equally good, each of those would be a coin toss.
    """
    total = only_first + only_second
    if not total:
        return 1.0
    tail = sum(comb(total, k) for k in range(min(only_first, only_second) + 1)) / 2**total
    return min(1.0, 2 * tail)
