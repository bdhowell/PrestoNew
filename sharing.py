"""Email-bound encrypted invitations and owner-managed poster permissions."""

import json
import os
from dataclasses import dataclass
from datetime import datetime

from cryptography.fernet import Fernet, InvalidToken

from posters import PosterStore


@dataclass(frozen=True)
class Invitation:
    pid: int
    email: str
    created: datetime
    expires: datetime


def cipher() -> Fernet:
    key = os.environ.get("SHARING_ENCRYPTION_KEY", "")
    if not key:
        raise RuntimeError("SHARING_ENCRYPTION_KEY is required for sharing invitations")
    try:
        return Fernet(key.encode("ascii"))
    except (ValueError, UnicodeEncodeError):
        raise RuntimeError("SHARING_ENCRYPTION_KEY must be a Fernet key") from None


def token(invitation: Invitation) -> str:
    return cipher().encrypt(json.dumps({
        "pid": invitation.pid, "email": invitation.email,
        "created": invitation.created.isoformat(), "expires": invitation.expires.isoformat(),
    }).encode()).decode("ascii")


def decode(value: str) -> Invitation:
    try:
        data = json.loads(cipher().decrypt(value.encode("ascii")))
        if not isinstance(data, dict) or type(data.get("pid")) is not int or data["pid"] <= 0:
            raise ValueError("Invalid invitation")
        if not isinstance(data.get("email"), str):
            raise ValueError("Invalid invitation")
        created = datetime.fromisoformat(data["created"])
        expires = datetime.fromisoformat(data["expires"])
        if created.utcoffset() is None or expires.utcoffset() is None:
            raise ValueError("Invalid invitation")
        return Invitation(data["pid"], data["email"], created, expires)
    except (InvalidToken, ValueError, UnicodeError, KeyError, TypeError):
        raise ValueError("This sharing link is invalid or expired.") from None


