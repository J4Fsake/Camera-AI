-- P1-7: intrusion event history.
-- Written only by CameraServer with the service-role key (bypasses RLS): one row per event, inserted
-- BEFORE the notifications are sent, then notify_status is updated with the delivery result.
-- Users read (and may delete) the events of their own cameras; admins can read all.
CREATE TABLE IF NOT EXISTS public.events (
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
  created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS events_camera_started_idx ON public.events (camera_id, started_at DESC);
CREATE INDEX IF NOT EXISTS events_user_started_idx ON public.events (user_id, started_at DESC);

ALTER TABLE public.events ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS "Users can view own events" ON public.events;
CREATE POLICY "Users can view own events"
ON public.events
FOR SELECT
TO authenticated
USING (auth.uid() = user_id);

DROP POLICY IF EXISTS "Users can delete own events" ON public.events;
CREATE POLICY "Users can delete own events"
ON public.events
FOR DELETE
TO authenticated
USING (auth.uid() = user_id);

DROP POLICY IF EXISTS "Admins can view all events" ON public.events;
CREATE POLICY "Admins can view all events"
ON public.events
FOR SELECT
TO authenticated
USING (public.has_role(auth.uid(), 'admin'));

COMMENT ON TABLE public.events IS 'Intrusion events written by CameraServer (P1-7). No INSERT/UPDATE policy: server only.';
