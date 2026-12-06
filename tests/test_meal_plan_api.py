from typing import Any

from fastapi.testclient import TestClient


def recipe(title: str, **translation: Any) -> dict[str, Any]:
    text = {"locale": "en", "title": title}
    text.update(translation)
    return {"servings": 4, "translations": [text]}


def test_plan_a_meal_and_list_it(client: TestClient) -> None:
    client.post(
        "/recipes",
        json={
            "translations": [
                {"locale": "en", "title": "Dumplings"},
                {"locale": "pl", "title": "Pierogi"},
            ]
        },
    )
    ada = client.post("/family", json={"name": "Ada"}).json()["id"]
    bea = client.post("/family", json={"name": "Bea"}).json()["id"]

    created = client.post(
        "/meal-plan",
        json={
            "member_id": bea,
            "recipe_slug": "dumplings",
            "day": "2026-12-06",
            "slot": "dinner",
            "servings": 2,
        },
    )
    assert created.status_code == 201
    lunch = client.post(
        "/meal-plan",
        json={"member_id": ada, "recipe_slug": "dumplings", "day": "2026-12-06", "slot": "lunch"},
    )
    assert lunch.status_code == 201

    listed = client.get("/meal-plan", params={"start": "2026-12-06", "end": "2026-12-06"}).json()
    assert [(item["slot"], item["member_id"]) for item in listed] == [
        ("lunch", ada),
        ("dinner", bea),
    ]
    assert listed[1]["recipe_slug"] == "dumplings"
    assert listed[1]["recipe_title"] in {"Dumplings", "Pierogi"}
    assert listed[1]["servings"] == 2

    polish = client.get(
        "/meal-plan", params={"start": "2026-12-06", "end": "2026-12-06", "locale": "pl"}
    ).json()
    assert polish[1]["recipe_title"] == "Pierogi"

    outside = client.get("/meal-plan", params={"start": "2026-12-07", "end": "2026-12-07"}).json()
    assert outside == []


def test_second_dish_in_the_same_slot_is_409(client: TestClient) -> None:
    client.post("/recipes", json=recipe("Dumplings"))
    client.post("/recipes", json=recipe("Soup"))
    member_id = client.post("/family", json={"name": "Ada"}).json()["id"]
    body = {
        "member_id": member_id,
        "recipe_slug": "dumplings",
        "day": "2026-12-06",
        "slot": "breakfast",
    }
    assert client.post("/meal-plan", json=body).status_code == 201
    conflict = client.post("/meal-plan", json=body | {"recipe_slug": "soup"})
    assert conflict.status_code == 409
    assert conflict.json() == {"detail": "meal already planned"}


def test_update_meal(client: TestClient) -> None:
    client.post("/recipes", json=recipe("Dumplings"))
    client.post("/recipes", json=recipe("Soup"))
    member_id = client.post("/family", json={"name": "Ada"}).json()["id"]
    entry_id = client.post(
        "/meal-plan",
        json={
            "member_id": member_id,
            "recipe_slug": "dumplings",
            "day": "2026-12-06",
            "slot": "lunch",
        },
    ).json()["id"]

    updated = client.put(
        f"/meal-plan/{entry_id}",
        json={"recipe_slug": "soup", "day": "2026-12-07", "slot": "dinner", "servings": 1},
    )

    assert updated.status_code == 200
    assert updated.json()["recipe_slug"] == "soup"
    assert updated.json()["day"] == "2026-12-07"
    assert updated.json()["slot"] == "dinner"
    assert updated.json()["servings"] == 1


def test_update_can_move_a_meal_to_another_person(client: TestClient) -> None:
    client.post("/recipes", json=recipe("Dumplings"))
    ada = client.post("/family", json={"name": "Ada"}).json()["id"]
    bea = client.post("/family", json={"name": "Bea"}).json()["id"]
    entry_id = client.post(
        "/meal-plan",
        json={
            "member_id": ada,
            "recipe_slug": "dumplings",
            "day": "2026-12-06",
            "slot": "lunch",
        },
    ).json()["id"]

    updated = client.put(
        f"/meal-plan/{entry_id}",
        json={
            "member_id": bea,
            "recipe_slug": "dumplings",
            "day": "2026-12-06",
            "slot": "dinner",
            "servings": 2,
        },
    )

    assert updated.status_code == 200
    assert updated.json()["member_id"] == bea
    assert updated.json()["slot"] == "dinner"
    assert updated.json()["servings"] == 2


