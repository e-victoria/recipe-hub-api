from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.assistant import (
    AssistantUnavailable,
    NutritionProposal,
    ProposedMicronutrient,
    get_assistant,
    get_nutrition_assistant,
    to_nutrition,
)
from app.main import app
from app.models import RecipeNutrition
from app.ratelimit import RateLimiter, get_rate_limits

pytestmark = pytest.mark.usefixtures("storage")


def recipe_body() -> dict[str, Any]:
    return {
        "servings": 4,
        "translations": [{"locale": "en", "title": "Dumplings", "ingredients": ["200 g flour"]}],
    }


def nutrition_body(**overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "basis": "serving",
        "calories_kcal": 240,
        "protein_g": 8.5,
        "fat_g": 3,
        "carbohydrate_g": 40,
        "fiber_g": 2,
        "micronutrients": [{"code": "iron_mg", "amount": 1.5}],
    }
    body.update(overrides)
    return body


def empty_nutrition() -> dict[str, Any]:
    return nutrition_body(
        calories_kcal=None,
        protein_g=None,
        fat_g=None,
        carbohydrate_g=None,
        fiber_g=None,
        micronutrients=[],
    )


class FakeNutrition:
    def __init__(self) -> None:
        self.calls: list[Any] = []
        self.proposal = NutritionProposal(
            calories_kcal="240",
            protein_g=8.5,
            fat_g=3,
            carbohydrate_g=40,
            fiber_g=2,
            micronutrients=[
                ProposedMicronutrient(code="iron_mg", amount="1.5"),
                ProposedMicronutrient(code="unicorn_mg", amount=4),
                ProposedMicronutrient(code="iron_mg", amount=9),
            ],
        )
        self.error: Exception | None = None

    def estimate(self, body: Any) -> NutritionProposal:
        self.calls.append(body)
        if self.error:
            raise self.error
        return self.proposal


@pytest.fixture
def estimator(anon: TestClient) -> Iterator[FakeNutrition]:
    fake = FakeNutrition()
    app.dependency_overrides[get_nutrition_assistant] = lambda: fake
    yield fake


def test_put_nutrition_shows_on_detail_and_summary(client: TestClient) -> None:
    client.post("/recipes", json=recipe_body())

    response = client.put("/recipes/dumplings/nutrition", json=nutrition_body())

    assert response.status_code == 200
    nutrition = response.json()["nutrition"]
    assert nutrition == {
        "basis": "serving",
        "source": "manual",
        "calories_kcal": 240,
        "protein_g": 8.5,
        "fat_g": 3.0,
        "carbohydrate_g": 40.0,
        "fiber_g": 2.0,
        "micronutrients": [{"code": "iron_mg", "amount": 1.5}],
    }
    assert client.get("/recipes").json()[0]["nutrition"]["calories_kcal"] == 240


def test_empty_nutrition_deletes_the_row(client: TestClient, db: sessionmaker[Session]) -> None:
    client.post("/recipes", json=recipe_body())
    client.put("/recipes/dumplings/nutrition", json=nutrition_body())

    response = client.put("/recipes/dumplings/nutrition", json=empty_nutrition())

    assert response.status_code == 200
    assert response.json()["nutrition"] is None
    with db() as session:
        assert session.scalars(select(RecipeNutrition)).all() == []


def test_zero_calories_is_stored(client: TestClient) -> None:
    client.post("/recipes", json=recipe_body())

    response = client.put(
        "/recipes/dumplings/nutrition",
        json=nutrition_body(calories_kcal=0, protein_g=0, micronutrients=[]),
    )

    assert response.status_code == 200
    assert response.json()["nutrition"]["calories_kcal"] == 0
    assert response.json()["nutrition"]["protein_g"] == 0


