import pytest

from app.fetch_page import Fetched, PageFetchError, load_text, visible_text

PUBLIC = "93.184.216.34"


def _ok(body: bytes = b"<p>Pancakes</p>") -> Fetched:
    return Fetched(200, {}, body)


@pytest.mark.parametrize(
    "ip",
    [
        "127.0.0.1",
        "10.1.1.1",
        "192.168.0.5",
        "172.16.0.1",
        "169.254.169.254",
        "0.0.0.0",
        "224.0.0.1",
        "::1",
        "fe80::1",
        "fc00::1",
        "ff02::1",
        "::",
        "::ffff:127.0.0.1",
        "::ffff:169.254.169.254",
    ],
)
def test_blocked_address_is_rejected_before_fetch(ip: str) -> None:
    fetched: list[str] = []

    def fetch(url: str) -> Fetched:
        fetched.append(url)
        return _ok()

    with pytest.raises(PageFetchError) as error:
        load_text("http://evil.test/recipe", resolve=lambda _host: [ip], fetch=fetch)

    assert error.value.detail == "url not allowed"
    assert fetched == []


def test_public_address_is_fetched() -> None:
    fetched: list[str] = []

    def fetch(url: str) -> Fetched:
        fetched.append(url)
        return _ok(b"<p>Soup</p><script>alert(1)</script><style>.x{}</style>")

    text = load_text("https://example.com/soup", resolve=lambda _host: [PUBLIC], fetch=fetch)

    assert text == "Soup"
    assert fetched == ["https://example.com/soup"]


def test_redirect_to_link_local_is_not_fetched() -> None:
    fetched: list[str] = []

    def fetch(url: str) -> Fetched:
        fetched.append(url)
        return Fetched(302, {"Location": "http://169.254.169.254/latest"}, b"secret")

    def resolve(host: str) -> list[str]:
        if host == "169.254.169.254":
            return ["169.254.169.254"]
        return [PUBLIC]

    with pytest.raises(PageFetchError) as error:
        load_text("http://example.com/recipe", resolve=resolve, fetch=fetch)

    assert error.value.detail == "url not allowed"
    assert fetched == ["http://example.com/recipe"]


def test_non_http_redirect_is_rejected() -> None:
    fetched: list[str] = []

    def fetch(url: str) -> Fetched:
        fetched.append(url)
        return Fetched(302, {"location": "file:///etc/passwd"}, b"")

    with pytest.raises(PageFetchError) as error:
        load_text("http://example.com/a", resolve=lambda _host: [PUBLIC], fetch=fetch)

    assert error.value.detail == "url not allowed"
    assert fetched == ["http://example.com/a"]


def test_three_redirects_then_a_page() -> None:
    fetched: list[str] = []

    def fetch(url: str) -> Fetched:
        fetched.append(url)
        if len(fetched) < 4:
            return Fetched(302, {"location": f"https://example.com/{len(fetched)}"}, b"")
        return _ok(b"<div>Stew</div>")

    text = load_text("https://example.com/0", resolve=lambda _host: [PUBLIC], fetch=fetch)

    assert text == "Stew"
    assert len(fetched) == 4


def test_a_fourth_redirect_is_unavailable() -> None:
    fetched: list[str] = []

    def fetch(url: str) -> Fetched:
        fetched.append(url)
        return Fetched(302, {"location": f"https://example.com/{len(fetched)}"}, b"")

    with pytest.raises(PageFetchError) as error:
        load_text("https://example.com/start", resolve=lambda _host: [PUBLIC], fetch=fetch)

    assert error.value.detail == "page unavailable"
    assert len(fetched) == 4


def test_non_200_is_unavailable_and_hides_the_body() -> None:
    def fetch(url: str) -> Fetched:
        return Fetched(500, {}, b"internal details")

    with pytest.raises(PageFetchError) as error:
        load_text("https://example.com", resolve=lambda _host: [PUBLIC], fetch=fetch)

    assert error.value.detail == "page unavailable"
    assert "internal" not in str(error.value)


def test_timeout_is_unavailable_and_hides_the_message() -> None:
    def fetch(url: str) -> Fetched:
        raise TimeoutError("secret body")

    with pytest.raises(PageFetchError) as error:
        load_text("https://example.com", resolve=lambda _host: [PUBLIC], fetch=fetch)

    assert error.value.detail == "page unavailable"
    assert "secret" not in str(error.value)


def test_empty_page() -> None:
    def fetch(url: str) -> Fetched:
        return _ok(b"<html><script>nope</script><style>x</style></html>")

    with pytest.raises(PageFetchError) as error:
        load_text("https://example.com", resolve=lambda _host: [PUBLIC], fetch=fetch)

    assert error.value.detail == "page empty"


def test_unresolved_host_is_unavailable_before_fetch() -> None:
    fetched: list[str] = []

    def fetch(url: str) -> Fetched:
        fetched.append(url)
        return _ok()

    with pytest.raises(PageFetchError) as error:
        load_text("https://example.com", resolve=lambda _host: [], fetch=fetch)

    assert error.value.detail == "page unavailable"
    assert fetched == []


def test_visible_text_is_capped() -> None:
    assert len(visible_text(b"<p>" + b"a" * 30_000 + b"</p>")) == 20_000
