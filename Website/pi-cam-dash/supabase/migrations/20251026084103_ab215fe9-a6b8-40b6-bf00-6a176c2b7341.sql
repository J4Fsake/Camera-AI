-- Create enum for notification types
CREATE TYPE notification_type AS ENUM ('gmail', 'telegram', 'sms');

-- Create notification_accounts table
CREATE TABLE public.notification_accounts (
  id UUID NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  user_id UUID NOT NULL,
  type notification_type NOT NULL,
  value TEXT NOT NULL,
  created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now()
);

-- Enable RLS
ALTER TABLE public.notification_accounts ENABLE ROW LEVEL SECURITY;

-- RLS Policies
CREATE POLICY "Users can view their own notification accounts"
ON public.notification_accounts
FOR SELECT
USING (auth.uid() = user_id);

CREATE POLICY "Users can insert their own notification accounts"
ON public.notification_accounts
FOR INSERT
WITH CHECK (auth.uid() = user_id);

CREATE POLICY "Users can delete their own notification accounts"
ON public.notification_accounts
FOR DELETE
USING (auth.uid() = user_id);

CREATE POLICY "Admins can view all notification accounts"
ON public.notification_accounts
FOR SELECT
USING (has_role(auth.uid(), 'admin'::app_role));

CREATE POLICY "Admins can delete all notification accounts"
ON public.notification_accounts
FOR DELETE
USING (has_role(auth.uid(), 'admin'::app_role));