class SharingStore(PosterStore):
    async def invite(
        self, owner: int, pid: int, email: str, message: str, expires: datetime, editor: bool,
    ) -> Invitation | None:
        connection = await self._connect()
        async with connection:
            cursor = await connection.execute(
                "SELECT pid FROM poster WHERE uid = %s AND pid = %s FOR UPDATE", (owner, pid),
            )
            if await cursor.fetchone() is None:
                return None
            cursor = await connection.execute(
                "INSERT INTO sharing (pid, name, email, message, editor, created, expires) "
                "VALUES (%s, %s, %s, %s, %s, clock_timestamp(), %s) "
                "ON CONFLICT (pid, email) DO UPDATE SET message = excluded.message, "
                "editor = excluded.editor, created = excluded.created, expires = excluded.expires, "
                "updated = NULL RETURNING pid, email, created, expires",
                (pid, email, email, message, int(editor), expires),
            )
            row = await cursor.fetchone()
        return Invitation(*row) if row else None

    async def valid(self, invitation: Invitation) -> bool:
        connection = await self._connect()
        async with connection:
            cursor = await connection.execute(
                "SELECT 1 FROM sharing WHERE pid = %s AND email = %s "
                "AND created = %s AND expires = %s AND expires > clock_timestamp()",
                (invitation.pid, invitation.email, invitation.created, invitation.expires),
            )
            return await cursor.fetchone() is not None

    async def accept(self, invitation: Invitation, uid: int) -> bool:
        connection = await self._connect()
        async with connection:
            cursor = await connection.execute(
                'SELECT uid FROM "user" WHERE uid = %s AND verified IS NOT NULL FOR UPDATE', (uid,),
            )
            if await cursor.fetchone() is None:
                return False
            cursor = await connection.execute(
                "SELECT pid FROM poster WHERE pid = %s FOR KEY SHARE", (invitation.pid,),
            )
            if await cursor.fetchone() is None:
                return False
            cursor = await connection.execute(
                "SELECT s.editor FROM sharing s JOIN \"user\" u ON lower(u.email) = lower(s.email) "
                "WHERE s.pid = %s AND s.email = %s AND s.created = %s AND s.expires = %s "
                "AND s.expires > clock_timestamp() AND u.uid = %s AND u.verified IS NOT NULL "
                "FOR UPDATE OF s",
                (invitation.pid, invitation.email, invitation.created, invitation.expires, uid),
            )
            row = await cursor.fetchone()
            if row is None:
                return False
            await connection.execute(
                "INSERT INTO userposter (uid, pid, editor) VALUES (%s, %s, %s) "
                "ON CONFLICT (uid, pid) DO NOTHING", (uid, invitation.pid, row[0]),
            )
            await connection.execute(
                "UPDATE sharing SET updated = clock_timestamp() WHERE pid = %s AND email = %s",
                (invitation.pid, invitation.email),
            )
        return True

    async def people(self, owner: int, pid: int) -> list[dict[str, object]]:
        connection = await self._connect()
        async with connection:
            cursor = await connection.execute(
                """
                SELECT u.name, u.email, up.editor, FALSE
                FROM userposter up JOIN "user" u USING (uid) JOIN poster p USING (pid)
                WHERE p.uid = %s AND p.pid = %s AND up.uid <> p.uid
                UNION ALL
                SELECT coalesce(u.name, s.name), s.email, s.editor, TRUE
                FROM sharing s JOIN poster p USING (pid)
                LEFT JOIN "user" u ON lower(u.email) = lower(s.email)
                WHERE p.uid = %s AND p.pid = %s AND (u.uid IS NULL OR u.uid <> p.uid)
                AND NOT EXISTS (SELECT 1 FROM userposter up
                                WHERE up.pid = p.pid AND up.uid = u.uid)
                """, (owner, pid, owner, pid),
            )
            people: list[dict[str, object]] = [
                {"name": name, "email": email, "editor": bool(editor), "pending": pending}
                for name, email, editor, pending in await cursor.fetchall()
            ]
        return sorted(people, key=lambda person: (str(person["name"]).casefold(), str(person["email"]).casefold()))

    async def permission(self, owner: int, pid: int, email: str, editor: bool) -> bool:
        connection = await self._connect()
        async with connection:
            cursor = await connection.execute(
                "SELECT pid FROM poster WHERE uid = %s AND pid = %s FOR UPDATE", (owner, pid),
            )
            if await cursor.fetchone() is None:
                return False
            cursor = await connection.execute(
                "UPDATE userposter up SET editor = %s FROM \"user\" u "
                "WHERE up.uid = u.uid AND up.pid = %s AND lower(u.email) = lower(%s) "
                "AND up.uid <> %s RETURNING up.uid", (int(editor), pid, email, owner),
            )
            changed = await cursor.fetchone() is not None
            cursor = await connection.execute(
                "UPDATE sharing s SET editor = %s WHERE s.pid = %s AND lower(s.email) = lower(%s) "
                "AND NOT EXISTS (SELECT 1 FROM \"user\" u WHERE u.uid = %s "
                "AND lower(u.email) = lower(s.email)) RETURNING s.pid",
                (int(editor), pid, email, owner),
            )
            changed = await cursor.fetchone() is not None or changed
        return changed

    async def revoke(self, owner: int, pid: int, email: str) -> bool:
        connection = await self._connect()
        async with connection:
            cursor = await connection.execute(
                "SELECT pid FROM poster WHERE uid = %s AND pid = %s FOR UPDATE", (owner, pid),
            )
            if await cursor.fetchone() is None:
                return False
            cursor = await connection.execute(
                "DELETE FROM sharing s WHERE s.pid = %s AND lower(s.email) = lower(%s) "
                "RETURNING s.pid", (pid, email),
            )
            changed = await cursor.fetchone() is not None
            cursor = await connection.execute(
                "DELETE FROM userposter up USING \"user\" u "
                "WHERE up.uid = u.uid AND up.pid = %s AND lower(u.email) = lower(%s) "
                "AND up.uid <> %s RETURNING up.uid", (pid, email, owner),
            )
            changed = await cursor.fetchone() is not None or changed
        return changed


_store = SharingStore()


def store() -> SharingStore:
    return _store
