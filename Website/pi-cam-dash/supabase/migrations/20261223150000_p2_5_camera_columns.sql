-- P2-5: make the schema match what the website and server already use.
--
-- 1. person_detection_enabled / face_recognition_enabled were added by hand (they exist in
--    src/integrations/supabase/types.ts and in the server's feature-flag routes) but never had a
--    migration. IF NOT EXISTS: a project that already has them is not changed.
-- 2. cameras.stream_url is no longer read by the website: the server's address is one global setting
--    (VITE_API_BASE_URL, docs/adr/0003-api-base-url.md) and cameras publish to MediaMTX / the WebSocket
--    with their device token. The column stays (old rows keep their value) but is optional, so the
--    "add camera" form does not have to send it.
ALTER TABLE public.cameras
  ADD COLUMN IF NOT EXISTS person_detection_enabled BOOLEAN DEFAULT false,
  ADD COLUMN IF NOT EXISTS face_recognition_enabled BOOLEAN DEFAULT false;

ALTER TABLE public.cameras ALTER COLUMN stream_url DROP NOT NULL;
ALTER TABLE public.cameras ALTER COLUMN stream_url SET DEFAULT '';

COMMENT ON COLUMN public.cameras.stream_url IS 'Deprecated (P2-5): unused. The API base URL is VITE_API_BASE_URL.';
