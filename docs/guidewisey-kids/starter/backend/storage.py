import psycopg
from psycopg.rows import dict_row


def fetch_published(
    dsn: str, locale: str, category: str | None, limit: int, offset: int
) -> list[dict]:
    with psycopg.connect(dsn, connect_timeout=3, row_factory=dict_row) as conn:
        with conn.cursor() as cur:
            cur.execute("SET LOCAL statement_timeout = '3000ms'")
            cur.execute(
                """SELECT id, slug, category,
                COALESCE(titles ->> %s, titles ->> 'en') AS title,
                CASE WHEN titles ->> %s IS NOT NULL THEN %s ELSE 'en' END AS locale,
                duration_seconds, media_url, audio_locales, subtitle_locales
                FROM episodes WHERE published AND (%s::text IS NULL OR category = %s)
                ORDER BY id LIMIT %s OFFSET %s""",
                (locale, locale, locale, category, category, limit, offset),
            )
            return list(cur.fetchall())
