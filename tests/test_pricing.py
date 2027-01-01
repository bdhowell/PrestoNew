import asyncio
import os
import re
import unittest
import uuid
from decimal import Decimal
from pathlib import Path
from unittest.mock import AsyncMock, patch

import psycopg
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from psycopg import sql
from psycopg.conninfo import make_conninfo
from playwright.sync_api import sync_playwright
from starlette.requests import HTTPConnection

import posters
import pricing
from routers import wikkit


class PricingPageTests(unittest.TestCase):
    def test_each_pricing_page_submits_its_own_token(self):
        session = {"poster_id": 1}

        async def identity(connection: HTTPConnection):
            connection.scope["session"] = session
            connection.state.user_id = 1
            connection.state.user = {"user-name": "Test"}

        app = FastAPI(dependencies=[Depends(identity)])
        app.include_router(wikkit.router)
        plans = [{
            "prid": 1, "name": "Standard", "price": Decimal("29.95"),
            "posters": 1, "eligibility": "general", "description": "One poster",
        }]
        with patch.object(wikkit.pricing_store, "plans", new_callable=AsyncMock, return_value=plans), \
                patch.object(wikkit.pricing_store, "checkout", new_callable=AsyncMock) as checkout:
            with TestClient(app) as client:
                pages = [client.get("/wikkit/pricing") for _ in range(2)]
                self.assertTrue(all(page.headers["cache-control"] == "no-store" for page in pages))
                tokens = [re.search(r'name="token" value="([^"]+)"', page.text).group(1) for page in pages]
                self.assertNotEqual(*tokens)
                for plan, token in enumerate(tokens, 1):
                    response = client.post("/wikkit/pricing/checkout", json={
                        "plan": plan, "coupon": "", "amount": "29.95",
                        "eligible": False, "token": token,
                    })
                    self.assertEqual(response.status_code, 200)
                self.assertEqual([call.args[4] for call in checkout.await_args_list], tokens)
                self.assertEqual(client.post("/wikkit/pricing/checkout", json={
                    "plan": 1, "coupon": "", "amount": "29.95", "token": "invalid",
                }).status_code, 422)

    def test_coupon_layout_and_apply(self):
        app = FastAPI()
        app.include_router(wikkit.router)
        plans = [{
            "prid": 1, "name": "Standard", "price": Decimal("29.95"),
            "posters": 1, "eligibility": "general", "description": "One poster",
        }]
        with patch.object(wikkit.pricing_store, "plans", new_callable=AsyncMock, return_value=plans):
            with TestClient(app) as client:
                response = client.get("/wikkit/pricing")
        self.assertEqual(response.status_code, 200)
        self.assertIn('href="/static/css/pages/wikkit-pricing.css"', response.text)

        root = Path(__file__).resolve().parents[1]
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            try:
                page = browser.new_page()
                page.route("http://testserver/wikkit/pricing/quote", lambda route: route.fulfill(
                    json={"amount": "23.96"}
                ))
                page.set_content('<base href="http://testserver/">' + response.text)
                page.add_style_tag(path=str(root / "static/css/main.css"))
                page.add_style_tag(path=str(root / "static/css/pages/wikkit-pricing.css"))
                page.add_script_tag(path=str(root / "static/javascript/pages/wikkit-pricing.js"))
                for width in (320, 900):
                    page.set_viewport_size({"width": width, "height": 800})
                    geometry = page.locator(".coupon-row").evaluate("""row => {
                        const label = row.querySelector('label');
                        const shiftedTop = label.getBoundingClientRect().top;
                        label.style.top = '0px';
                        const originalTop = label.getBoundingClientRect().top;
                        label.style.top = '';
                        const input = row.querySelector('input').getBoundingClientRect();
                        const button = row.querySelector('button').getBoundingClientRect();
                        const panel = row.closest('.panel').getBoundingClientRect();
                        const gap = row.getBoundingClientRect().top - row.previousElementSibling.getBoundingClientRect().bottom;
                        const lineHeight = parseFloat(getComputedStyle(row).lineHeight);
                        return {shift: shiftedTop - originalTop, input, button, panel, gap, lineHeight};
                    }""")
                    self.assertAlmostEqual(geometry["shift"], 6, delta=0.1)
                    self.assertAlmostEqual(geometry["gap"], geometry["lineHeight"], delta=0.1)
                    self.assertGreaterEqual(geometry["input"]["width"], 100)
                    self.assertGreaterEqual(geometry["button"]["left"], geometry["input"]["right"])
                    self.assertLessEqual(geometry["button"]["right"], geometry["panel"]["right"])
                    self.assertAlmostEqual(geometry["input"]["top"], geometry["button"]["top"], delta=1)
                page.locator("#coupon").fill("SAVE")
                page.get_by_role("button", name="Apply", exact=True).click()
                page.get_by_text("Plan total: $23.96").wait_for()
            finally:
                browser.close()


