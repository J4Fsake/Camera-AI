-- P2-3: per-recipient delivery log of intrusion alerts (idempotent notifications).
-- Written only by the event consumer (python -m app.event_consumer) with the service-role key, right
-- after each delivery attempt. UNIQUE (event_id, channel, recipient) is the idempotency key: a row with
-- status = 'sent' means the alert of that event is never sent to that recipient again, however many
-- times the events stream entry is redelivered. events.id (primary key) = event_id is the idempotency
-- key of the event row itself (the consumer inserts with ON CONFLICT (id) DO NOTHING).
-- Requires 20261223130000_p1_7_events.sql.
CREATE TABLE IF NOT EXISTS public.notification_log (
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

CREATE INDEX IF NOT EXISTS notification_log_user_created_idx ON public.notification_log (user_id, created_at DESC);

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

DROP TRIGGER IF EXISTS notification_log_touch_updated_at ON public.notification_log;
CREATE TRIGGER notification_log_touch_updated_at
BEFORE UPDATE ON public.notification_log
FOR EACH ROW EXECUTE FUNCTION public.notification_log_touch_updated_at();

ALTER TABLE public.notification_log ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS "Users can view own notification log" ON public.notification_log;
CREATE POLICY "Users can view own notification log"
ON public.notification_log
FOR SELECT
TO authenticated
USING (auth.uid() = user_id);

DROP POLICY IF EXISTS "Admins can view all notification log" ON public.notification_log;
CREATE POLICY "Admins can view all notification log"
ON public.notification_log
FOR SELECT
TO authenticated
USING (public.has_role(auth.uid(), 'admin'));

COMMENT ON TABLE public.notification_log IS 'Alert deliveries per (event, channel, recipient), written by the CameraServer event consumer (P2-3). No INSERT/UPDATE policy: server only.';
