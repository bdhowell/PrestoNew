"""Active poster plans and transactional placeholder checkout."""

import os
from decimal import Decimal, ROUND_HALF_UP

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb


class InvalidCheckout(ValueError):
    pass


async def connect() -> psycopg.AsyncConnection:
    return await psycopg.AsyncConnection.connect(os.environ["DATABASE_URL"], row_factory=dict_row)


async def plans(uid: int | None = None, pid: int | None = None) -> list[dict]:
    async with await connect() as conn:
        cursor = await conn.execute(
            "SELECT prid, name, description, eligibility, price, posters FROM pricing "
            "WHERE (scope = 'global' OR (scope = 'conference' AND cid = "
            "(SELECT cid FROM poster WHERE pid = %s AND uid = %s))) AND begins <= now() "
            "AND (coalesce(extended, ends) IS NULL OR coalesce(extended, ends) > now()) "
            "ORDER BY price, prid", (pid, uid),
        )
        return await cursor.fetchall()


async def quote(conn, prid: int, code: str, pid: int | None, *, uid: int | None = None, lock: bool = False):
    cursor = await conn.execute(
        "SELECT prid, price, posters, eligibility FROM pricing WHERE prid = %s "
        "AND (scope = 'global' OR (scope = 'conference' AND cid = "
        "(SELECT cid FROM poster WHERE pid = %s AND uid = %s))) AND begins <= now() "
        "AND (coalesce(extended, ends) IS NULL OR coalesce(extended, ends) > now()) "
        + ("FOR SHARE" if lock else ""), (prid, pid, uid),
    )
    plan = await cursor.fetchone()
    if plan is None:
        raise InvalidCheckout("That plan is no longer available.")
    amount = plan["price"]
    coupon = None
    if code:
        cursor = await conn.execute(
            "SELECT c.cpid, c.pid, a.camid, a.discount, a.pricepctg "
            "FROM coupon c JOIN campaign a ON a.camid = c.camid "
            "WHERE c.code = %s AND c.issued <= now() AND c.redeemed IS NULL "
            "AND a.begins <= now() AND (a.ends IS NULL OR a.ends > now()) "
            "AND (a.usage_limit IS NULL OR coalesce(a.used, 0) < a.usage_limit) "
            + ("FOR UPDATE OF c, a" if lock else ""), (code,),
        )
        coupon = await cursor.fetchone()
        if coupon is None or (coupon["pid"] is not None and coupon["pid"] != pid):
            raise InvalidCheckout("That coupon is invalid or unavailable.")
        discount = coupon["discount"]
        if discount < 0 or (coupon["pricepctg"] and discount > 100):
            raise InvalidCheckout("That coupon has an invalid discount.")
        reduction = amount * discount / 100 if coupon["pricepctg"] else discount
        amount = max(Decimal("0"), amount - reduction).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP,
        )
    return plan, coupon, amount


async def checkout(
    uid: int, prid: int, code: str, pid: int | None, token: str,
    eligible: bool, expected_amount: str,
):
    payload = {
        "plan": prid, "coupon": code, "poster": pid,
        "eligible": eligible, "amount": expected_amount,
    }
    async with await connect() as conn:
        cursor = await conn.execute('SELECT uid FROM "user" WHERE uid = %s FOR UPDATE', (uid,))
        if await cursor.fetchone() is None:
            raise InvalidCheckout("Your account is unavailable.")
        cursor = await conn.execute(
            "SELECT uid, checkout_payload FROM plan_purchase WHERE transid = %s", (token,),
        )
        purchase = await cursor.fetchone()
        if purchase is not None:
            if purchase["uid"] != uid or purchase["checkout_payload"] != payload:
                raise InvalidCheckout("This checkout token has already been used for a different purchase.")
            return
        if pid is not None:
            cursor = await conn.execute("SELECT pid FROM poster WHERE pid = %s AND uid = %s", (pid, uid))
            if await cursor.fetchone() is None:
                pid = None
        plan, coupon, amount = await quote(conn, prid, code, pid, uid=uid, lock=True)
        if f"{amount:.2f}" != expected_amount:
            raise InvalidCheckout("The price has changed. Please review it and try again.")
        if plan["eligibility"] != "general" and not eligible:
            raise InvalidCheckout("Confirm that you meet this plan's eligibility requirements.")
        if coupon:
            await conn.execute("UPDATE coupon SET redeemed = now() WHERE cpid = %s", (coupon["cpid"],))
            await conn.execute(
                "UPDATE campaign SET used = coalesce(used, 0) + 1, updated = now() WHERE camid = %s",
                (coupon["camid"],),
            )
        await conn.execute(
            'UPDATE "user" SET printable = printable + %s WHERE uid = %s', (plan["posters"], uid),
        )
        await conn.execute(
            "INSERT INTO plan_purchase (uid, prid, cpid, amount, credits, transid, checkout_payload) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s)",
            (uid, prid, coupon["cpid"] if coupon else None, amount, plan["posters"], token, Jsonb(payload)),
        )
