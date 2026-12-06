from fractions import Fraction

import pytest

from app.portions import scale_ingredients, scale_line


@pytest.mark.parametrize(
    ("line", "factor", "expected"),
    [
        ("200 g flour", Fraction(1, 2), "100 g flour"),
        ("1.5 tsp vanilla", 2, "3 tsp vanilla"),
        ("1/2 cup milk", 2, "1 cup milk"),
        ("½ cup milk", 2, "1 cup milk"),
        ("¼ tsp", 1, "1/4 tsp"),
        ("¾ tsp", 1, "3/4 tsp"),
        ("⅓ cup", 3, "1 cup"),
        ("⅔ cup", 3, "2 cup"),
        ("1 1/2 cups", 2, "3 cups"),
        ("1 1/2 cups", 1, "1 1/2 cups"),
        ("2-3 tbsp", 2, "4-6 tbsp"),
        ("2–3 tbsp", Fraction(1, 2), "1–1 1/2 tbsp"),
        ("2 - 3 tbsp", 2, "4 - 6 tbsp"),
        ("2 eggs and 1 yolk", 2, "4 eggs and 1 yolk"),
        ("200  g  flour", Fraction(1, 2), "100  g  flour"),
        ("salt", 2, "salt"),
        ("a pinch of salt", 2, "a pinch of salt"),
        ("to taste", 2, "to taste"),
        ("0.25 tsp", 1, "1/4 tsp"),
        ("0.5 tsp", 1, "1/2 tsp"),
        ("0.75 tsp", 1, "3/4 tsp"),
        ("1.5 tsp", 1, "1 1/2 tsp"),
        ("2 tsp", 1, "2 tsp"),
        ("10.4 g", 1, "10 g"),
        ("10.5 g", 1, "11 g"),
        ("9.9 g", 1, "10 g"),
        ("6 g", 2, "12 g"),
        ("3 tbsp", Fraction(1, 2), "1 1/2 tbsp"),
        ("1/2-1 tsp", 2, "1-2 tsp"),
        ("1½ cups", 2, "3 cups"),
    ],
)
def test_scale_line(line: str, factor: Fraction | int, expected: str) -> None:
    assert scale_line(line, factor) == expected


def test_scale_ingredients_scales_each_line() -> None:
    assert scale_ingredients(["200 g flour", "salt", "1/2 tsp"], Fraction(1, 2)) == [
        "100 g flour",
        "salt",
        "1/4 tsp",
    ]
