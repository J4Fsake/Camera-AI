-- P5-1: AI descriptions of event snapshots + natural-language event search.
-- Requires 20261223130000_p1_7_events.sql. NOT applied automatically: run it yourself (SQL editor or
-- `supabase db push`), see CLAUDE.md "P5-1 user steps".
--
-- 1. cameras.ai_descriptions_enabled: opt-in, default OFF. Only snapshots of cameras with this flag are
--    ever sent to Claude (the event consumer checks it before touching the image).
-- 2. events.ai_description (jsonb, written by the event consumer) + events.ai_search (generated tsvector
--    over its text fields, 'simple' config: no stemming, Vietnamese words are split on spaces) + GIN index.
-- 3. search_events(): the one query behind POST /events/search. Called by CameraServer with the
--    service-role key (which bypasses RLS), so it filters by user_id AND camera ids itself; EXECUTE is
--    revoked from everyone but service_role, so a browser cannot call it with someone else's user id.
-- 4. ai_usage + ai_usage_add(): Claude tokens/cost per (UTC day, user, kind); the daily budgets are
--    read from it, so several consumers / API workers share one budget.

-- 1 ----------------------------------------------------------------------------------------------
ALTER TABLE public.cameras
  ADD COLUMN IF NOT EXISTS ai_descriptions_enabled BOOLEAN NOT NULL DEFAULT false;

COMMENT ON COLUMN public.cameras.ai_descriptions_enabled IS
  'P5-1 opt-in: when true (and the server has AI_DESCRIBE_ENABLED), a crop of the person in each intrusion snapshot is sent to the Claude API to generate a text description. Default false.';

-- 2 ----------------------------------------------------------------------------------------------
ALTER TABLE public.events
  ADD COLUMN IF NOT EXISTS ai_description JSONB;

COMMENT ON COLUMN public.events.ai_description IS
  'P5-1: {"person_visible", "clothing", "carrying", "action", "description", "model", "version", "described_at"}; NULL = not described (camera not opted in, budget, error).';

ALTER TABLE public.events
  ADD COLUMN IF NOT EXISTS ai_search tsvector GENERATED ALWAYS AS (
    to_tsvector(
      'simple'::regconfig,
      coalesce(ai_description->>'clothing', '') || ' ' ||
      coalesce(ai_description->>'carrying', '') || ' ' ||
      coalesce(ai_description->>'action', '') || ' ' ||
      coalesce(ai_description->>'description', '')
    )
  ) STORED;

CREATE INDEX IF NOT EXISTS events_ai_search_idx ON public.events USING GIN (ai_search);

-- 3 ----------------------------------------------------------------------------------------------
-- p_text_terms: each term is ANDed inside (plainto_tsquery), terms are ORed and ranked with ts_rank.
-- p_tod_from/p_tod_to: local time-of-day window in p_tz, applied to every day of the range; from > to wraps
-- past midnight; '24:00' is a valid end.
CREATE OR REPLACE FUNCTION public.search_events(
  p_user_id UUID,
  p_camera_ids UUID[],
  p_time_from TIMESTAMPTZ DEFAULT NULL,
  p_time_to TIMESTAMPTZ DEFAULT NULL,
  p_tz TEXT DEFAULT 'UTC',
  p_tod_from TIME DEFAULT NULL,
  p_tod_to TIME DEFAULT NULL,
  p_zone_names TEXT[] DEFAULT '{}',
  p_identity TEXT DEFAULT NULL,
  p_text_terms TEXT[] DEFAULT '{}',
  p_limit INTEGER DEFAULT 24
)
RETURNS TABLE (
  id UUID,
  camera_id UUID,
  user_id UUID,
  started_at TIMESTAMPTZ,
  zone_names TEXT[],
  identity_name TEXT,
  snapshot_path TEXT,
  ai_description JSONB,
  rank REAL
)
LANGUAGE sql
STABLE
SET search_path = public
AS $$
  WITH q AS (
    SELECT (
      SELECT string_agg('(' || plainto_tsquery('simple'::regconfig, t)::text || ')', ' | ')
      FROM unnest(coalesce(p_text_terms, '{}'::text[])) AS t
      WHERE plainto_tsquery('simple'::regconfig, t)::text <> ''
    )::tsquery AS tsq
  )
  SELECT
    e.id, e.camera_id, e.user_id, e.started_at, e.zone_names, e.identity_name, e.snapshot_path,
    e.ai_description,
    (CASE WHEN q.tsq IS NULL THEN 0 ELSE ts_rank(e.ai_search, q.tsq) END)::real AS rank
  FROM public.events e
  CROSS JOIN q
  WHERE e.user_id = p_user_id
    AND e.camera_id = ANY (p_camera_ids)
    AND (p_time_from IS NULL OR e.started_at >= p_time_from)
    AND (p_time_to IS NULL OR e.started_at < p_time_to)
    AND (
      p_tod_from IS NULL OR p_tod_to IS NULL
      OR CASE
           WHEN p_tod_from < p_tod_to
             THEN (e.started_at AT TIME ZONE p_tz)::time >= p_tod_from
              AND (e.started_at AT TIME ZONE p_tz)::time < p_tod_to
           ELSE (e.started_at AT TIME ZONE p_tz)::time >= p_tod_from
             OR (e.started_at AT TIME ZONE p_tz)::time < p_tod_to
         END
    )
    AND (coalesce(cardinality(p_zone_names), 0) = 0 OR e.zone_names && p_zone_names)
    AND (
      p_identity IS NULL
      OR (p_identity = 'unknown' AND e.identity_name IS NULL)
      OR (p_identity <> 'unknown' AND lower(e.identity_name) = lower(p_identity))
    )
    AND (q.tsq IS NULL OR e.ai_search @@ q.tsq)
  ORDER BY (CASE WHEN q.tsq IS NULL THEN 0 ELSE ts_rank(e.ai_search, q.tsq) END) DESC, e.started_at DESC
  LIMIT greatest(1, least(coalesce(p_limit, 24), 100));
