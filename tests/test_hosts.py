import unittest

from starlette.applications import Starlette
from starlette.responses import PlainTextResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from hosts import CanonicalHostMiddleware


def client(base_url: str) -> TestClient:
    app = Starlette(routes=[Route("/{path:path}", lambda request: PlainTextResponse("ok"),
                                  methods=["GET", "POST"])])
    app.add_middleware(CanonicalHostMiddleware, base_url=base_url)
    return TestClient(app, follow_redirects=False)


class CanonicalHostTests(unittest.TestCase):
    def test_www_alias_redirects_with_path_and_query(self):
        response = client("https://posteralchemy.ai").get(
            "/wikkit/home?a=1&b=two", headers={"host": "www.posteralchemy.ai"})
        self.assertEqual(response.status_code, 301)
        self.assertEqual(response.headers["location"], "https://posteralchemy.ai/wikkit/home?a=1&b=two")

    def test_posts_keep_their_method(self):
        response = client("https://posteralchemy.ai").post(
            "/account/signin", headers={"host": "WWW.PosterAlchemy.ai"})
        self.assertEqual(response.status_code, 308)
        self.assertEqual(response.headers["location"], "https://posteralchemy.ai/account/signin")

    def test_other_hosts_are_served(self):
        app = client("https://posteralchemy.ai")
        for host in ("posteralchemy.ai", "presto-186573027190.us-central1.run.app", "localhost:8000"):
            with self.subTest(host=host):
                self.assertEqual(app.get("/x", headers={"host": host}).text, "ok")

    def test_no_redirect_without_a_base_url_or_for_a_www_base(self):
        self.assertEqual(client("").get("/x", headers={"host": "www.example.com"}).text, "ok")
        self.assertEqual(client("https://www.example.com").get(
            "/x", headers={"host": "www.www.example.com"}).text, "ok")


if __name__ == "__main__":
    unittest.main()
