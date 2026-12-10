CREATE TABLE IF NOT EXISTS episodes (
 id text PRIMARY KEY, slug text UNIQUE NOT NULL,
 category text NOT NULL CHECK (category IN ('stories','maths','science','languages','coding','discovery')),
 titles jsonb NOT NULL CHECK (jsonb_typeof(titles) = 'object' AND titles ? 'en'),
 duration_seconds integer NOT NULL CHECK (duration_seconds > 0),
 published boolean NOT NULL DEFAULT false,
 media_url text,
 audio_locales text[] NOT NULL DEFAULT '{}',
 subtitle_locales text[] NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS episodes_public_category_idx ON episodes(category,id) WHERE published;
