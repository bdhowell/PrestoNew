"""Permission-scoped poster storage and hybrid full-text/vector search."""

import logging
import math
import os
import random
import re
import time
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Literal

import openai
import psycopg
from psycopg import sql
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field, field_validator
from starlette.requests import HTTPConnection

import identity

logger = logging.getLogger(__name__)
Sort = Literal["name", "conference_date", "relevance"]
Direction = Literal["asc", "desc"]
TEMPLATES = {
    "arena" : ["landscape", "square"],
    "central" : ["landscape", "portrait", "square"],
    "vertical" : ["portrait", "square"],
    "alternate": ["landscape", "portrait", "square"]
}
TEMPLATES.update({f"{name}-abstract": orientations for name, orientations in TEMPLATES.items()})
THEME_COLORS = (
    "blue", "red", "yellow", "green", "brown", "orange", "purple",
    "dark-grey", "light-grey", "black-and-white",
)
THEME_PICKER_COLORS = THEME_COLORS
THEME_CORNERS = ("square", "slightly-rounded", "rounded", "very-rounded")
LEGACY_THEME_COLORS = {
    "basic": "blue", "dark": "dark-grey", "light": "light-grey",
    "blues": "blue", "reds": "red", "greens": "green", "ocean": "blue",
    "forest": "green", "plum": "purple", "terracotta": "brown",
    "slate": "dark-grey", "gold": "yellow",
}
LEGACY_ROUNDED_THEMES = frozenset({"blues", "greens", "forest", "gold"})


def installed_themes() -> list[str]:
    return list(THEME_COLORS)


def installed_fonts() -> list[str]:
    return stylesheet_classes("fonts")


def stylesheet_classes(stylesheet: Literal["themes", "fonts"]) -> list[str]:
    css = (Path(__file__).resolve().parent / "static" / "css" / f"{stylesheet}.css").read_text()
    classes = list(dict.fromkeys(re.findall(
        r"^\s*\.([a-zA-Z_][a-zA-Z0-9_-]*)\s*\{", css, re.MULTILINE,
    )))
    if not classes:
        raise RuntimeError(f"No poster {stylesheet} are installed")
    return classes

POSTER_UNITS = "cm"  # default units for poster dimensions
POSTER_MIN_WIDTH_CM = 36 * 2.54  # cm
POSTER_MIN_HEIGHT_CM = 36 * 2.54  # cm
POSTER_MAX_WIDTH_CM = 96 * 2.54  # cm
POSTER_MAX_HEIGHT_CM = 96 * 2.54  # cm
POSTER_UNIT_TO_CM = {"cm": 1, "mm": 0.1, "in": 2.54}
POSTER_PRESETS = {
    "in": [
        ("", 44, 44), ("", 48, 48), ("", 30, 40), ("", 36, 56),
        ("", 36, 72), ("", 36, 96), ("", 42, 60), ("", 42, 72),
        ("", 42, 90), ("", 48, 72), ("", 48, 96),
    ],
    "cm": [
        ("", 91, 122), ("", 70, 100), ("", 100, 140), ("", 100, 100),
        ("", 100, 200), ("ISO A0", 84.1, 118.9), ("ISO A1", 59.4, 84.1),
    ],
    "mm": [("ISO A0", 841, 1189), ("ISO A1", 594, 841)],
}


class FontSizing(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, strict=True)
    sections: float = Field(default=1, ge=0.5, le=1.5)
    title: float = Field(default=1, ge=0.5, le=1.5)
    authors: float = Field(default=1, ge=0.5, le=1.5)


class ThemeSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    corners: Literal["square", "slightly-rounded", "rounded", "very-rounded"] = "square"
    colored_poster_header: bool = False
    colored_section_headers: bool = False


def theme_classes(theme: str | None, settings: dict[str, object] | None = None) -> str:
    """Return safe CSS classes for both current and legacy saved theme values."""
    color = theme if theme in THEME_COLORS else LEGACY_THEME_COLORS.get(theme or "", "blue")
    if settings is None:
        settings = {}
        if theme in LEGACY_THEME_COLORS:
            settings = {
                "corners": "very-rounded" if theme in LEGACY_ROUNDED_THEMES else "square",
                "colored_poster_header": True,
                "colored_section_headers": True,
            }
    options = ThemeSettings.model_validate(settings)
    classes = [color, f"corners-{options.corners}"]
    if options.colored_poster_header:
        classes.append("colored-poster-header")
    if options.colored_section_headers:
        classes.append("colored-section-headers")
    return " ".join(classes)