@pytest.mark.parametrize(
    "body",
    [
        nutrition_body(calories_kcal=-1),
        nutrition_body(
            micronutrients=[
                {"code": "iron_mg", "amount": 1},
                {"code": "iron_mg", "amount": 2},
            ]
        ),
        nutrition_body(micronutrients=[{"code": "unicorn_mg", "amount": 1}]),
        nutrition_body(source="estimated"),
        nutrition_body(basis="plate"),
    ],
    ids=["negative", "duplicate", "unknown-code", "source-field", "basis"],
)
def test_put_nutrition_rejects_invalid_input(client: TestClient, body: dict[str, Any]) -> None:
    client.post("/recipes", json=recipe_body())

    assert client.put("/recipes/dumplings/nutrition", json=body).status_code == 422


def test_put_nutrition_is_private(
    client: TestClient, stranger: TestClient, anon: TestClient
) -> None:
    client.post("/recipes", json=recipe_body())

    assert anon.put("/recipes/dumplings/nutrition", json=nutrition_body()).status_code == 401
    assert stranger.put("/recipes/dumplings/nutrition", json=nutrition_body()).status_code == 404
    assert client.get("/recipes/dumplings").json()["nutrition"] is None


def test_openapi_describes_nutrition(client: TestClient) -> None:
    paths = client.get("/openapi.json").json()["paths"]

    assert paths["/recipes/{slug}/nutrition"]["put"]["security"]
    assert paths["/recipes/{slug}/nutrition/estimate"]["post"]["security"]
    assert paths["/assistant/nutrition"]["post"]["security"]


def test_estimate_fills_a_recipe_that_has_no_nutrition(
    client: TestClient, estimator: FakeNutrition
) -> None:
    client.post("/recipes", json=recipe_body())

    response = client.post("/recipes/dumplings/nutrition/estimate")

    assert response.status_code == 200
    nutrition = response.json()["nutrition"]
    assert nutrition["source"] == "estimated"
    assert nutrition["calories_kcal"] == 240
    assert client.get("/recipes").json()[0]["nutrition"]["source"] == "estimated"
    assert estimator.calls[0].ingredients == ["200 g flour"]

    again = client.post("/recipes/dumplings/nutrition/estimate")
    assert again.status_code == 200
    assert len(estimator.calls) == 1


def test_estimate_leaves_manual_nutrition_and_skips_an_empty_list(
    client: TestClient, estimator: FakeNutrition
) -> None:
    client.post("/recipes", json=recipe_body())
    client.put("/recipes/dumplings/nutrition", json=nutrition_body())
    client.post(
        "/recipes",
        json={
            "translations": [{"locale": "en", "title": "Soup", "ingredients": []}],
        },
    )

    kept = client.post("/recipes/dumplings/nutrition/estimate")
    empty = client.post("/recipes/soup/nutrition/estimate")

    assert kept.json()["nutrition"]["source"] == "manual"
    assert empty.json()["nutrition"] is None
    assert estimator.calls == []


def test_estimate_is_private_and_needs_the_assistant(
    client: TestClient, stranger: TestClient, anon: TestClient
) -> None:
    client.post("/recipes", json=recipe_body())
    app.dependency_overrides[get_nutrition_assistant] = lambda: None

    assert anon.post("/recipes/dumplings/nutrition/estimate").status_code == 401
    assert stranger.post("/recipes/dumplings/nutrition/estimate").status_code == 404
    missing = client.post("/recipes/dumplings/nutrition/estimate")
    assert missing.status_code == 503
    assert client.get("/recipes/dumplings").json()["nutrition"] is None


def test_estimate_reports_an_unavailable_assistant(
    client: TestClient, estimator: FakeNutrition
) -> None:
    client.post("/recipes", json=recipe_body())
    estimator.error = AssistantUnavailable("down")

    assert client.post("/recipes/dumplings/nutrition/estimate").status_code == 502
    assert client.get("/recipes/dumplings").json()["nutrition"] is None


