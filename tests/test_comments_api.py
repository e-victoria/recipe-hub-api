import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import update
from sqlalchemy.orm import Session, sessionmaker

from app.models import RecipeComment

pytestmark = pytest.mark.usefixtures("storage")


def recipe_body() -> dict[str, Any]:
    return {"translations": [{"locale": "en", "title": "Dumplings"}]}


def test_comments_are_listed_oldest_first(client: TestClient, db: sessionmaker[Session]) -> None:
    client.post("/recipes", json=recipe_body())
    first = client.post("/recipes/dumplings/comments", json={"body": "  Needs salt  "})
    second = client.post("/recipes/dumplings/comments", json={"body": "Better tomorrow"})
    assert first.status_code == 201
    assert first.json()["body"] == "Needs salt"
    with db() as session, session.begin():
        session.execute(
            update(RecipeComment)
            .where(RecipeComment.id == uuid.UUID(first.json()["id"]))
            .values(created_at=datetime(2026, 1, 2, tzinfo=UTC))
        )
        session.execute(
            update(RecipeComment)
            .where(RecipeComment.id == uuid.UUID(second.json()["id"]))
            .values(created_at=datetime(2026, 1, 1, tzinfo=UTC))
        )

    comments = client.get("/recipes/dumplings/comments").json()

    assert [item["body"] for item in comments] == ["Better tomorrow", "Needs salt"]
    assert comments[0]["id"] == second.json()["id"]


def test_comment_rejects_blank_or_long_body(client: TestClient) -> None:
    client.post("/recipes", json=recipe_body())

    assert client.post("/recipes/dumplings/comments", json={"body": "   "}).status_code == 422
    assert client.post("/recipes/dumplings/comments", json={"body": "x" * 2001}).status_code == 422


def test_delete_comment(client: TestClient) -> None:
    client.post("/recipes", json=recipe_body())
    comment_id = client.post("/recipes/dumplings/comments", json={"body": "Note"}).json()["id"]

    response = client.delete(f"/recipes/dumplings/comments/{comment_id}")

    assert response.status_code == 204
    assert client.get("/recipes/dumplings/comments").json() == []


def test_comments_are_private(client: TestClient, stranger: TestClient, anon: TestClient) -> None:
    client.post("/recipes", json=recipe_body())
    comment_id = client.post("/recipes/dumplings/comments", json={"body": "Note"}).json()["id"]

    assert anon.get("/recipes/dumplings/comments").status_code == 401
    assert anon.post("/recipes/dumplings/comments", json={"body": "Hi"}).status_code == 401
    assert stranger.get("/recipes/dumplings/comments").status_code == 404
    assert stranger.post("/recipes/dumplings/comments", json={"body": "Hi"}).status_code == 404
    assert stranger.delete(f"/recipes/dumplings/comments/{comment_id}").status_code == 404
    assert client.delete(f"/recipes/dumplings/comments/{comment_id}").status_code == 204


def test_delete_unknown_comment_is_404(client: TestClient) -> None:
    client.post("/recipes", json=recipe_body())
    missing = "00000000-0000-4000-8000-000000000099"
    assert client.delete(f"/recipes/dumplings/comments/{missing}").status_code == 404


def test_openapi_describes_comments(client: TestClient) -> None:
    paths = client.get("/openapi.json").json()["paths"]
    assert paths["/recipes/{slug}/comments"]["get"]["security"]
    assert paths["/recipes/{slug}/comments"]["post"]["security"]
    assert paths["/recipes/{slug}/comments/{comment_id}"]["delete"]["security"]
