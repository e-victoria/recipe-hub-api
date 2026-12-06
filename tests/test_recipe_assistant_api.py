from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.assistant import AssistantUnavailable, RecipeProposal, get_recipe_assistant, to_draft
from app.fetch_page import PageFetchError, get_page_loader
from app.main import app
from app.ratelimit import RateLimiter, get_rate_limits

pytestmark = pytest.mark.usefixtures("storage")


class FakeRecipes:
    def __init__(self) -> None:
        self.parsed: list[tuple[str, str]] = []
        self.invented: list[tuple[str, str]] = []
        self.proposal = RecipeProposal(
            title="  Pancakes ",
            description="  ",
            servings="4",
            prep_minutes=10,
            cook_minutes=15,
            ingredients=["1 cup flour", "  ", "1 egg"],
            steps=["Mix", ""],
        )
        self.error: Exception | None = None

    def parse(self, locale: Any, text: str) -> RecipeProposal:
        self.parsed.append((locale, text))
        if self.error:
            raise self.error
        return self.proposal

    def invent(self, locale: Any, request: str) -> RecipeProposal:
        self.invented.append((locale, request))
        if self.error:
            raise self.error
        return self.proposal


class FakePages:
    def __init__(self) -> None:
        self.urls: list[str] = []
        self.page = "Pancakes\n1 cup flour"
        self.error: PageFetchError | None = None

    def text(self, url: str) -> str:
        self.urls.append(url)
        if self.error:
            raise self.error
        return self.page


@pytest.fixture
def recipes(anon: TestClient) -> Iterator[FakeRecipes]:
    fake = FakeRecipes()
    app.dependency_overrides[get_recipe_assistant] = lambda: fake
    yield fake


@pytest.fixture
def pages(anon: TestClient) -> Iterator[FakePages]:
    fake = FakePages()
    app.dependency_overrides[get_page_loader] = lambda: fake
    yield fake


def test_import_text_returns_a_draft_and_saves_nothing(
    client: TestClient, recipes: FakeRecipes, pages: FakePages
) -> None:
    response = client.post(
        "/assistant/import",
        json={"locale": "en", "text": "Pancakes: 1 cup flour. Mix."},
    )

    assert response.status_code == 200
    assert response.json() == {
        "title": "Pancakes",
        "description": None,
        "servings": 4,
        "prep_minutes": 10,
        "cook_minutes": 15,
        "ingredients": ["1 cup flour", "1 egg"],
        "steps": ["Mix"],
    }
    assert pages.urls == []
    assert recipes.parsed[0][1].startswith("Pancakes")
    assert client.get("/recipes").json() == []


def test_import_url_uses_the_page_text(
    client: TestClient, recipes: FakeRecipes, pages: FakePages
) -> None:
    response = client.post(
        "/assistant/import", json={"locale": "pl", "url": "https://example.com/naleśniki"}
    )

    assert response.status_code == 200
    assert pages.urls == ["https://example.com/naleśniki"]
    assert recipes.parsed[0][1] == pages.page


@pytest.mark.parametrize(
    "body",
    [
        {"locale": "en"},
        {"locale": "en", "text": "Soup", "url": "https://example.com"},
        {"locale": "en", "url": "ftp://example.com/recipe"},
        {"locale": "en", "text": ""},
        {"locale": "en", "text": "x" * 20001},
        {"locale": "de", "text": "Soup"},
    ],
    ids=["neither", "both", "ftp", "blank", "long", "locale"],
)
def test_import_rejects_invalid_input(
    client: TestClient, recipes: FakeRecipes, pages: FakePages, body: dict[str, Any]
) -> None:
    assert client.post("/assistant/import", json=body).status_code == 422
    assert recipes.parsed == []
    assert pages.urls == []


def test_import_reports_a_blocked_url(
    client: TestClient, recipes: FakeRecipes, pages: FakePages
) -> None:
    pages.error = PageFetchError("url not allowed")

    response = client.post("/assistant/import", json={"locale": "en", "url": "http://evil.test"})

    assert response.status_code == 422
    assert response.json() == {"detail": "url not allowed"}
    assert recipes.parsed == []


def test_import_reports_an_empty_page(
    client: TestClient, recipes: FakeRecipes, pages: FakePages
) -> None:
    pages.error = PageFetchError("page empty")
    response = client.post("/assistant/import", json={"locale": "en", "url": "https://example.com"})
    assert response.status_code == 422
    assert response.json() == {"detail": "page empty"}


def test_invent_returns_a_draft(client: TestClient, recipes: FakeRecipes) -> None:
    response = client.post(
        "/assistant/recipes", json={"locale": "ru", "request": "борщ на четверых"}
    )

    assert response.status_code == 200
    assert response.json()["title"] == "Pancakes"
    assert recipes.invented[0][1] == "борщ на четверых"
    assert client.get("/recipes").json() == []


def test_invent_rejects_a_blank_request(client: TestClient, recipes: FakeRecipes) -> None:
    response = client.post("/assistant/recipes", json={"locale": "en", "request": "  "})
    assert response.status_code == 422
    assert recipes.invented == []


def test_import_and_invent_require_sign_in(
    anon: TestClient, recipes: FakeRecipes, pages: FakePages
) -> None:
    imported = anon.post("/assistant/import", json={"locale": "en", "text": "Soup"})
    assert imported.status_code == 401
    invented = anon.post("/assistant/recipes", json={"locale": "en", "request": "soup"})
    assert invented.status_code == 401
    assert recipes.parsed == []
    assert recipes.invented == []


def test_import_is_503_when_not_configured(client: TestClient, pages: FakePages) -> None:
    app.dependency_overrides[get_recipe_assistant] = lambda: None

    response = client.post("/assistant/import", json={"locale": "en", "text": "Soup"})

    assert response.status_code == 503
    assert pages.urls == []


def test_invent_is_502_when_the_title_is_empty(client: TestClient, recipes: FakeRecipes) -> None:
    recipes.proposal = RecipeProposal(title="  ")

    response = client.post("/assistant/recipes", json={"locale": "en", "request": "soup"})

    assert response.status_code == 502
    assert response.json() == {"detail": "assistant unavailable"}


def test_import_is_rate_limited(client: TestClient, recipes: FakeRecipes) -> None:
    app.dependency_overrides[get_rate_limits]().assistant = RateLimiter(1, 60)
    body = {"locale": "en", "text": "Soup"}

    assert client.post("/assistant/import", json=body).status_code == 200
    assert client.post("/assistant/import", json=body).status_code == 429


def test_openapi_describes_recipe_assistant(client: TestClient) -> None:
    paths = client.get("/openapi.json").json()["paths"]
    assert paths["/assistant/import"]["post"]["security"]
    assert paths["/assistant/recipes"]["post"]["security"]
    assert paths["/assistant/import"]["post"]["responses"]["200"]["content"]["application/json"][
        "schema"
    ]["$ref"].endswith("/RecipeDraft")


def test_to_draft_drops_blank_lines_and_requires_a_title() -> None:
    draft = to_draft(
        RecipeProposal(title="Soup", ingredients=[" water ", ""], steps=["Boil"], servings=0)
    )
    assert draft.ingredients == ["water"]
    assert draft.steps == ["Boil"]
    assert draft.servings is None

    with pytest.raises(AssistantUnavailable):
        to_draft(RecipeProposal(title=""))
