-- P1-6: index of recorded video segments (one row per mp4 file on the CameraServer's disk).
-- The CameraServer writes rows with the service-role key (bypasses RLS): insert when a segment
-- opens, update ended_at/duration_ms/size_bytes when it closes. Rows with ended_at NULL are being
-- recorded (or the server crashed mid-segment) and are not listed by the API.
-- path is relative to the camera's recordings folder: '<YYYY-MM-DD>/record_HHMMSS.mp4'
-- (the day folder is the server's local date; started_at/ended_at are absolute timestamps).
CREATE TABLE IF NOT EXISTS public.recordings (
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

CREATE INDEX IF NOT EXISTS recordings_camera_started_idx
  ON public.recordings (camera_id, started_at);
CREATE INDEX IF NOT EXISTS recordings_user_idx
  ON public.recordings (user_id);

ALTER TABLE public.recordings ENABLE ROW LEVEL SECURITY;

-- Owners read their own segments; writes only come from the server (service role).
DROP POLICY IF EXISTS "Users can view own recordings" ON public.recordings;
CREATE POLICY "Users can view own recordings"
ON public.recordings
FOR SELECT
USING (auth.uid() = user_id);

DROP POLICY IF EXISTS "Admins can view all recordings" ON public.recordings;
CREATE POLICY "Admins can view all recordings"
ON public.recordings
FOR SELECT
USING (public.has_role(auth.uid(), 'admin'::app_role));

COMMENT ON TABLE public.recordings IS
  'Recorded mp4 segments (P1-6). Written by the CameraServer (service role); files live on the server disk.';
COMMENT ON COLUMN public.recordings.path IS
  'Relative to recordings/<camera_id>/: <YYYY-MM-DD>/record_HHMMSS.mp4 (server-local day).';
