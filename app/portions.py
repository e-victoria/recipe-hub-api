import math
import re
from fractions import Fraction

# Unicode fractions a recipe line may start with. Anything else is left untouched.
_FRACTIONS = {
    "½": Fraction(1, 2),
    "¼": Fraction(1, 4),
    "¾": Fraction(3, 4),
    "⅓": Fraction(1, 3),
    "⅔": Fraction(2, 3),
}
_UNI = "".join(_FRACTIONS)
_QUARTER_TEXT = {Fraction(1, 4): "1/4", Fraction(1, 2): "1/2", Fraction(3, 4): "3/4"}

# The first alternative that matches wins, so mixed numbers come before bare integers.
_QTY = re.compile(
    r"(?P<whole>\d+)\s+(?P<num>\d+)/(?P<den>[1-9]\d*)"
    rf"|(?P<uwhole>\d+)\s*(?P<uni>[{_UNI}])"
    r"|(?P<n>\d+)/(?P<d>[1-9]\d*)"
    r"|(?P<dec>\d+\.\d+)"
    r"|(?P<integer>\d+)"
    rf"|(?P<uchar>[{_UNI}])"
)
_RANGE = re.compile(r"\s*[-–]\s*")


def _amount(match: re.Match[str]) -> Fraction:
    if match.group("whole") is not None:
        return Fraction(int(match.group("whole"))) + Fraction(
            int(match.group("num")), int(match.group("den"))
        )
    if match.group("uwhole") is not None:
        return Fraction(int(match.group("uwhole"))) + _FRACTIONS[match.group("uni")]
    if match.group("n") is not None:
        return Fraction(int(match.group("n")), int(match.group("d")))
    if match.group("dec") is not None:
        return Fraction(match.group("dec"))
    if match.group("integer") is not None:
        return Fraction(int(match.group("integer")))
    return _FRACTIONS[match.group("uchar")]


def _round_half_up(value: Fraction) -> int:
    """Nearest integer, with halves going up. `value` is not negative."""
    return math.floor(value + Fraction(1, 2))


def round_amount(value: Fraction) -> Fraction:
    """Integers from 10 up; below that, the nearest quarter."""
    if value >= 10:
        return Fraction(_round_half_up(value))
    return Fraction(_round_half_up(value * 4), 4)


def format_amount(value: Fraction) -> str:
    """Whole numbers stay whole. Quarters below 10 are written as fractions."""
    whole = int(value)
    rest = value - whole
    if rest == 0:
        return str(whole)
    fraction = _QUARTER_TEXT[rest]
    if whole == 0:
        return fraction
    return f"{whole} {fraction}"


def scale_line(line: str, factor: Fraction | float | int) -> str:
    """Scale the first quantity on `line` by `factor`. The rest of the line stays as it is.

    A leading integer, decimal, fraction, unicode fraction, mixed number or range is scaled.
    A line with no leading quantity ("salt", "to taste") is returned unchanged. Only the
    first quantity is touched, so "2 eggs and 1 yolk" changes the 2 and leaves the 1.
    """
    ratio = factor if isinstance(factor, Fraction) else Fraction(factor)
    found = _QTY.match(line)
    if found is None:
        return line
    first = _amount(found)
    rest = line[found.end() :]
    separator = _RANGE.match(rest)
    if separator is not None:
        second = _QTY.match(rest[separator.end() :])
        if second is not None:
            tail = rest[separator.end() + second.end() :]
            return (
                format_amount(round_amount(first * ratio))
                + rest[: separator.end()]
                + format_amount(round_amount(_amount(second) * ratio))
                + tail
            )
    return format_amount(round_amount(first * ratio)) + rest


def scale_ingredients(lines: list[str], factor: Fraction | float | int) -> list[str]:
    return [scale_line(line, factor) for line in lines]
