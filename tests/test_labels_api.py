from typing import Any

import pytest
from fastapi.testclient import TestClient

pytestmark = pytest.mark.usefixtures("storage")


def recipe_body(title: str = "Dumplings") -> dict[str, Any]:
    return {"translations": [{"locale": "en", "title": title, "ingredients": ["flour"]}]}


def test_lists_builtins_then_custom_labels(client: TestClient) -> None:
    created = client.post("/labels", json={"name": "Weeknight"})
    assert created.status_code == 201
    assert created.json()["builtin"] is False
    assert created.json()["key"] == "weeknight"
    assert created.json()["name"] == "Weeknight"

    labels = client.get("/labels").json()

    assert [(item["key"], item["name"], item["builtin"]) for item in labels] == [
        ("kids-friendly", None, True),
        ("thermomix", None, True),
        ("weeknight", "Weeknight", False),
    ]


def test_second_reader_sees_the_same_builtins(client: TestClient, stranger: TestClient) -> None:
    first = client.get("/labels").json()
    second = stranger.get("/labels").json()
    assert [item["id"] for item in first] == [item["id"] for item in second]


@pytest.mark.parametrize(
    "name",
    ["", "   ", "Thermomix", "Kids Friendly"],
    ids=["empty", "blank", "builtin-name", "builtin-slug"],
)
def test_create_label_rejects_blank_or_builtin_key(client: TestClient, name: str) -> None:
    assert client.post("/labels", json={"name": name}).status_code == 422


def test_create_label_rejects_a_duplicate_key(client: TestClient) -> None:
    assert client.post("/labels", json={"name": "Soup"}).status_code == 201
    assert client.post("/labels", json={"name": "Soup!"}).status_code == 422


def test_rename_custom_label(client: TestClient) -> None:
    label_id = client.post("/labels", json={"name": "Weeknight"}).json()["id"]
    client.post("/recipes", json=recipe_body())
    client.put("/recipes/dumplings/labels", json={"label_ids": [label_id]})

    renamed = client.put(f"/labels/{label_id}", json={"name": "Sunday lunch"})

    assert renamed.status_code == 200
    assert renamed.json()["name"] == "Sunday lunch"
    assert renamed.json()["key"] == "sunday-lunch"
    assert renamed.json()["builtin"] is False
    assert client.get("/recipes/dumplings").json()["labels"][0]["name"] == "Sunday lunch"


def test_rename_rejects_a_taken_or_builtin_name(client: TestClient) -> None:
    first = client.post("/labels", json={"name": "Weeknight"}).json()["id"]
    client.post("/labels", json={"name": "Sunday"})

    assert client.put(f"/labels/{first}", json={"name": "Sunday"}).status_code == 422
    assert client.put(f"/labels/{first}", json={"name": "Kids friendly"}).status_code == 422
    names = {item["key"]: item["name"] for item in client.get("/labels").json()}
    assert names["weeknight"] == "Weeknight"


def test_rename_label_is_private(
    client: TestClient, stranger: TestClient, anon: TestClient
) -> None:
    label_id = client.post("/labels", json={"name": "Weeknight"}).json()["id"]
    builtin_id = client.get("/labels").json()[0]["id"]

    assert anon.put(f"/labels/{label_id}", json={"name": "Sunday"}).status_code == 401
    assert stranger.put(f"/labels/{label_id}", json={"name": "Sunday"}).status_code == 404
    assert client.put(f"/labels/{builtin_id}", json={"name": "Sunday"}).status_code == 404


def test_delete_custom_label(client: TestClient) -> None:
    label_id = client.post("/labels", json={"name": "Weeknight"}).json()["id"]

    response = client.delete(f"/labels/{label_id}")

    assert response.status_code == 204
    assert response.content == b""
    assert [item["key"] for item in client.get("/labels").json()] == [
        "kids-friendly",
        "thermomix",
    ]


def test_delete_label_is_private(
    client: TestClient, stranger: TestClient, anon: TestClient
) -> None:
    label_id = client.post("/labels", json={"name": "Weeknight"}).json()["id"]
    builtin_id = client.get("/labels").json()[0]["id"]

    assert anon.delete(f"/labels/{label_id}").status_code == 401
    assert stranger.delete(f"/labels/{label_id}").status_code == 404
    assert client.delete(f"/labels/{builtin_id}").status_code == 404
    assert client.get("/labels").status_code == 200


def test_replace_recipe_labels(client: TestClient) -> None:
    client.post("/recipes", json=recipe_body())
    labels = client.get("/labels").json()
    builtin = labels[0]["id"]
    custom = client.post("/labels", json={"name": "Weeknight"}).json()["id"]

    response = client.put(
        "/recipes/dumplings/labels", json={"label_ids": [custom, builtin, custom]}
    )

    assert response.status_code == 200
    assert [item["key"] for item in response.json()["labels"]] == ["kids-friendly", "weeknight"]
    assert [item["key"] for item in client.get("/recipes").json()[0]["labels"]] == [
        "kids-friendly",
        "weeknight",
    ]


def test_unknown_or_foreign_label_is_422(client: TestClient, stranger: TestClient) -> None:
    client.post("/recipes", json=recipe_body())
    foreign = stranger.post("/labels", json={"name": "Secret"}).json()["id"]

    assert (
        client.put(
            "/recipes/dumplings/labels",
            json={"label_ids": ["00000000-0000-4000-8000-000000000099"]},
        ).status_code
        == 422
    )
    assert client.put("/recipes/dumplings/labels", json={"label_ids": [foreign]}).status_code == 422
    assert client.get("/recipes/dumplings").json()["labels"] == []


def test_filter_recipes_by_label(client: TestClient, stranger: TestClient) -> None:
    client.post("/recipes", json=recipe_body("Dumplings"))
    client.post("/recipes", json=recipe_body("Soup"))
    stranger.post("/recipes", json=recipe_body("Secret"))
    builtin = next(item for item in client.get("/labels").json() if item["key"] == "kids-friendly")
    client.put("/recipes/dumplings/labels", json={"label_ids": [builtin["id"]]})
    custom = client.post("/labels", json={"name": "Weeknight"}).json()["id"]
    client.put("/recipes/soup/labels", json={"label_ids": [custom]})

    dumplings = client.get("/recipes", params={"label": builtin["id"]}).json()
    assert [item["slug"] for item in dumplings] == ["dumplings"]
    assert client.get("/recipes", params={"label": custom}).json()[0]["slug"] == "soup"
    assert stranger.get("/recipes", params={"label": builtin["id"]}).json() == []
    assert client.get("/recipes", params={"label": stranger_label(stranger)}).json() == []
    missing = "00000000-0000-4000-8000-000000000099"
    assert client.get("/recipes", params={"label": missing}).json() == []


def stranger_label(stranger: TestClient) -> str:
    return stranger.post("/labels", json={"name": "Hidden"}).json()["id"]


def test_filter_rejects_a_bad_id(client: TestClient) -> None:
    assert client.get("/recipes", params={"label": "nope"}).status_code == 422


def test_labels_require_sign_in(anon: TestClient) -> None:
    assert anon.get("/labels").status_code == 401
    assert anon.post("/labels", json={"name": "Soup"}).status_code == 401


def test_openapi_describes_labels(client: TestClient) -> None:
    paths = client.get("/openapi.json").json()["paths"]
    assert paths["/labels"]["get"]["security"]
    assert paths["/labels"]["post"]["security"]
    assert paths["/labels/{label_id}"]["put"]["security"]
    assert paths["/labels/{label_id}"]["delete"]["security"]
    assert paths["/recipes/{slug}/labels"]["put"]["security"]
