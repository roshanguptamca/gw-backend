from dataclasses import dataclass
from typing import Mapping


@dataclass(frozen=True)
class Record:
    id: str
    slug: str
    category: str
    titles: Mapping[str, str]
    duration_seconds: int
    published: bool
    media_url: str | None = None
    audio_locales: tuple[str, ...] = ()
    subtitle_locales: tuple[str, ...] = ()


def list_published(
    records: tuple[Record, ...], locale: str, category: str | None, limit: int, offset: int
) -> list[dict]:
    result = []
    for record in sorted(records, key=lambda item: item.id):
        if not record.published or (category and record.category != category):
            continue
        actual = locale if locale in record.titles else "en"
        if actual not in record.titles:
            continue
        result.append(
            dict(
                id=record.id,
                slug=record.slug,
                category=record.category,
                title=record.titles[actual],
                locale=actual,
                duration_seconds=record.duration_seconds,
                media_url=record.media_url,
                audio_locales=list(record.audio_locales),
                subtitle_locales=list(record.subtitle_locales),
            )
        )
    return result[offset : offset + limit]
