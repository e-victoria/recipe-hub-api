from typing import Any

from fastapi.testclient import TestClient


def member_body(**overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "name": "Ada",
        "preferences": "No nuts",
        "daily_calories": 1800,
        "health_conditions": None,
    }
    body.update(overrides)
    return body


def test_family_member_round_trip(client: TestClient) -> None:
    created = client.post("/family", json=member_body(name="  Bea  ", preferences="  "))
    assert created.status_code == 201
    body = created.json()
    assert body["name"] == "Bea"
    assert body["preferences"] is None
    assert body["daily_calories"] == 1800
    assert body["created_at"]

    client.post("/family", json=member_body(name="Ada"))
    names = [item["name"] for item in client.get("/family").json()]
    assert names == ["Ada", "Bea"]

    fetched = client.get(f"/family/{body['id']}")
    assert fetched.status_code == 200
    assert fetched.json()["name"] == "Bea"

    updated = client.put(
        f"/family/{body['id']}",
        json=member_body(name="Bea", preferences="Mild", daily_calories=2000),
    )
    assert updated.status_code == 200
    assert updated.json()["preferences"] == "Mild"
    assert updated.json()["daily_calories"] == 2000

    deleted = client.delete(f"/family/{body['id']}")
    assert deleted.status_code == 204
    assert [item["name"] for item in client.get("/family").json()] == ["Ada"]


def test_family_rejects_a_blank_name(client: TestClient) -> None:
    assert client.post("/family", json=member_body(name="  ")).status_code == 422
    assert client.post("/family", json=member_body(daily_calories=20001)).status_code == 422
    assert client.post("/family", json=member_body(daily_calories=-1)).status_code == 422


def test_family_is_private(client: TestClient, stranger: TestClient, anon: TestClient) -> None:
    member_id = client.post("/family", json=member_body()).json()["id"]

    assert anon.get("/family").status_code == 401
    assert anon.post("/family", json=member_body()).status_code == 401
    assert stranger.get(f"/family/{member_id}").status_code == 404
    assert stranger.put(f"/family/{member_id}", json=member_body(name="Nope")).status_code == 404
    assert stranger.delete(f"/family/{member_id}").status_code == 404
    assert client.get(f"/family/{member_id}").json()["name"] == "Ada"


def test_openapi_describes_family(client: TestClient) -> None:
    paths = client.get("/openapi.json").json()["paths"]
    assert paths["/family"]["get"]["security"]
    assert paths["/family"]["post"]["security"]
    assert {"get", "put", "delete"} <= paths["/family/{member_id}"].keys()