class LayoutGeometry(BaseModel):
    """Initial, template-specific proportions before manual gutter adjustments."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, strict=True)
    scale: float = Field(gt=0, le=1)
    header: float = Field(ge=0, le=1)
    layout: float = Field(gt=0, le=1)
    columns: list[float] = Field(min_length=2, max_length=3)
    rows: list[float] = Field(min_length=1, max_length=2)
    vertical: dict[str, list[float]]
    horizontal: dict[str, list[float]]

    @field_validator("columns", "rows", "vertical", "horizontal")
    @classmethod
    def valid_shares(cls, value: list[float] | dict[str, list[float]]) -> list[float] | dict[str, list[float]]:
        groups = list(value.values()) if isinstance(value, dict) else [value]
        if len(groups) > 20 or any(
            not 1 <= len(shares) <= 5
            or any(not math.isfinite(share) or not 0 < share <= 1 for share in shares)
            or not math.isclose(sum(shares), 1, abs_tol=1e-6)
            for shares in groups
        ):
            raise ValueError("Initial layout areas must share their available space.")
        return value


class LayoutSizing(BaseModel):
    """Normalized, template-specific gutter positions, independent of poster zoom."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, strict=True)
    left: float = Field(default=0, ge=0, le=0.15)
    right: float = Field(default=0, ge=0, le=0.15)
    bottom: float = Field(default=0, ge=0, le=0.15)
    introduction: float | None = Field(default=None, ge=0.25, le=0.75)
    conclusions: float | None = Field(default=None, ge=0.25, le=0.75)
    splits: dict[str, Annotated[float, Field(ge=0.25, le=0.75)]] = Field(default_factory=dict)
    sections: dict[str, list[Annotated[float, Field(ge=0.2, le=1)]]] = Field(default_factory=dict)

    @field_validator("splits")
    @classmethod
    def split_count(cls, splits: dict[str, float]) -> dict[str, float]:
        if len(splits) > 20:
            raise ValueError("Too many section height boundaries.")
        return splits

    @field_validator("sections")
    @classmethod
    def section_shares(cls, groups: dict[str, list[float]]) -> dict[str, list[float]]:
        if len(groups) > 10 or any(
            len(shares) < 2 or len(shares) > 5
            or not math.isclose(sum(shares), 1, abs_tol=1e-8)
            for shares in groups.values()
        ):
            raise ValueError("Section widths must share the available row width.")
        return groups


@dataclass(frozen=True)
class Poster:
    pid: int
    name: str
    description: str | None
    width: float | None
    height: float | None
    template: str | None
    theme: str | None
    purchased: bool
    conference_date: datetime | None
    resumption: str | None = None
    units: str = "cm"
    logo: bytes | None = None
    logotype: str | None = None
    moreinfopng: bytes | None = None
    fonts: str | None = None
    layout_settings: dict[str, dict[str, object]] | None = None
    font_sizing: dict[str, float] | None = None
    layout_geometry: dict[str, dict[str, object]] | None = None
    theme_settings: dict[str, object] | None = None
    owner: bool = True
    editor: bool = True
    cid: int | None = None
    conference_name: str | None = None

    @property
    def font_sizes(self) -> FontSizing:
        return FontSizing.model_validate(self.font_sizing or {})

    @property
    def centimeters(self) -> tuple[float, float]:
        if self.width is None or self.height is None:
            raise ValueError(f"Poster {self.pid} dimensions have not been set")
        scale = POSTER_UNIT_TO_CM.get(self.units)
        if scale is None:
            raise ValueError(f"Poster {self.pid} has invalid dimension units")
        width, height = self.width * scale, self.height * scale
        if not all(0 < value <= 240 * 2.54 for value in (width, height)):
            raise ValueError(f"Poster {self.pid} dimensions must be within 609.6 cm")
        return width, height

    @property
    def inches(self) -> tuple[float, float]:
        width, height = self.centimeters
        return width / 2.54, height / 2.54

    @property
    def font_scale(self) -> float:
        """Use physical area so typography cannot feed back into its own sizing."""
        width, height = self.centimeters
        return width * height / (POSTER_MIN_WIDTH_CM * POSTER_MIN_HEIGHT_CM)

    @property
    def display_dimensions(self) -> str:
        width, height = self.centimeters
        scale = POSTER_UNIT_TO_CM[self.units]
        return f"{width / scale:g} x {height / scale:g} {self.units}"


class DownloadCooldown(Exception):
    def __init__(self, retry_at: datetime) -> None:
        super().__init__("Poster download cooldown is active")
        self.retry_at = retry_at


async def query_embedding(query: str) -> tuple[list[float] | None, str | None]:
    if not os.environ.get("OPENAI_API_KEY"):
        logger.info("Poster semantic search unavailable: OPENAI_API_KEY is not configured")
        return None, "Semantic search is unavailable; showing keyword matches."
    try:
        async with openai.AsyncOpenAI(timeout=10, max_retries=0) as client:
            result = await client.embeddings.create(
                model=os.environ.get("EMBEDDING_MODEL", "text-embedding-3-small"),
                input=query, dimensions=1536,
            )
    except openai.OpenAIError:
        logger.warning("Poster query embedding failed; using keyword search", exc_info=True)
        return None, "Semantic search is unavailable; showing keyword matches."
    embedding = result.data[0].embedding if result.data else []
    if len(embedding) != 1536 or not all(math.isfinite(value) for value in embedding):
        logger.error("Poster query embedding has invalid dimensions or values")
        return None, "Semantic search is unavailable; showing keyword matches."
    return embedding, None