class CheckoutRetryTests(unittest.IsolatedAsyncioTestCase):
    async def test_purchase_records_checkout_payload(self):
        conn = AsyncMock()
        conn.__aenter__.return_value = conn
        account = AsyncMock()
        account.fetchone.return_value = {"uid": 1}
        missing = AsyncMock()
        missing.fetchone.return_value = None
        conn.execute.side_effect = [account, missing, None, None]
        plan = {"posters": 3, "eligibility": "general"}
        with patch.object(pricing, "connect", new_callable=AsyncMock, return_value=conn), \
                patch.object(pricing, "quote", new_callable=AsyncMock,
                             return_value=(plan, None, Decimal("59.95"))):
            await pricing.checkout(1, 3, "", None, "token", False, "59.95")
        query, values = conn.execute.await_args_list[-1].args
        self.assertIn("checkout_payload", query)
        self.assertEqual(values[-1].obj, {
            "plan": 3, "coupon": "", "poster": None, "eligible": False, "amount": "59.95",
        })

    async def test_retry_requires_original_payload_and_user(self):
        payload = {"plan": 1, "coupon": "SAVE", "poster": 1, "eligible": True, "amount": "23.96"}
        conn = AsyncMock()
        conn.__aenter__.return_value = conn
        account = AsyncMock()
        account.fetchone.return_value = {"uid": 1}
        purchase = AsyncMock()
        purchase.fetchone.return_value = {"uid": 1, "checkout_payload": payload}
        conn.execute.side_effect = [account, purchase] * 8
        cases = [
            (1, 1, "SAVE", 1, True, "23.96", True),
            (1, 2, "SAVE", 1, True, "23.96", False),
            (1, 1, "", 1, True, "23.96", False),
            (1, 1, "SAVE", None, True, "23.96", False),
            (1, 1, "SAVE", 1, False, "23.96", False),
            (1, 1, "SAVE", 1, True, "29.95", False),
            (2, 1, "SAVE", 1, True, "23.96", False),
            (1, 1, "SAVE", 1, True, "23.96", False),
        ]
        with patch.object(pricing, "connect", new_callable=AsyncMock, return_value=conn), \
                patch.object(pricing, "quote", new_callable=AsyncMock) as quote:
            for index, (uid, plan, code, pid, eligible, amount, matches) in enumerate(cases):
                if index == len(cases) - 1:
                    purchase.fetchone.return_value = {"uid": 1, "checkout_payload": None}
                if matches:
                    await pricing.checkout(uid, plan, code, pid, "token", eligible, amount)
                else:
                    with self.assertRaises(pricing.InvalidCheckout):
                        await pricing.checkout(uid, plan, code, pid, "token", eligible, amount)
            quote.assert_not_awaited()