$$;

REVOKE ALL ON FUNCTION public.search_events(UUID, UUID[], TIMESTAMPTZ, TIMESTAMPTZ, TEXT, TIME, TIME, TEXT[], TEXT, TEXT[], INTEGER)
  FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.search_events(UUID, UUID[], TIMESTAMPTZ, TIMESTAMPTZ, TEXT, TIME, TIME, TEXT[], TEXT, TEXT[], INTEGER)
  TO service_role;

-- 4 ----------------------------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.ai_usage (
  day DATE NOT NULL,                                   -- UTC day
  user_id UUID NOT NULL,                               -- camera owner (describe) / searching user (search)
  kind TEXT NOT NULL CHECK (kind IN ('describe', 'search')),
  calls INTEGER NOT NULL DEFAULT 0,
  input_tokens BIGINT NOT NULL DEFAULT 0,
  output_tokens BIGINT NOT NULL DEFAULT 0,
  cost_usd NUMERIC(12, 6) NOT NULL DEFAULT 0,          -- tokens x the configured per-MTok prices (an estimate)
  updated_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
  PRIMARY KEY (day, user_id, kind)
);

ALTER TABLE public.ai_usage ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS "Users can view own ai usage" ON public.ai_usage;
CREATE POLICY "Users can view own ai usage"
ON public.ai_usage
FOR SELECT
TO authenticated
USING (auth.uid() = user_id);

COMMENT ON TABLE public.ai_usage IS 'Claude usage per day/user/kind (P5-1). Written by CameraServer through ai_usage_add(); no INSERT/UPDATE policy.';

CREATE OR REPLACE FUNCTION public.ai_usage_add(
  p_day DATE,
  p_user_id UUID,
  p_kind TEXT,
  p_calls INTEGER,
  p_input_tokens BIGINT,
  p_output_tokens BIGINT,
  p_cost_usd NUMERIC
)
RETURNS VOID
LANGUAGE sql
SET search_path = public
AS $$
  INSERT INTO public.ai_usage AS u (day, user_id, kind, calls, input_tokens, output_tokens, cost_usd)
  VALUES (p_day, p_user_id, p_kind, p_calls, p_input_tokens, p_output_tokens, p_cost_usd)
  ON CONFLICT (day, user_id, kind) DO UPDATE SET
    calls = u.calls + EXCLUDED.calls,
    input_tokens = u.input_tokens + EXCLUDED.input_tokens,
    output_tokens = u.output_tokens + EXCLUDED.output_tokens,
    cost_usd = u.cost_usd + EXCLUDED.cost_usd,
    updated_at = now();
$$;

REVOKE ALL ON FUNCTION public.ai_usage_add(DATE, UUID, TEXT, INTEGER, BIGINT, BIGINT, NUMERIC)
  FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.ai_usage_add(DATE, UUID, TEXT, INTEGER, BIGINT, BIGINT, NUMERIC)
  TO service_role;