def test_update_rejects_someone_elses_family_member(
    client: TestClient, stranger: TestClient
) -> None:
    client.post("/recipes", json=recipe("Dumplings"))
    ada = client.post("/family", json={"name": "Ada"}).json()["id"]
    olek = stranger.post("/family", json={"name": "Olek"}).json()["id"]
    entry_id = client.post(
        "/meal-plan",
        json={
            "member_id": ada,
            "recipe_slug": "dumplings",
            "day": "2026-12-06",
            "slot": "lunch",
        },
    ).json()["id"]

    response = client.put(
        f"/meal-plan/{entry_id}",
        json={"member_id": olek, "recipe_slug": "dumplings", "day": "2026-12-06", "slot": "lunch"},
    )

    assert response.status_code == 404
    assert (
        client.get("/meal-plan", params={"start": "2026-12-06", "end": "2026-12-06"}).json()[0][
            "member_id"
        ]
        == ada
    )


def test_update_into_a_taken_slot_is_409(client: TestClient) -> None:
    client.post("/recipes", json=recipe("Dumplings"))
    member_id = client.post("/family", json={"name": "Ada"}).json()["id"]
    first = {
        "member_id": member_id,
        "recipe_slug": "dumplings",
        "day": "2026-12-06",
        "slot": "lunch",
    }
    client.post("/meal-plan", json=first)
    other = client.post("/meal-plan", json=first | {"slot": "dinner"}).json()["id"]

    response = client.put(
        f"/meal-plan/{other}",
        json={"recipe_slug": "dumplings", "day": "2026-12-06", "slot": "lunch"},
    )
    assert response.status_code == 409


def test_meal_plan_rejects_a_bad_range(client: TestClient) -> None:
    assert (
        client.get("/meal-plan", params={"start": "2026-12-08", "end": "2026-12-01"}).status_code
        == 422
    )
    # 1 Jan through 1 Feb is 32 inclusive days.
    assert (
        client.get("/meal-plan", params={"start": "2026-01-01", "end": "2026-02-01"}).status_code
        == 422
    )
    assert (
        client.get("/meal-plan", params={"start": "2026-01-01", "end": "2026-01-31"}).status_code
        == 200
    )


def test_meal_plan_is_private(client: TestClient, stranger: TestClient, anon: TestClient) -> None:
    client.post("/recipes", json=recipe("Dumplings"))
    member_id = client.post("/family", json={"name": "Ada"}).json()["id"]
    entry_id = client.post(
        "/meal-plan",
        json={
            "member_id": member_id,
            "recipe_slug": "dumplings",
            "day": "2026-12-06",
            "slot": "snack",
        },
    ).json()["id"]
    stranger_member = stranger.post("/family", json={"name": "Olek"}).json()["id"]

    listed = anon.get("/meal-plan", params={"start": "2026-12-06", "end": "2026-12-06"})
    assert listed.status_code == 401
    assert (
        anon.post(
            "/meal-plan",
            json={
                "member_id": member_id,
                "recipe_slug": "dumplings",
                "day": "2026-12-07",
                "slot": "lunch",
            },
        ).status_code
        == 401
    )
    assert (
        stranger.post(
            "/meal-plan",
            json={
                "member_id": member_id,
                "recipe_slug": "dumplings",
                "day": "2026-12-07",
                "slot": "lunch",
            },
        ).status_code
        == 404
    )
    assert (
        client.post(
            "/meal-plan",
            json={
                "member_id": stranger_member,
                "recipe_slug": "dumplings",
                "day": "2026-12-07",
                "slot": "lunch",
            },
        ).status_code
        == 404
    )
    assert (
        client.post(
            "/meal-plan",
            json={
                "member_id": member_id,
                "recipe_slug": "missing",
                "day": "2026-12-07",
                "slot": "lunch",
            },
        ).status_code
        == 404
    )
    assert stranger.delete(f"/meal-plan/{entry_id}").status_code == 404
    assert (
        stranger.put(
            f"/meal-plan/{entry_id}",
            json={"recipe_slug": "dumplings", "day": "2026-12-08", "slot": "lunch"},
        ).status_code
        == 404
    )

    assert client.delete(f"/meal-plan/{entry_id}").status_code == 204
    left = client.get("/meal-plan", params={"start": "2026-12-06", "end": "2026-12-06"})
    assert left.json() == []


def test_meal_plan_rejects_a_bad_slot(client: TestClient) -> None:
    client.post("/recipes", json=recipe("Dumplings"))
    member_id = client.post("/family", json={"name": "Ada"}).json()["id"]
    response = client.post(
        "/meal-plan",
        json={
            "member_id": member_id,
            "recipe_slug": "dumplings",
            "day": "2026-12-06",
            "slot": "brunch",
        },
    )
    assert response.status_code == 422


def test_openapi_describes_meal_plan(client: TestClient) -> None:
    paths = client.get("/openapi.json").json()["paths"]
    assert paths["/meal-plan"]["get"]["security"]
    assert paths["/meal-plan"]["post"]["security"]
    assert paths["/meal-plan/{entry_id}"]["put"]["security"]
    assert paths["/meal-plan/{entry_id}"]["delete"]["security"]
