import unittest
import asyncio
from unittest.mock import patch

from starlette.requests import Request

import identity


def request(cookies: str = "", session: dict | None = None) -> Request:
    scope = {
        "type": "http",
        "headers": [(b"cookie", cookies.encode())],
    }
    if session is not None:
        scope["session"] = session
    return Request(scope)


class IdentityTests(unittest.TestCase):
    def test_application_name_defaults_and_can_be_configured(self) -> None:
        with patch.dict("os.environ", {}, clear=True):
            self.assertEqual(identity.application_name(), "Poster Alchemy")
        with patch.dict("os.environ", {"APPLICATION_NAME": "Custom name"}):
            self.assertEqual(identity.application_name(), "Custom name")

    def test_cookie_name_decodes_valid_name_and_rejects_malformed_utf8(self) -> None:
        connection = request(f"{identity.NAME_COOKIE}=Ada%20Lovelace")
        self.assertEqual(identity.cookie_name(connection), "Ada Lovelace")

        connection = request(f"{identity.NAME_COOKIE}=%FF")
        self.assertIsNone(identity.cookie_name(connection))

    def test_display_name_is_html_escaped(self) -> None:
        connection = request()
        connection.state.user = {"user-name": "<Ada & Friends>"}
        self.assertEqual(identity.display_name(connection), "&lt;Ada &amp; Friends&gt;")

    def test_identity_context_removes_invalid_session_user_id(self) -> None:
        session = {identity.SESSION_USER_ID: "7"}
        connection = request(session=session)

        with patch("identity.users.store") as store:
            asyncio.run(identity.identity_context(connection))

        store.assert_not_called()
        self.assertNotIn(identity.SESSION_USER_ID, session)
        self.assertIsNone(connection.state.user_id)

