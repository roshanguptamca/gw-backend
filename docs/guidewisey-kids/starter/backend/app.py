from typing import Literal
from fastapi import FastAPI, Query
from pydantic import BaseModel
from catalogue import Record, list_published

Locale = Literal["hi", "en", "mr", "gu", "nl", "bn", "ta", "te"]
Category = Literal["stories", "maths", "science", "languages", "coding", "discovery"]
LOCALES: tuple[Locale, ...] = ("hi", "en", "mr", "gu", "nl", "bn", "ta", "te")

class Episode(BaseModel):
    id: str
    slug: str
    title: str
    locale: Locale
    category: Category
    duration_seconds: int
    media_url: str | None = None
    audio_locales: list[Locale]
    subtitle_locales: list[Locale]

RECORDS: tuple[Record, ...] = ()

app = FastAPI(title="GuideWisey Kids", version="0.1.0", docs_url=None, redoc_url=None)

@app.get("/v1/health", operation_id="health")
def health() -> dict[str, str]:
    return {"status": "ok"}

@app.get("/v1/locales", operation_id="listLocales")
def locales() -> tuple[Locale, ...]:
    return LOCALES

@app.get("/v1/episodes", operation_id="listEpisodes", response_model=list[Episode])
def episodes(
    locale: Locale = "en",
    category: Category | None = None,
    limit: int = Query(20, ge=1, le=50),
    offset: int = Query(0, ge=0),
) -> list[Episode]:
    # Deliberately empty until approved content storage is implemented.
    return [Episode.model_validate(row) for row in list_published(RECORDS, locale, category, limit, offset)]