class PosterStore:
    def __init__(self, database_env: str = "DATABASE_URL", schema: str = "public") -> None:
        self.database_env = database_env
        self.schema = schema
        self._last: tuple[int, Poster, float] | None = None

    def invalidate(self, uid: int, pid: int) -> None:
        if self._last is not None and self._last[1].pid == pid:
            self._last = None

    def clear_cache(self) -> None:
        self._last = None

    async def _connect(self) -> psycopg.AsyncConnection:
        dsn = os.environ.get(self.database_env)
        if not dsn:
            raise RuntimeError(f"{self.database_env} is required for posters")
        connection = await psycopg.AsyncConnection.connect(dsn)
        try:
            await connection.execute(sql.SQL("SET search_path TO {}, public").format(
                sql.Identifier(self.schema)
            ))
        except Exception:
            await connection.close()
            raise
        return connection

    _ROWS = """
        SELECT p.pid,
               coalesce(nullif(t.content, ''), nullif(p.description, ''), 'Untitled poster') AS name,
               p.description, p.width, p.height, p.template, p.theme,
               EXISTS (SELECT 1 FROM purchase b WHERE b.pid = p.pid) AS purchased,
               coalesce(assigned.starts, (SELECT min(c.starts) FROM show s JOIN conference c USING (cid)
                WHERE s.pid = p.pid)) AS conference_date,
               p.resumption, p.units, p.logo, p.logotype, p.moreinfopng, p.fonts,
               p.attributes->'layout-resizing',
               p.attributes->'font-sizing',
               p.attributes->'layout-geometry',
               p.attributes->'theme-settings',
               p.uid = viewer.uid AS owner,
               poster_access(p.uid, p.pid, viewer.uid, TRUE) AS editor,
               p.cid, assigned.name AS conference_name
        FROM poster p
        CROSS JOIN (SELECT %s::integer AS uid) viewer
        LEFT JOIN section t ON t.pid = p.pid AND t.which = 'title'
        LEFT JOIN conference assigned ON assigned.cid = p.cid
        WHERE poster_access(p.uid, p.pid, viewer.uid)
    """

    async def get(self, uid: int, pid: int) -> Poster | None:
        # Permissions must be rechecked even immediately after a sharing change.
        connection = await self._connect()
        async with connection:
            cursor = await connection.execute(self._ROWS + " AND p.pid = %s", (uid, pid))
            row = await cursor.fetchone()
        poster = Poster(*row) if row else None
        self._last = (uid, poster, time.monotonic() + 2) if poster else None
        return poster

    async def list(
        self, uid: int, query: str = "", embedding: list[float] | None = None,
        sort: Sort = "name", direction: Direction = "asc",
    ) -> list[Poster]:
        order = {
            "name": sql.SQL("lower(name)"),
            "conference_date": sql.SQL("conference_date"),
            "relevance": sql.SQL("score"),
        }[sort]
        if direction not in ("asc", "desc"):
            raise ValueError("Invalid poster sort direction")
        direction_sql = {"asc": sql.SQL("ASC"), "desc": sql.SQL("DESC")}[direction]
        params: list[object] = [uid]
        scoped = self._ROWS
        if query:
            vector = "[" + ",".join(map(str, embedding)) + "]" if embedding is not None else None
            multiplier = int(os.environ.get("AUTOCOMPLETE_VECTOR_CANDIDATE_MULTIPLIER", "4"))
            minimum = int(os.environ.get("AUTOCOMPLETE_VECTOR_CANDIDATE_MIN", "100"))
            k = float(os.environ.get("AUTOCOMPLETE_MERGE_RRF_K", "60"))
            fts_weight = float(os.environ.get("AUTOCOMPLETE_MERGE_FTS_WEIGHT", "1"))
            vector_weight = float(os.environ.get("AUTOCOMPLETE_MERGE_VECTOR_WEIGHT", "1"))
            if multiplier < 1 or minimum < 1 or not all(
                math.isfinite(value) and value > 0 for value in (k, fts_weight, vector_weight)
            ):
                raise ValueError("Invalid autocomplete ranking settings")
            if os.environ.get("AUTOCOMPLETE_MERGE_METHOD", "rrf").lower() != "rrf":
                raise ValueError("Only rrf autocomplete merging is supported")
            candidate_limit = max(100 * multiplier, minimum)
            statement = """
                WITH scoped AS (
            """ + scoped + """
                ), fts AS (
                    SELECT p.pid,
                           row_number() OVER (
                               ORDER BY ts_rank_cd(p.search_vector, websearch_to_tsquery('english', %s))
                                        DESC, p.pid
                           ) AS rank
                    FROM poster p JOIN scoped s USING (pid)
                    WHERE p.search_vector @@ websearch_to_tsquery('english', %s)
                    ORDER BY rank LIMIT %s
                ), vec AS (
                    SELECT p.pid, row_number() OVER (
                        ORDER BY p.embedding <=> %s::vector, p.pid
                    ) AS rank
                    FROM poster p JOIN scoped s USING (pid)
                    WHERE %s::vector IS NOT NULL AND p.embedding IS NOT NULL
                    ORDER BY rank LIMIT %s
                ), ranked AS (
                    SELECT coalesce(f.pid, v.pid) AS pid,
                           coalesce(%s / (%s + f.rank), 0) +
                           coalesce(%s / (%s + v.rank), 0) AS score
                    FROM fts f FULL OUTER JOIN vec v USING (pid)
                )
                SELECT s.* FROM scoped s JOIN ranked USING (pid)
            """
            params.extend([
                query, query, candidate_limit, vector, vector, candidate_limit,
                fts_weight, k, vector_weight, k,
            ])
        else:
            statement = "WITH scoped AS (" + scoped + ") SELECT * FROM scoped"
            if sort == "relevance":
                order = sql.SQL("lower(name)")
        statement += " ORDER BY {} {} NULLS LAST, lower(name), pid"
        query_statement = sql.SQL(statement).format(order, direction_sql)
        connection = await self._connect()
        async with connection:
            cursor = await connection.execute(query_statement, params)
            rows = await cursor.fetchall()
        return [Poster(*row) for row in rows]

    async def unpurchased_ids(
        self, uid: int, connection: psycopg.AsyncConnection | None = None,
    ) -> list[int]:
        """Find up to two of the owner's unpurchased posters."""
        if connection is None:
            connection = await self._connect()
            async with connection:
                return await self.unpurchased_ids(uid, connection)
        cursor = await connection.execute(
            "SELECT pid FROM poster p WHERE uid = %s AND NOT EXISTS "
            "(SELECT 1 FROM purchase b WHERE b.pid = p.pid) ORDER BY pid LIMIT 2",
            (uid,),
        )
        return [row[0] for row in await cursor.fetchall()]

    async def unpurchased(
        self, uid: int, connection: psycopg.AsyncConnection | None = None,
    ) -> int | None:
        """Find the owner's earliest unpurchased poster."""
        ids = await self.unpurchased_ids(uid, connection)
        return ids[0] if ids else None

    async def purchase(self, uid: int, pid: int, amount: Decimal, transid: str) -> bool:
        """Record one purchase, serializing concurrent attempts for the poster."""
        connection = await self._connect()
        async with connection:
            cursor = await connection.execute(
                'SELECT uid FROM "user" WHERE uid = %s FOR UPDATE', (uid,),
            )
            if await cursor.fetchone() is None:
                return False
            cursor = await connection.execute(
                "SELECT pid FROM poster WHERE uid = %s AND pid = %s FOR UPDATE",
                (uid, pid),
            )
            if await cursor.fetchone() is None:
                return False
            cursor = await connection.execute(
                "SELECT 1 FROM purchase WHERE uid = %s AND pid = %s",
                (uid, pid),
            )
            if await cursor.fetchone() is None:
                cursor = await connection.execute(
                    'UPDATE "user" SET printable = printable - 1 '
                    'WHERE uid = %s AND printable >= 1 RETURNING printable', (uid,),
                )
                if await cursor.fetchone() is None:
                    return False
                await connection.execute(
                    "INSERT INTO purchase (pid, uid, amount, transid, created) "
                    "VALUES (%s, %s, %s, %s, now())",
                    (pid, uid, amount, transid),
                )
        self.invalidate(uid, pid)
        return True

    async def unprint(self, uid: int, pid: int) -> bool:
        """Reverse the selected poster's purchase without deleting download history."""
        connection = await self._connect()
        async with connection:
            cursor = await connection.execute(
                'SELECT uid FROM "user" WHERE uid = %s FOR UPDATE', (uid,),
            )
            if await cursor.fetchone() is None:
                return False
            cursor = await connection.execute(
                "SELECT pid FROM poster WHERE uid = %s AND pid = %s FOR UPDATE",
                (uid, pid),
            )
            if await cursor.fetchone() is None:
                return False
            cursor = await connection.execute(
                "DELETE FROM purchase WHERE uid = %s AND pid = %s RETURNING pid",
                (uid, pid),
            )
            if await cursor.fetchone() is None:
                return False
            await connection.execute(
                'UPDATE "user" SET printable = printable + 1 WHERE uid = %s', (uid,),
            )
        self.invalidate(uid, pid)
        return True

    async def unpurchase_last(self) -> tuple[int, int] | None:
        """Reverse the newest purchase, primarily for local debugging."""
        latest = "SELECT pid, uid, created FROM purchase ORDER BY created DESC, pid DESC LIMIT 1"
        while True:
            connection = await self._connect()
            async with connection:
                cursor = await connection.execute(latest)
                candidate = await cursor.fetchone()
                if candidate is None:
                    return None
                pid, uid, _ = candidate
                cursor = await connection.execute(
                    'SELECT uid FROM "user" WHERE uid = %s FOR UPDATE', (uid,),
                )
                if await cursor.fetchone() is None:
                    continue
                cursor = await connection.execute(latest)
                if await cursor.fetchone() != candidate:
                    continue
                cursor = await connection.execute(
                    "DELETE FROM purchase WHERE pid = %s AND uid = %s RETURNING pid",
                    (pid, uid),
                )
                if await cursor.fetchone() is None:
                    continue
                await connection.execute(
                    'UPDATE "user" SET printable = printable + 1 WHERE uid = %s', (uid,),
                )
            self.invalidate(uid, pid)
            return pid, uid

    async def download_retry_at(
        self, pid: int, connection: psycopg.AsyncConnection | None = None,
    ) -> datetime | None:
        if connection is None:
            connection = await self._connect()
            async with connection:
                return await self.download_retry_at(pid, connection)
        cursor = await connection.execute(
            "SELECT max(next_download_at) FROM download "
            "WHERE pid = %s AND next_download_at > clock_timestamp()",
            (pid,),
        )
        row = await cursor.fetchone()
        return row[0] if row else None

    async def record_download(self, uid: int, pid: int, digest: str, interval: int) -> bool:
        """Record a download only while its poster is owned and purchased."""
        connection = await self._connect()
        async with connection:
            cursor = await connection.execute(
                "SELECT pid FROM poster WHERE uid = %s AND pid = %s FOR UPDATE",
                (uid, pid),
            )
            if await cursor.fetchone() is None:
                return False
            cursor = await connection.execute(
                "SELECT 1 FROM purchase WHERE uid = %s AND pid = %s",
                (uid, pid),
            )
            if await cursor.fetchone() is None:
                return False
            retry_at = await self.download_retry_at(pid, connection)
            if retry_at is not None:
                raise DownloadCooldown(retry_at)
            minutes = random.randint(1, interval)
            await connection.execute(
                "WITH timestamp AS (SELECT clock_timestamp() AS value) "
                "INSERT INTO download (pid, uid, hash, created, next_download_at) "
                "SELECT %s, %s, %s, value, value + %s * interval '1 minute' FROM timestamp",
                (pid, uid, digest, minutes),
            )
        return True

    async def create(self, uid: int) -> int:
        """Create a new poster for the owner."""
        connection = await self._connect()
        async with connection:
            cursor = await connection.execute('SELECT uid FROM "user" WHERE uid = %s FOR UPDATE', (uid,))
            if await cursor.fetchone() is None:
                raise ValueError("Poster owner no longer exists")
            theme = random.choice(installed_themes())
            fonts = random.choice(installed_fonts())
            cursor = await connection.execute(
                "INSERT INTO poster (uid, width, height, theme, fonts, created) "
                "VALUES (%s, NULL, NULL, %s, %s, now()) RETURNING pid",
                (uid, theme, fonts),
            )
            row = await cursor.fetchone()
            assert row is not None
            return row[0]

    async def initialize(self, uid: int, pid: int, template: str, theme: str) -> None:
        self.invalidate(uid, pid)
        connection = await self._connect()
        async with connection:
            await connection.execute(
                "UPDATE poster p SET template = coalesce(template, %s), "
                "theme = coalesce(theme, %s), updated = now() "
                "WHERE poster_access(p.uid, p.pid, %s, TRUE) AND pid = %s AND NOT EXISTS "
                "(SELECT 1 FROM purchase b WHERE b.pid = p.pid)",
                (template, theme, uid, pid),
            )
        self.invalidate(uid, pid)

    async def set_resumption(self, uid: int, pid: int, url: str | None) -> bool:
        self.invalidate(uid, pid)
        connection = await self._connect()
        async with connection:
            cursor = await connection.execute(
                "UPDATE poster SET resumption = %s WHERE uid = %s AND pid = %s RETURNING pid",
                (url, uid, pid),
            )
            saved = await cursor.fetchone() is not None
        self.invalidate(uid, pid)
        return saved

    async def delete(self, uid: int, pid: int) -> bool:
        self.invalidate(uid, pid)
        connection = await self._connect()
        async with connection:
            # Serialize deletion with draft creation for this owner.
            await connection.execute('SELECT uid FROM "user" WHERE uid = %s FOR UPDATE', (uid,))
            cursor = await connection.execute(
                "SELECT pid FROM poster WHERE uid = %s AND pid = %s FOR UPDATE", (uid, pid)
            )
            if await cursor.fetchone() is None:
                return False
            cursor = await connection.execute(
                "SELECT to_regclass(%s)", (f"{self.schema}.poster_memory",)
            )
            row = await cursor.fetchone()
            if row is not None and row[0] is not None:
                await connection.execute(
                    sql.SQL("DELETE FROM {} WHERE pid = %s").format(
                        sql.Identifier(self.schema, "poster_memory")
                    ), (pid,),
                )
            cursor = await connection.execute(
                "DELETE FROM poster WHERE uid = %s AND pid = %s RETURNING pid", (uid, pid)
            )
            return await cursor.fetchone() is not None

    async def content(self, uid: int, pid: int) -> tuple[list[tuple[str, str]], list[tuple[str, str | None]]]:
        connection = await self._connect()
        async with connection:
            cursor = await connection.execute(
                "SELECT s.which::text, s.content FROM section s JOIN poster p USING (pid) "
                "WHERE poster_access(p.uid, p.pid, %s) AND p.pid = %s ORDER BY s.which", (uid, pid),
            )
            sections = await cursor.fetchall()
            cursor = await connection.execute(
                "SELECT a.name, a.affiliation FROM authors a JOIN poster p USING (pid) "
                "WHERE poster_access(p.uid, p.pid, %s) AND p.pid = %s ORDER BY a.aid", (uid, pid),
            )
            authors = await cursor.fetchall()
        return sections, authors

    async def section_aliases(self, uid: int, pid: int) -> dict[str, str]:
        connection = await self._connect()
        async with connection:
            cursor = await connection.execute(
                "SELECT s.which::text, s.alias FROM section s JOIN poster p USING (pid) "
                "WHERE poster_access(p.uid, p.pid, %s) AND p.pid = %s AND s.alias IS NOT NULL", (uid, pid),
            )
            return dict(await cursor.fetchall())

    async def _lock_editable_poster(
        self, connection: psycopg.AsyncConnection, uid: int, pid: int,
    ) -> bool:
        cursor = await connection.execute(
            "SELECT p.pid FROM poster p WHERE p.pid = %s "
            "AND poster_access(p.uid, p.pid, %s, TRUE) "
            "AND NOT EXISTS (SELECT 1 FROM purchase b WHERE b.pid = p.pid) FOR UPDATE",
            (pid, uid),
        )
        return await cursor.fetchone() is not None

    async def save_section_alias(self, uid: int, pid: int, which: str, alias: str) -> bool:
        connection = await self._connect()
        async with connection:
            if not await self._lock_editable_poster(connection, uid, pid):
                return False
            cursor = await connection.execute(
                "INSERT INTO section (pid, which, alias, content, updated) "
                "SELECT p.pid, %s::section_which, %s, '', now() FROM poster p "
                "WHERE poster_access(p.uid, p.pid, %s, TRUE) AND p.pid = %s "
                "AND NOT EXISTS (SELECT 1 FROM purchase b WHERE b.pid = p.pid) "
                "ON CONFLICT (pid, which) DO UPDATE SET alias = excluded.alias RETURNING xid",
                (which, alias, uid, pid),
            )
            if await cursor.fetchone() is None:
                return False
            await connection.execute(
                "UPDATE poster p SET updated = now() "
                "WHERE poster_access(p.uid, p.pid, %s, TRUE) AND pid = %s", (uid, pid),
            )
        self.invalidate(uid, pid)
        return True

    async def save_section(self, uid: int, pid: int, which: str, value: str) -> bool:
        self.invalidate(uid, pid)
        connection = await self._connect()
        async with connection:
            if not await self._lock_editable_poster(connection, uid, pid):
                return False
            cursor = await connection.execute(
                "INSERT INTO section (pid, which, content, updated, embedding) "
                "SELECT p.pid, %s::section_which, %s, now(), NULL FROM poster p "
                "WHERE poster_access(p.uid, p.pid, %s, TRUE) AND p.pid = %s "
                "AND NOT EXISTS (SELECT 1 FROM purchase b WHERE b.pid = p.pid) "
                "ON CONFLICT (pid, which) DO UPDATE SET content = excluded.content, "
                "updated = excluded.updated, embedding = NULL RETURNING xid",
                (which, value, uid, pid),
            )
            if await cursor.fetchone() is None:
                return False
            await connection.execute(
                "UPDATE poster p SET updated = now(), embedding = NULL "
                "WHERE poster_access(p.uid, p.pid, %s, TRUE) AND pid = %s", (uid, pid),
            )
        self.invalidate(uid, pid)
        return True

    async def save_section_if_unchanged(
        self, uid: int, pid: int, which: str, value: str, expected: str | None,
    ) -> bool:
        connection = await self._connect()
        async with connection:
            if not await self._lock_editable_poster(connection, uid, pid):
                return False
            cursor = await connection.execute(
                "INSERT INTO section (pid, which, content, updated, embedding) "
                "SELECT p.pid, %s::section_which, %s, now(), NULL FROM poster p "
                "WHERE poster_access(p.uid, p.pid, %s, TRUE) AND p.pid = %s "
                "AND NOT EXISTS (SELECT 1 FROM purchase b WHERE b.pid = p.pid) "
                "AND (EXISTS (SELECT 1 FROM section s WHERE s.pid = p.pid "
                "AND s.which = %s::section_which AND s.content = %s) "
                "OR (%s::text IS NULL AND NOT EXISTS (SELECT 1 FROM section s "
                "WHERE s.pid = p.pid AND s.which = %s::section_which))) "
                "ON CONFLICT (pid, which) DO UPDATE SET content = excluded.content, "
                "updated = excluded.updated, embedding = NULL "
                "WHERE section.content = %s RETURNING xid",
                (which, value, uid, pid, which, expected, expected, which, expected),
            )
            if await cursor.fetchone() is None:
                return False
            await connection.execute(
                "UPDATE poster p SET updated = now(), embedding = NULL "
                "WHERE poster_access(p.uid, p.pid, %s, TRUE) AND pid = %s",
                (uid, pid),
            )
        self.invalidate(uid, pid)
        return True

    async def conference_details(self, uid: int, pid: int) -> tuple[str, dict]:
        connection = await self._connect()
        async with connection:
            cursor = await connection.execute(
                "SELECT c.name, c.details FROM poster p JOIN conference c USING (cid) "
                "WHERE poster_access(p.uid, p.pid, %s) AND p.pid = %s", (uid, pid),
            )
            row = await cursor.fetchone()
        return (row[0], row[1] or {}) if row else ("", {})

    async def set_theme(
        self, uid: int, pid: int, theme: str, settings: ThemeSettings,
    ) -> bool:
        if theme not in installed_themes():
            raise ValueError("Unknown poster theme")
        settings = ThemeSettings.model_validate(settings.model_dump())
        self.invalidate(uid, pid)
        connection = await self._connect()
        async with connection:
            cursor = await connection.execute(
                "UPDATE poster p SET theme = %s, "
                "attributes = jsonb_set(coalesce(p.attributes, '{}'::jsonb), "
                "'{theme-settings}', %s::jsonb, TRUE), updated = now() "
                "WHERE poster_access(p.uid, p.pid, %s, TRUE) AND p.pid = %s AND NOT EXISTS "
                "(SELECT 1 FROM purchase b WHERE b.pid = p.pid) RETURNING p.pid",
                (theme, Jsonb(settings.model_dump()), uid, pid),
            )
            saved = await cursor.fetchone() is not None
        self.invalidate(uid, pid)
        return saved

    async def set_fonts(self, uid: int, pid: int, fonts: str) -> bool:
        if fonts not in installed_fonts():
            raise ValueError("Unknown poster font set")
        self.invalidate(uid, pid)
        connection = await self._connect()
        async with connection:
            cursor = await connection.execute(
                "UPDATE poster p SET fonts = %s, updated = now() "
                "WHERE poster_access(p.uid, p.pid, %s, TRUE) AND p.pid = %s AND NOT EXISTS "
                "(SELECT 1 FROM purchase b WHERE b.pid = p.pid) RETURNING p.pid",
                (fonts, uid, pid),
            )
            saved = await cursor.fetchone() is not None
        self.invalidate(uid, pid)
        return saved

    async def set_font_sizing(
        self, uid: int, pid: int, target: Literal["sections", "title", "authors"], value: float,
    ) -> bool:
        sizing = FontSizing.model_validate({target: value})
        self.invalidate(uid, pid)
        connection = await self._connect()
        async with connection:
            cursor = await connection.execute(
                "UPDATE poster p SET attributes = jsonb_set("
                "coalesce(p.attributes, '{}'::jsonb), '{font-sizing}', "
                "coalesce(p.attributes->'font-sizing', '{}'::jsonb) || %s::jsonb, TRUE), "
                "updated = now() WHERE poster_access(p.uid, p.pid, %s, TRUE) AND p.pid = %s "
                "AND NOT EXISTS (SELECT 1 FROM purchase b WHERE b.pid = p.pid) "
                "RETURNING p.pid",
                (Jsonb(sizing.model_dump(exclude_unset=True)), uid, pid),
            )
            saved = await cursor.fetchone() is not None
        self.invalidate(uid, pid)
        return saved

    async def set_layout_geometry(
        self, uid: int, pid: int, template: str, geometry: LayoutGeometry, *,
        replace_stale: LayoutGeometry | None = None,
    ) -> LayoutGeometry | None:
        if template not in TEMPLATES:
            raise ValueError("Unknown poster template")
        self.invalidate(uid, pid)
        connection = await self._connect()
        async with connection:
            cursor = await connection.execute(
                "UPDATE poster p SET attributes = jsonb_set("
                "coalesce(p.attributes, '{}'::jsonb), '{layout-geometry}', "
                "(%s::jsonb->'layout-geometry') || CASE "
                "WHEN p.attributes->'layout-geometry'->%s = %s::jsonb "
                "THEN coalesce(p.attributes->'layout-geometry', '{}'::jsonb) - %s "
                "ELSE coalesce(p.attributes->'layout-geometry', '{}'::jsonb) END, TRUE) "
                "WHERE poster_access(p.uid, p.pid, %s, TRUE) AND p.pid = %s "
                "AND coalesce(p.template, 'arena') = %s "
                "AND NOT EXISTS (SELECT 1 FROM purchase b WHERE b.pid = p.pid) "
                "RETURNING p.attributes->'layout-geometry'->%s",
                (
                    Jsonb({"layout-geometry": {template: geometry.model_dump()}}),
                    template,
                    Jsonb(replace_stale.model_dump()) if replace_stale is not None else None,
                    template, uid, pid, template, template,
                ),
            )
            row = await cursor.fetchone()
        self.invalidate(uid, pid)
        return LayoutGeometry.model_validate(row[0]) if row else None

    async def set_layout_sizing(
        self, uid: int, pid: int, template: str, sizing: LayoutSizing,
    ) -> bool:
        if template not in TEMPLATES:
            raise ValueError("Unknown poster template")
        self.invalidate(uid, pid)
        connection = await self._connect()
        async with connection:
            cursor = await connection.execute(
                "UPDATE poster p SET attributes = jsonb_set("
                "coalesce(p.attributes, '{}'::jsonb), '{layout-resizing}', "
                "coalesce(p.attributes->'layout-resizing', '{}'::jsonb) || %s::jsonb, TRUE), "
                "updated = now() WHERE poster_access(p.uid, p.pid, %s, TRUE) AND p.pid = %s "
                "AND coalesce(p.template, 'arena') = %s "
                "AND NOT EXISTS (SELECT 1 FROM purchase b WHERE b.pid = p.pid) "
                "RETURNING p.pid",
                (Jsonb({template: sizing.model_dump()}), uid, pid, template),
            )
            saved = await cursor.fetchone() is not None
        self.invalidate(uid, pid)
        return saved

    _OPTIMIZATION_SNAPSHOT = """
        SELECT md5(jsonb_build_object(
            'poster', to_jsonb(p),
            'sections', (SELECT jsonb_agg(to_jsonb(s) ORDER BY s.which)
                         FROM section s WHERE s.pid = p.pid),
            'authors', (SELECT jsonb_agg(to_jsonb(a) ORDER BY a.aid)
                        FROM authors a WHERE a.pid = p.pid),
            'sources', (SELECT jsonb_agg(to_jsonb(s) ORDER BY s.sid)
                        FROM source s WHERE s.pid = p.pid)
        )::text)
        FROM poster p WHERE p.pid = %s AND poster_access(p.uid, p.pid, %s, TRUE)
        AND NOT EXISTS (SELECT 1 FROM purchase b WHERE b.pid = p.pid)
    """

    async def _optimization_snapshot(
        self, connection: psycopg.AsyncConnection, uid: int, pid: int,
    ) -> str | None:
        cursor = await connection.execute(self._OPTIMIZATION_SNAPSHOT, (pid, uid))
        row = await cursor.fetchone()
        return row[0] if row else None

    async def optimization_snapshot(self, uid: int, pid: int) -> str | None:
        connection = await self._connect()
        async with connection:
            return await self._optimization_snapshot(connection, uid, pid)

    async def save_optimization(
        self, uid: int, pid: int, template: str, snapshot: str, *,
        sizing: LayoutSizing, fonts: FontSizing, geometry: LayoutGeometry,
        sections: dict[str, str],
    ) -> bool:
        """Commit an already sanitized result only against its exact input state."""
        if template not in TEMPLATES:
            raise ValueError("Unknown poster template")
        sizing = LayoutSizing.model_validate(sizing.model_dump())
        fonts = FontSizing.model_validate(fonts.model_dump())
        geometry = LayoutGeometry.model_validate(geometry.model_dump())
        connection = await self._connect()
        async with connection:
            cursor = await connection.execute(
                "SELECT pid FROM poster p WHERE p.pid = %s "
                "AND poster_access(p.uid, p.pid, %s, TRUE) "
                "AND coalesce(p.template, 'arena') = %s FOR UPDATE", (pid, uid, template),
            )
            if await cursor.fetchone() is None:
                return False
            for table in ("section", "authors", "source", "userposter"):
                await connection.execute(
                    sql.SQL("SELECT 1 FROM {} WHERE pid = %s FOR UPDATE").format(
                        sql.Identifier(table),
                    ), (pid,),
                )
            cursor = await connection.execute(self._OPTIMIZATION_SNAPSHOT, (pid, uid))
            row = await cursor.fetchone()
            if row is None or row[0] != snapshot:
                return False
            for which, value in sections.items():
                await connection.execute(
                    "INSERT INTO section (pid, which, content, updated, embedding) "
                    "VALUES (%s, %s::section_which, %s, now(), NULL) "
                    "ON CONFLICT (pid, which) DO UPDATE SET content = excluded.content, "
                    "updated = excluded.updated, embedding = NULL",
                    (pid, which, value),
                )
            await connection.execute(
                "UPDATE poster SET attributes = "
                "jsonb_set(jsonb_set(coalesce(attributes, '{}'::jsonb), "
                "'{layout-resizing}', coalesce(attributes->'layout-resizing', '{}'::jsonb) "
                "|| %s::jsonb, TRUE), '{layout-geometry}', "
                "coalesce(attributes->'layout-geometry', '{}'::jsonb) || %s::jsonb, TRUE) "
                "|| %s::jsonb, updated = now(), embedding = NULL WHERE pid = %s",
                (
                    Jsonb({template: sizing.model_dump()}),
                    Jsonb({template: geometry.model_dump()}),
                    Jsonb({"font-sizing": fonts.model_dump()}), pid,
                ),
            )
        self.invalidate(uid, pid)
        return True

    async def set_dimensions(
        self, uid: int, pid: int, width: float, height: float, units: str,
        template: str | None = None,
    ) -> bool:
        scale = POSTER_UNIT_TO_CM.get(units)
        if scale is None or not all(
            math.isfinite(value) and 0 < value <= 609.6 for value in (width, height)
        ):
            raise ValueError("Invalid poster dimensions or units")
        if template is not None and template not in TEMPLATES:
            raise ValueError("Unknown poster template")
        unit_width, unit_height = width / scale, height / scale
        self.invalidate(uid, pid)
        connection = await self._connect()
        async with connection:
            cursor = await connection.execute(
                "UPDATE poster p SET width = %s, height = %s, units = %s, "
                "template = %s, updated = now() "
                "WHERE poster_access(p.uid, p.pid, %s, TRUE) AND p.pid = %s AND NOT EXISTS "
                "(SELECT 1 FROM purchase b WHERE b.pid = p.pid) RETURNING p.pid",
                (
                    unit_width, unit_height, units,
                    template or ("arena" if width >= height else "vertical"), uid, pid,
                ),
            )
            saved = await cursor.fetchone() is not None
        self.invalidate(uid, pid)
        return saved


_store = PosterStore()


def store() -> PosterStore:
    return _store


async def poster_context(connection: HTTPConnection) -> None:
    """Resolve the selected poster only after trusted account identity is installed."""
    connection.state.poster_id = None
    data = identity.session(connection)
    pid = data.get("poster_id") if data is not None else None
    uid = getattr(connection.state, "user_id", None)
    if type(pid) is int and uid is not None:
        poster = await store().get(uid, pid)
        if poster is not None:
            connection.state.poster_id = poster.pid
            return
    if data is not None:
        data.pop("poster_id", None)
