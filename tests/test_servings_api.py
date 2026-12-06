from typing import Any

import pytest
from fastapi.testclient import TestClient

pytestmark = pytest.mark.usefixtures("storage")


def recipe_body(**overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "servings": 4,
        "translations": [
            {
                "locale": "en",
                "title": "Dumplings",
                "ingredients": ["200 g flour", "1/2 tsp salt", "salt"],
            },
            {"locale": "pl", "title": "Pierogi", "ingredients": ["2–3 łyżki", "szczypta"]},
        ],
    }
    body.update(overrides)
    return body


def test_change_servings_scales_every_translation(client: TestClient) -> None:
    client.post("/recipes", json=recipe_body())

    response = client.post("/recipes/dumplings/servings", json={"servings": 2})

    assert response.status_code == 200
    assert response.json()["servings"] == 2
    assert response.json()["locale"] == "en"
    assert response.json()["ingredients"] == ["100 g flour", "1/4 tsp salt", "salt"]
    polish = client.get("/recipes/dumplings", params={"locale": "pl"}).json()
    assert polish["ingredients"] == ["1–1 1/2 łyżki", "szczypta"]


def test_same_servings_leaves_the_text_alone(client: TestClient) -> None:
    client.post("/recipes", json=recipe_body())
    client.put(
        "/recipes/dumplings/ingredients",
        json={"locale": "en", "ingredients": ["½ cup milk"]},
    )

    response = client.post("/recipes/dumplings/servings", json={"servings": 4})

    assert response.status_code == 200
    assert response.json()["ingredients"] == ["½ cup milk"]


def test_unknown_servings_is_422(client: TestClient) -> None:
    client.post("/recipes", json=recipe_body(servings=None))

    response = client.post("/recipes/dumplings/servings", json={"servings": 2})

    assert response.status_code == 422
    assert response.json() == {"detail": "servings unknown"}


def test_servings_rejects_zero(client: TestClient) -> None:
    client.post("/recipes", json=recipe_body())
    assert client.post("/recipes/dumplings/servings", json={"servings": 0}).status_code == 422


def test_servings_are_private(client: TestClient, stranger: TestClient, anon: TestClient) -> None:
    client.post("/recipes", json=recipe_body())

    assert anon.post("/recipes/dumplings/servings", json={"servings": 2}).status_code == 401
    assert stranger.post("/recipes/dumplings/servings", json={"servings": 2}).status_code == 404
    assert client.get("/recipes/dumplings").json()["ingredients"] == [
        "200 g flour",
        "1/2 tsp salt",
        "salt",
    ]


def test_openapi_describes_servings(client: TestClient) -> None:
    route = client.get("/openapi.json").json()["paths"]["/recipes/{slug}/servings"]["post"]
    assert route["security"]
    assert route["responses"]["200"]["content"]["application/json"]["schema"]["$ref"].endswith(
        "/RecipeDetail"
    )