@unittest.skipUnless(os.environ.get("PRICING_TEST_DATABASE_URL"), "requires a disposable PostgreSQL database")
class PricingDatabaseTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.dsn = os.environ["PRICING_TEST_DATABASE_URL"]
        self.schema = "pricing_test_" + uuid.uuid4().hex
        async with await psycopg.AsyncConnection.connect(self.dsn, autocommit=True) as conn:
            await conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(self.schema)))
        self.test_dsn = make_conninfo(self.dsn, options=f"-c search_path={self.schema},public")
        self.env = patch.dict(os.environ, {"DATABASE_URL": self.test_dsn})
        self.env.start()
        async with await psycopg.AsyncConnection.connect(self.test_dsn) as conn:
            await conn.execute((Path(__file__).resolve().parents[1] / "schema/schema.sql").read_text())
            await conn.execute(
                """INSERT INTO "user" (name, username, email, password, pwd_updated, created, updated)
                   VALUES ('Test', 'test', 'test@example.test', 'x', now(), now(), now())"""
            )
            await conn.execute(
                "INSERT INTO poster (uid, created) VALUES (1, now()), (1, now())"
            )

    async def asyncTearDown(self):
        self.env.stop()
        async with await psycopg.AsyncConnection.connect(self.dsn, autocommit=True) as conn:
            await conn.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(self.schema)))

    async def test_coupon_checkout_and_credit_consumption(self):
        async with await psycopg.AsyncConnection.connect(self.test_dsn) as conn:
            await conn.execute(
                "INSERT INTO campaign (name, discount, pricepctg, usage_limit, begins, created) "
                "VALUES ('Sale', 20, true, 1, now(), now())"
            )
            await conn.execute(
                "INSERT INTO coupon (camid, code, issued, created) VALUES (1, 'SAVE', now(), now())"
            )
        async with await pricing.connect() as conn:
            _, _, amount = await pricing.quote(conn, 1, "SAVE", None)
            self.assertEqual(amount, Decimal("23.96"))
        with self.assertRaises(pricing.InvalidCheckout):
            await pricing.checkout(1, 1, "SAVE", None, "wrong", True, "29.95")
        await pricing.checkout(1, 1, "SAVE", None, "same", True, "23.96")
        await pricing.checkout(1, 1, "SAVE", None, "same", True, "23.96")
        for plan, code, pid, eligible, amount in (
            (2, "SAVE", None, True, "23.96"),
            (1, "", None, True, "23.96"),
            (1, "SAVE", 1, True, "23.96"),
            (1, "SAVE", None, False, "23.96"),
            (1, "SAVE", None, True, "29.95"),
        ):
            with self.assertRaises(pricing.InvalidCheckout):
                await pricing.checkout(1, plan, code, pid, "same", eligible, amount)
        with self.assertRaises(pricing.InvalidCheckout):
            await pricing.checkout(1, 1, "SAVE", None, "other", True, "23.96")
        store = posters.PosterStore(schema=self.schema)
        results = await asyncio.gather(
            store.purchase(1, 1, Decimal("0"), "first"),
            store.purchase(1, 2, Decimal("0"), "second"),
        )
        self.assertEqual(sorted(results), [False, True])
        purchased = 1 if results[0] else 2
        self.assertTrue(await store.unprint(1, purchased))
        self.assertFalse(await store.unprint(1, purchased))
        async with await psycopg.AsyncConnection.connect(self.test_dsn) as conn:
            self.assertEqual((await (await conn.execute('SELECT printable FROM "user"')).fetchone())[0], 1)
            self.assertEqual((await (await conn.execute("SELECT used FROM campaign")).fetchone())[0], 1)
            self.assertEqual((await (await conn.execute("SELECT count(*) FROM plan_purchase")).fetchone())[0], 1)

    async def test_active_plans_and_student_confirmation(self):
        async with await psycopg.AsyncConnection.connect(self.test_dsn) as conn:
            await conn.execute("UPDATE pricing SET ends = now() - interval '1 second' WHERE prid = 1")
        self.assertNotIn(1, [plan["prid"] for plan in await pricing.plans()])
        with self.assertRaises(pricing.InvalidCheckout):
            await pricing.checkout(1, 2, "", None, "student", False, "14.95")
        await pricing.checkout(1, 2, "", None, "student", True, "14.95")

    async def test_pricing_page_quote_and_checkout(self):
        session = {"poster_id": 1}

        async def identity(connection: HTTPConnection):
            connection.scope["session"] = session
            connection.state.user_id = 1
            connection.state.user = {"user-name": "Test"}

        app = FastAPI(dependencies=[Depends(identity)])
        app.include_router(wikkit.router)
        with TestClient(app) as client:
            page = client.get("/wikkit/pricing")
            self.assertEqual(page.status_code, 200)
            self.assertIn("3-4-2 Plan", page.text)
            self.assertIn("no payment is collected", page.text)
            token = re.search(r'name="token" value="([^"]+)"', page.text).group(1)
            quote = client.post("/wikkit/pricing/quote", json={"plan": 3, "coupon": ""})
            self.assertEqual(quote.json(), {"amount": "59.95"})
            checkout = client.post(
                "/wikkit/pricing/checkout",
                json={"plan": 3, "coupon": "", "amount": "59.95", "eligible": False, "token": token},
            )
            self.assertEqual(checkout.json(), {"ok": True, "redirect": "/account/download"})
            second = client.get("/wikkit/pricing")
            second_token = re.search(r'name="token" value="([^"]+)"', second.text).group(1)
            self.assertNotEqual(token, second_token)
            self.assertEqual(client.post("/wikkit/pricing/checkout", json={
                "plan": 1, "coupon": "", "amount": "29.95", "eligible": False, "token": second_token,
            }).status_code, 200)
            self.assertEqual(client.post("/wikkit/pricing/checkout", json={
                "plan": 1, "coupon": "", "amount": "29.95", "eligible": False, "token": token,
            }).status_code, 400)
            self.assertEqual(client.post(
                "/wikkit/pricing/quote", json={"plan": 3, "coupon": "invalid"},
            ).status_code, 400)
        async with await psycopg.AsyncConnection.connect(self.test_dsn) as conn:
            self.assertEqual((await (await conn.execute('SELECT printable FROM "user"')).fetchone())[0], 4)

    async def test_conference_plans_require_an_owned_selected_poster(self):
        async with await psycopg.AsyncConnection.connect(self.test_dsn) as conn:
            await conn.execute(
                "INSERT INTO conference (name, description, starts, ends, location, administrator, "
                "password, notify, created, updated, hideafter) VALUES "
                "('Fair', 'Fair', now(), now(), 'Here', 'Admin', 'x', 'never', now(), now(), 0)"
            )
            await conn.execute("UPDATE poster SET cid = 1 WHERE pid = 1")
            await conn.execute(
                "INSERT INTO pricing (name, description, eligibility, downloads, posters, extent, "
                "price, referred, referrals, scope, cid, begins) VALUES "
                "('Fair plan', 'For the fair', 'general', 0, 1, 'exactly', 5, 0, 0, 'conference', 1, now())"
            )
        self.assertNotIn("Fair plan", [p["name"] for p in await pricing.plans()])
        self.assertNotIn("Fair plan", [p["name"] for p in await pricing.plans(2, 1)])
        self.assertIn("Fair plan", [p["name"] for p in await pricing.plans(1, 1)])
        with self.assertRaises(pricing.InvalidCheckout):
            await pricing.checkout(1, 5, "", 2, "wrong-fair", True, "5.00")
        await pricing.checkout(1, 5, "", 1, "fair", True, "5.00")
