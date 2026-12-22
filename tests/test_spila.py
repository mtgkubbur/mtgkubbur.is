from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def test_the_page_is_unlisted_and_links_to_the_table():
    r = client.get("/spila")
    assert r.status_code == 200
    assert 'content="noindex, nofollow"' in r.text
    assert 'href="https://mtgkubbur-table.fly.dev/"' in r.text
    assert "Pro Tour" in r.text


def test_no_other_page_links_to_it():
    for path in ("/", "/kubbar", "/dagatal", "/einvigi"):
        assert "/spila" not in client.get(path).text