def test_estimate_returns_numbers_and_saves_nothing(
    client: TestClient, estimator: FakeNutrition
) -> None:
    client.post("/recipes", json=recipe_body())

    response = client.post(
        "/assistant/nutrition",
        json={"locale": "en", "title": "Dumplings", "servings": 4, "ingredients": ["200 g flour"]},
    )

    assert response.status_code == 200
    assert response.json()["source"] == "estimated"
    assert response.json()["basis"] == "serving"
    assert response.json()["calories_kcal"] == 240
    assert response.json()["protein_g"] == 8.5
    assert response.json()["micronutrients"] == [{"code": "iron_mg", "amount": 1.5}]
    assert client.get("/recipes/dumplings").json()["nutrition"] is None
    assert estimator.calls[0].title == "Dumplings"


def test_estimate_uses_recipe_basis_without_servings(
    client: TestClient, estimator: FakeNutrition
) -> None:
    response = client.post(
        "/assistant/nutrition",
        json={"locale": "pl", "title": "Pierogi", "servings": None, "ingredients": ["mąka"]},
    )

    assert response.status_code == 200
    assert response.json()["basis"] == "recipe"


def test_estimate_rejects_invalid_input(client: TestClient, estimator: FakeNutrition) -> None:
    body = {"locale": "en", "title": " ", "servings": 0, "ingredients": ["x" * 2001]}
    assert client.post("/assistant/nutrition", json=body).status_code == 422
    assert estimator.calls == []


def test_estimate_requires_sign_in(anon: TestClient, estimator: FakeNutrition) -> None:
    response = anon.post(
        "/assistant/nutrition",
        json={"locale": "en", "title": "Soup", "servings": 2, "ingredients": ["water"]},
    )
    assert response.status_code == 401
    assert estimator.calls == []


def test_estimate_is_503_when_not_configured(client: TestClient) -> None:
    app.dependency_overrides[get_nutrition_assistant] = lambda: None

    response = client.post(
        "/assistant/nutrition",
        json={"locale": "en", "title": "Soup", "servings": 2, "ingredients": ["water"]},
    )
    assert response.status_code == 503


def test_estimate_is_502_when_unusable(client: TestClient, estimator: FakeNutrition) -> None:
    estimator.error = AssistantUnavailable()

    response = client.post(
        "/assistant/nutrition",
        json={"locale": "en", "title": "Soup", "servings": 2, "ingredients": ["water"]},
    )
    assert response.status_code == 502
    assert response.json() == {"detail": "assistant unavailable"}


def test_estimate_is_rate_limited_with_ingredient_advice(
    client: TestClient, estimator: FakeNutrition
) -> None:
    app.dependency_overrides[get_rate_limits]().assistant = RateLimiter(1, 60)
    app.dependency_overrides[get_assistant] = lambda: estimator
    body = {"locale": "en", "title": "Soup", "servings": 2, "ingredients": ["water"]}

    assert client.post("/assistant/nutrition", json=body).status_code == 200
    advice = {
        "locale": "en",
        "reply_locale": "en",
        "ingredients": ["water"],
        "request": "more salt",
    }
    assert client.post("/assistant/ingredients", json=advice).status_code == 429


def test_to_nutrition_drops_unknown_codes_and_coerces_numbers() -> None:
    proposal = NutritionProposal(
        calories_kcal="10.5",
        protein_g="1",
        micronutrients=[
            ProposedMicronutrient(code="sodium_mg", amount="12"),
            ProposedMicronutrient(code="nope", amount=1),
            ProposedMicronutrient(code="sodium_mg", amount=99),
            ProposedMicronutrient(code="iron_mg", amount=-1),
        ],
    )

    nutrition = to_nutrition(proposal, servings=2)

    assert nutrition.calories_kcal == 11
    assert nutrition.protein_g == 1
    assert nutrition.basis == "serving"
    assert [item.code for item in nutrition.micronutrients] == ["sodium_mg"]
    assert nutrition.micronutrients[0].amount == 12
