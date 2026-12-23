-- P0-4: remove the old "camera password" live-view flow (SEC-5).
-- The browser used to write an unsalted SHA-256 of a random password here and send the plaintext to
-- the server. Live view now uses a short-lived HMAC stream token from POST /cameras/{id}/stream-token.
-- Apply AFTER the new website is deployed (the old one still writes this column).
ALTER TABLE public.cameras DROP COLUMN IF EXISTS password;
