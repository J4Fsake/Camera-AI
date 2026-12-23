-- P0-4: per-camera device token for the camera -> server WebSocket.
-- The server generates a random 32-byte token (POST /cameras/{id}/device-token), shows it to the owner
-- once, and stores only its SHA-256 hex here. The server reads/writes it with the service-role key.
ALTER TABLE public.cameras
  ADD COLUMN IF NOT EXISTS device_token_hash TEXT,
  ADD COLUMN IF NOT EXISTS device_token_created_at TIMESTAMP WITH TIME ZONE;

ALTER TABLE public.cameras
  DROP CONSTRAINT IF EXISTS cameras_device_token_hash_format;
ALTER TABLE public.cameras
  ADD CONSTRAINT cameras_device_token_hash_format
  CHECK (device_token_hash IS NULL OR device_token_hash ~ '^[0-9a-f]{64}$');

COMMENT ON COLUMN public.cameras.device_token_hash IS
  'SHA-256 (hex) of the camera device token. Plaintext is never stored. Set via the CameraServer API.';
COMMENT ON COLUMN public.cameras.device_token_created_at IS
  'When the current device token was created/rotated.';
