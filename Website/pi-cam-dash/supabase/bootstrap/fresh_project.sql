-- =====================================================================================================
-- Camera-AI: full schema for a NEW, EMPTY Supabase project, in one script.
--
-- = every file in ../migrations/ applied in order (20251015… → 20261223180000), folded into the final
--   state: the cameras.password column is never created (P0-4 drops it), stream_url is optional (P2-5),
--   the one-off data cleanup of 20251020041623 is skipped (empty project).
-- Small deliberate differences from the migration chain: SET search_path on the two older trigger
-- functions (handle_new_user, handle_profile_updated_at) and explicit table GRANTs (Supabase adds them by
-- default; written out so the script does not depend on the project's default privileges).
--
-- How to run: Supabase dashboard → SQL Editor → paste this whole file → Run. It is one transaction:
-- if any statement fails, nothing is created. Run it ONCE, on an empty project only (it is not idempotent
-- against an existing schema; an existing project uses the files in ../migrations/ instead).
-- Afterwards: make yourself admin (section 99 at the end), deploy the admin-users Edge Function.
-- =====================================================================================================

BEGIN;

-- 1. Shared helpers ------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.update_updated_at_column()
RETURNS TRIGGER
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public
AS $$
BEGIN
  NEW.updated_at = NOW();
  RETURN NEW;
END;
$$;

-- 2. Roles ---------------------------------------------------------------------------------------------
CREATE TYPE public.app_role AS ENUM ('admin', 'user');

CREATE TABLE public.user_roles (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id UUID REFERENCES auth.users(id) ON DELETE CASCADE NOT NULL,
  role public.app_role NOT NULL,
  created_at TIMESTAMP WITH TIME ZONE DEFAULT now(),
  UNIQUE (user_id, role)
);

ALTER TABLE public.user_roles ENABLE ROW LEVEL SECURITY;

CREATE OR REPLACE FUNCTION public.has_role(_user_id UUID, _role app_role)
RETURNS BOOLEAN
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = public
AS $$
  SELECT EXISTS (
    SELECT 1
    FROM public.user_roles
    WHERE user_id = _user_id
      AND role = _role
  )
$$;

CREATE POLICY "Users can view their own roles" ON public.user_roles
  FOR SELECT TO authenticated USING (auth.uid() = user_id);
CREATE POLICY "Admins can view all roles" ON public.user_roles
  FOR SELECT TO authenticated USING (public.has_role(auth.uid(), 'admin'));
CREATE POLICY "Admins can insert roles" ON public.user_roles
  FOR INSERT TO authenticated WITH CHECK (public.has_role(auth.uid(), 'admin'));
CREATE POLICY "Admins can delete roles" ON public.user_roles
  FOR DELETE TO authenticated USING (public.has_role(auth.uid(), 'admin'));

-- 3. Cameras -------------------------------------------------------------------------------------------
CREATE TABLE public.cameras (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id UUID NOT NULL REFERENCES auth.users(id) ON DELETE CASCADE,
  name TEXT NOT NULL,
  stream_url TEXT DEFAULT '',
  location TEXT,
  is_online BOOLEAN DEFAULT false,
  created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
  updated_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
  -- P0-4: SHA-256 hex of the device token (plaintext never stored; set through the CameraServer API)
  device_token_hash TEXT,
  device_token_created_at TIMESTAMP WITH TIME ZONE,
  -- P2-5: feature flags read by the server when a camera's pipeline starts
  person_detection_enabled BOOLEAN DEFAULT false,
  face_recognition_enabled BOOLEAN DEFAULT false,
  -- P5-1: opt-in, only these cameras' snapshots are ever sent to Claude
  ai_descriptions_enabled BOOLEAN NOT NULL DEFAULT false,
  CONSTRAINT cameras_device_token_hash_format
    CHECK (device_token_hash IS NULL OR device_token_hash ~ '^[0-9a-f]{64}$')
);

COMMENT ON COLUMN public.cameras.stream_url IS 'Deprecated (P2-5): unused. The API base URL is VITE_API_BASE_URL.';
COMMENT ON COLUMN public.cameras.device_token_hash IS
  'SHA-256 (hex) of the camera device token. Plaintext is never stored. Set via the CameraServer API.';
COMMENT ON COLUMN public.cameras.device_token_created_at IS 'When the current device token was created/rotated.';
COMMENT ON COLUMN public.cameras.ai_descriptions_enabled IS
  'P5-1 opt-in: when true (and the server has AI_DESCRIBE_ENABLED), a crop of the person in each intrusion snapshot is sent to the Claude API to generate a text description. Default false.';

ALTER TABLE public.cameras ENABLE ROW LEVEL SECURITY;

CREATE POLICY "Users can view own cameras" ON public.cameras
  FOR SELECT USING (auth.uid() = user_id);
CREATE POLICY "Users can insert own cameras" ON public.cameras
  FOR INSERT WITH CHECK (auth.uid() = user_id);
CREATE POLICY "Users can update own cameras" ON public.cameras
  FOR UPDATE USING (auth.uid() = user_id);
CREATE POLICY "Users can delete own cameras" ON public.cameras
  FOR DELETE USING (auth.uid() = user_id);
CREATE POLICY "Admins can view all cameras" ON public.cameras
  FOR SELECT TO authenticated USING (public.has_role(auth.uid(), 'admin'));
CREATE POLICY "Admins can update all cameras" ON public.cameras
  FOR UPDATE TO authenticated USING (public.has_role(auth.uid(), 'admin'));
CREATE POLICY "Admins can delete all cameras" ON public.cameras
  FOR DELETE TO authenticated USING (public.has_role(auth.uid(), 'admin'));
CREATE POLICY "Admins can insert cameras for any user" ON public.cameras
  FOR INSERT TO authenticated WITH CHECK (has_role(auth.uid(), 'admin'::app_role));

CREATE TRIGGER update_cameras_updated_at
  BEFORE UPDATE ON public.cameras
  FOR EACH ROW EXECUTE FUNCTION public.update_updated_at_column();

-- 4. Profiles + sign-up triggers ---------------------------------------------------------------------------
CREATE TABLE public.profiles (
  id UUID PRIMARY KEY REFERENCES auth.users(id) ON DELETE CASCADE,
  full_name TEXT NOT NULL,
  phone_number TEXT,
  created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
  updated_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
);

ALTER TABLE public.profiles ENABLE ROW LEVEL SECURITY;

CREATE POLICY "Users can view their own profile" ON public.profiles
  FOR SELECT USING (auth.uid() = id);
CREATE POLICY "Users can update their own profile" ON public.profiles
  FOR UPDATE USING (auth.uid() = id);
CREATE POLICY "Users can insert their own profile" ON public.profiles
  FOR INSERT WITH CHECK (auth.uid() = id);
CREATE POLICY "Admins can view all profiles" ON public.profiles
  FOR SELECT USING (has_role(auth.uid(), 'admin'::app_role));
CREATE POLICY "Admins can update all profiles" ON public.profiles
  FOR UPDATE USING (has_role(auth.uid(), 'admin'::app_role));

CREATE OR REPLACE FUNCTION public.handle_profile_updated_at()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = public
AS $$
BEGIN
  NEW.updated_at = NOW();
  RETURN NEW;
END;
$$;

CREATE TRIGGER update_profiles_updated_at
  BEFORE UPDATE ON public.profiles
  FOR EACH ROW EXECUTE FUNCTION public.handle_profile_updated_at();

-- Every new auth user gets a profile row (full_name/phone_number from the sign-up metadata) ...
CREATE OR REPLACE FUNCTION public.handle_new_user()
RETURNS TRIGGER
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public
AS $$
BEGIN
  INSERT INTO public.profiles (id, full_name, phone_number)
  VALUES (
    NEW.id,
    COALESCE(NEW.raw_user_meta_data->>'full_name', ''),
    COALESCE(NEW.raw_user_meta_data->>'phone_number', '')
  );
  RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS on_auth_user_created ON auth.users;
CREATE TRIGGER on_auth_user_created
  AFTER INSERT ON auth.users
  FOR EACH ROW EXECUTE FUNCTION public.handle_new_user();

-- ... and the role 'user'.
CREATE OR REPLACE FUNCTION public.handle_new_user_role()
RETURNS TRIGGER
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public
AS $$
BEGIN
  INSERT INTO public.user_roles (user_id, role)
  VALUES (NEW.id, 'user'::app_role);
  RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS on_auth_user_created_assign_role ON auth.users;
CREATE TRIGGER on_auth_user_created_assign_role
  AFTER INSERT ON auth.users
  FOR EACH ROW EXECUTE FUNCTION public.handle_new_user_role();

-- 5. Legacy videos/images tables (generated by Lovable; kept so the schema matches types.ts, unused by the
--    current code: recordings and snapshots live on the CameraServer disk) -------------------------------
CREATE TABLE public.videos (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  camera_id UUID REFERENCES public.cameras(id) ON DELETE CASCADE NOT NULL,
  user_id UUID REFERENCES auth.users(id) ON DELETE CASCADE NOT NULL,
  video_url TEXT NOT NULL,
  description TEXT,
  recorded_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
  created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
);

ALTER TABLE public.videos ENABLE ROW LEVEL SECURITY;

CREATE POLICY "Users can view their own videos" ON public.videos
  FOR SELECT USING (auth.uid() = user_id);
CREATE POLICY "Users can insert their own videos" ON public.videos
  FOR INSERT WITH CHECK (auth.uid() = user_id);
CREATE POLICY "Users can delete their own videos" ON public.videos
  FOR DELETE USING (auth.uid() = user_id);
CREATE POLICY "Admins can view all videos" ON public.videos
  FOR SELECT USING (has_role(auth.uid(), 'admin'::app_role));
CREATE POLICY "Admins can delete all videos" ON public.videos
  FOR DELETE USING (has_role(auth.uid(), 'admin'::app_role));

CREATE TABLE public.images (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  camera_id UUID REFERENCES public.cameras(id) ON DELETE CASCADE NOT NULL,
  user_id UUID REFERENCES auth.users(id) ON DELETE CASCADE NOT NULL,
  image_url TEXT NOT NULL,
  description TEXT,
  detected_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
  created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
);

ALTER TABLE public.images ENABLE ROW LEVEL SECURITY;

CREATE POLICY "Users can view their own images" ON public.images
  FOR SELECT USING (auth.uid() = user_id);
CREATE POLICY "Users can insert their own images" ON public.images
  FOR INSERT WITH CHECK (auth.uid() = user_id);
CREATE POLICY "Users can delete their own images" ON public.images
  FOR DELETE USING (auth.uid() = user_id);
CREATE POLICY "Admins can view all images" ON public.images
  FOR SELECT USING (has_role(auth.uid(), 'admin'::app_role));
CREATE POLICY "Admins can delete all images" ON public.images
  FOR DELETE USING (has_role(auth.uid(), 'admin'::app_role));

-- 6. Support chat (ChatButton + Admin page) ------------------------------------------------------------
CREATE TABLE public.conversations (
  id UUID NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  user_id UUID NOT NULL REFERENCES public.profiles(id) ON DELETE CASCADE,
  created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
  updated_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
  last_message TEXT,
  unread_count INTEGER DEFAULT 0
);

CREATE TABLE public.messages (
  id UUID NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  conversation_id UUID NOT NULL REFERENCES public.conversations(id) ON DELETE CASCADE,
  sender_id UUID NOT NULL,
  content TEXT NOT NULL,
  is_admin BOOLEAN NOT NULL DEFAULT false,
  is_read BOOLEAN NOT NULL DEFAULT false,
  created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now()
);

ALTER TABLE public.conversations ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.messages ENABLE ROW LEVEL SECURITY;

CREATE POLICY "Users can view own conversations" ON public.conversations
  FOR SELECT USING (auth.uid() = user_id);
CREATE POLICY "Admins can view all conversations" ON public.conversations
  FOR SELECT USING (has_role(auth.uid(), 'admin'::app_role));
CREATE POLICY "Users can insert own conversations" ON public.conversations
  FOR INSERT WITH CHECK (auth.uid() = user_id);
CREATE POLICY "Users can update own conversations" ON public.conversations
  FOR UPDATE USING (auth.uid() = user_id);
CREATE POLICY "Admins can update all conversations" ON public.conversations
  FOR UPDATE USING (has_role(auth.uid(), 'admin'::app_role));

CREATE POLICY "Users can view messages in own conversations" ON public.messages
  FOR SELECT USING (
    EXISTS (
      SELECT 1 FROM public.conversations
      WHERE conversations.id = messages.conversation_id
        AND conversations.user_id = auth.uid()
    )
  );
CREATE POLICY "Admins can view all messages" ON public.messages
  FOR SELECT USING (has_role(auth.uid(), 'admin'::app_role));
CREATE POLICY "Users can insert messages in own conversations" ON public.messages
  FOR INSERT WITH CHECK (
    EXISTS (
      SELECT 1 FROM public.conversations
      WHERE conversations.id = conversation_id
        AND conversations.user_id = auth.uid()
    )
  );
CREATE POLICY "Admins can insert messages in any conversation" ON public.messages
  FOR INSERT WITH CHECK (has_role(auth.uid(), 'admin'::app_role));
CREATE POLICY "Admins can update all messages" ON public.messages
  FOR UPDATE USING (has_role(auth.uid(), 'admin'::app_role));

ALTER PUBLICATION supabase_realtime ADD TABLE public.conversations;
ALTER PUBLICATION supabase_realtime ADD TABLE public.messages;

CREATE OR REPLACE FUNCTION public.update_conversation_on_message()
RETURNS TRIGGER
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public
AS $$
BEGIN
  UPDATE public.conversations
  SET
    updated_at = now(),
    last_message = NEW.content,
    unread_count = CASE
      WHEN NEW.is_admin = false THEN unread_count
      ELSE unread_count + 1
    END
  WHERE id = NEW.conversation_id;
  RETURN NEW;
END;
$$;

CREATE TRIGGER on_message_created
  AFTER INSERT ON public.messages
  FOR EACH ROW EXECUTE FUNCTION public.update_conversation_on_message();

-- 7. Notification accounts (Profile page; read by the server with the service role) ---------------------
CREATE TYPE notification_type AS ENUM ('gmail', 'telegram', 'sms');

CREATE TABLE public.notification_accounts (
  id UUID NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  user_id UUID NOT NULL,
  type notification_type NOT NULL,
  value TEXT NOT NULL,
  created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now()
);

ALTER TABLE public.notification_accounts ENABLE ROW LEVEL SECURITY;

CREATE POLICY "Users can view their own notification accounts" ON public.notification_accounts
  FOR SELECT USING (auth.uid() = user_id);
CREATE POLICY "Users can insert their own notification accounts" ON public.notification_accounts
  FOR INSERT WITH CHECK (auth.uid() = user_id);
CREATE POLICY "Users can update their own notification accounts" ON public.notification_accounts
  FOR UPDATE USING (auth.uid() = user_id) WITH CHECK (auth.uid() = user_id);   -- 20261223180000 (BUG-28)
CREATE POLICY "Users can delete their own notification accounts" ON public.notification_accounts
  FOR DELETE USING (auth.uid() = user_id);
CREATE POLICY "Admins can view all notification accounts" ON public.notification_accounts
  FOR SELECT USING (has_role(auth.uid(), 'admin'::app_role));
CREATE POLICY "Admins can delete all notification accounts" ON public.notification_accounts
  FOR DELETE USING (has_role(auth.uid(), 'admin'::app_role));

-- 8. Restricted zones (polygon_points normalized 0–1) ---------------------------------------------------
CREATE TABLE public.restricted_zones (
  id UUID NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  user_id UUID NOT NULL,
  camera_id UUID NOT NULL REFERENCES public.cameras(id) ON DELETE CASCADE,
  name TEXT NOT NULL,
  polygon_points JSONB NOT NULL,
  created_at TIMESTAMP WITH TIME ZONE DEFAULT now(),
  updated_at TIMESTAMP WITH TIME ZONE DEFAULT now(),
  original_image_width INTEGER,
  original_image_height INTEGER
);

ALTER TABLE public.restricted_zones ENABLE ROW LEVEL SECURITY;

CREATE POLICY "Users can view own restricted zones" ON public.restricted_zones
  FOR SELECT USING (auth.uid() = user_id);
CREATE POLICY "Users can insert own restricted zones" ON public.restricted_zones
  FOR INSERT WITH CHECK (auth.uid() = user_id);
CREATE POLICY "Users can update own restricted zones" ON public.restricted_zones
  FOR UPDATE USING (auth.uid() = user_id);
CREATE POLICY "Users can delete own restricted zones" ON public.restricted_zones
  FOR DELETE USING (auth.uid() = user_id);
CREATE POLICY "Admins can view all restricted zones" ON public.restricted_zones
  FOR SELECT USING (has_role(auth.uid(), 'admin'::app_role));
CREATE POLICY "Admins can delete all restricted zones" ON public.restricted_zones
  FOR DELETE USING (has_role(auth.uid(), 'admin'::app_role));

CREATE TRIGGER update_restricted_zones_updated_at
  BEFORE UPDATE ON public.restricted_zones
  FOR EACH ROW EXECUTE FUNCTION public.update_updated_at_column();

-- 9. Recordings index (P1-6, legacy_ws mode; written by the server only) --------------------------------
CREATE TABLE public.recordings (
  id UUID NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  camera_id UUID NOT NULL REFERENCES public.cameras(id) ON DELETE CASCADE,
  user_id UUID NOT NULL,
  started_at TIMESTAMP WITH TIME ZONE NOT NULL,
  ended_at TIMESTAMP WITH TIME ZONE,
  duration_ms INTEGER CHECK (duration_ms IS NULL OR duration_ms >= 0),
  path TEXT NOT NULL CHECK (path ~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}/record_[0-9]{6}\.mp4$'),
  size_bytes BIGINT CHECK (size_bytes IS NULL OR size_bytes >= 0),
  codec TEXT NOT NULL DEFAULT 'h264',
  created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
  UNIQUE (camera_id, path)
);

CREATE INDEX recordings_camera_started_idx ON public.recordings (camera_id, started_at);
CREATE INDEX recordings_user_idx ON public.recordings (user_id);

ALTER TABLE public.recordings ENABLE ROW LEVEL SECURITY;

CREATE POLICY "Users can view own recordings" ON public.recordings
  FOR SELECT USING (auth.uid() = user_id);
CREATE POLICY "Admins can view all recordings" ON public.recordings
  FOR SELECT USING (public.has_role(auth.uid(), 'admin'::app_role));

COMMENT ON TABLE public.recordings IS
  'Recorded mp4 segments (P1-6). Written by the CameraServer (service role); files live on the server disk.';
COMMENT ON COLUMN public.recordings.path IS
  'Relative to recordings/<camera_id>/: <YYYY-MM-DD>/record_HHMMSS.mp4 (server-local day).';

-- 10. Intrusion events (P1-7) + AI description / full-text search (P5-1); server writes only ---------------
CREATE TABLE public.events (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  camera_id UUID NOT NULL REFERENCES public.cameras(id) ON DELETE CASCADE,
  user_id UUID NOT NULL,
  type TEXT NOT NULL DEFAULT 'intrusion',
  zone_ids UUID[] NOT NULL DEFAULT '{}',
  zone_names TEXT[] NOT NULL DEFAULT '{}',
  identity_name TEXT,
  identity_score REAL,
  track_id INTEGER,
  started_at TIMESTAMP WITH TIME ZONE NOT NULL,
  -- Relative to the server's SAVED_IMAGES_PATH: <camera_id>/<YYYY-MM-DD>/HHMMSS_mmm_<event_id8>.jpg
  snapshot_path TEXT,
  -- {"gmail": {"status": "sent|partial|failed|skipped", "sent": n, "failed": n, "attempts": n, "error": "..."}, ...}
  notify_status JSONB NOT NULL DEFAULT '{}'::jsonb,
  created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
  ai_description JSONB,
  ai_search tsvector GENERATED ALWAYS AS (
    to_tsvector(
      'simple'::regconfig,
      coalesce(ai_description->>'clothing', '') || ' ' ||
      coalesce(ai_description->>'carrying', '') || ' ' ||
      coalesce(ai_description->>'action', '') || ' ' ||
      coalesce(ai_description->>'description', '')
    )
  ) STORED
);

CREATE INDEX events_camera_started_idx ON public.events (camera_id, started_at DESC);
CREATE INDEX events_user_started_idx ON public.events (user_id, started_at DESC);
CREATE INDEX events_ai_search_idx ON public.events USING GIN (ai_search);

ALTER TABLE public.events ENABLE ROW LEVEL SECURITY;

CREATE POLICY "Users can view own events" ON public.events
  FOR SELECT TO authenticated USING (auth.uid() = user_id);
CREATE POLICY "Users can delete own events" ON public.events
  FOR DELETE TO authenticated USING (auth.uid() = user_id);
CREATE POLICY "Admins can view all events" ON public.events
  FOR SELECT TO authenticated USING (public.has_role(auth.uid(), 'admin'));

COMMENT ON TABLE public.events IS 'Intrusion events written by CameraServer (P1-7). No INSERT/UPDATE policy: server only.';
COMMENT ON COLUMN public.events.ai_description IS
  'P5-1: {"person_visible", "clothing", "carrying", "action", "description", "model", "version", "described_at"}; NULL = not described (camera not opted in, budget, error).';

-- 11. Notification delivery log (P2-3, media_server mode; idempotency key = event, channel, recipient) ----
CREATE TABLE public.notification_log (
  id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  event_id UUID NOT NULL REFERENCES public.events(id) ON DELETE CASCADE,
  user_id UUID NOT NULL,
  channel TEXT NOT NULL,                 -- gmail | telegram | sms
  recipient TEXT NOT NULL,               -- notification_accounts.value at send time
  status TEXT NOT NULL CHECK (status IN ('sent', 'failed', 'skipped')),
  attempts INTEGER NOT NULL DEFAULT 0,   -- send attempts in the latest delivery
  error TEXT,
  created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
  updated_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
  CONSTRAINT notification_log_event_channel_recipient_key UNIQUE (event_id, channel, recipient)
);

CREATE INDEX notification_log_user_created_idx ON public.notification_log (user_id, created_at DESC);

CREATE OR REPLACE FUNCTION public.notification_log_touch_updated_at()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = public
AS $$
BEGIN
  NEW.updated_at = now();
  RETURN NEW;
END;
$$;

CREATE TRIGGER notification_log_touch_updated_at
  BEFORE UPDATE ON public.notification_log
  FOR EACH ROW EXECUTE FUNCTION public.notification_log_touch_updated_at();

ALTER TABLE public.notification_log ENABLE ROW LEVEL SECURITY;

CREATE POLICY "Users can view own notification log" ON public.notification_log
  FOR SELECT TO authenticated USING (auth.uid() = user_id);
CREATE POLICY "Admins can view all notification log" ON public.notification_log
  FOR SELECT TO authenticated USING (public.has_role(auth.uid(), 'admin'));

COMMENT ON TABLE public.notification_log IS 'Alert deliveries per (event, channel, recipient), written by the CameraServer event consumer (P2-3). No INSERT/UPDATE policy: server only.';

-- 12. Natural-language event search (P5-1): search RPC + Claude usage ledger, service role only ------------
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

CREATE TABLE public.ai_usage (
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

CREATE POLICY "Users can view own ai usage" ON public.ai_usage
  FOR SELECT TO authenticated USING (auth.uid() = user_id);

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

-- 13. Table privileges (RLS above decides which rows; the server's service role bypasses RLS) ------------
GRANT USAGE ON SCHEMA public TO anon, authenticated, service_role;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO authenticated;
GRANT ALL ON ALL TABLES IN SCHEMA public TO service_role;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO authenticated, service_role;

COMMIT;

-- =====================================================================================================
-- 99. After the script: make the first admin. Sign up once on the website, then run (with your e-mail):
--
--   INSERT INTO public.user_roles (user_id, role)
--   SELECT id, 'admin'::public.app_role FROM auth.users WHERE email = 'you@example.com'
--   ON CONFLICT (user_id, role) DO NOTHING;
--
-- Optional, not used by the current code: the Lovable storage buckets 'videos' and 'images'
-- (recordings and snapshots live on the CameraServer disk). Only if you need them:
--
--   INSERT INTO storage.buckets (id, name, public) VALUES ('videos', 'videos', false), ('images', 'images', false)
--   ON CONFLICT (id) DO NOTHING;
--   -- plus the storage.objects policies from ../migrations/20251017085858_*.sql
-- =====================================================================================================
