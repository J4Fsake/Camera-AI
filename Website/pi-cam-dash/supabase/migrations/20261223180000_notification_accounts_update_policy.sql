-- BUG-28: the Profile page edits a notification account with UPDATE, but notification_accounts had no
-- UPDATE policy. Under RLS such an UPDATE matches 0 rows without an error, so the page said "updated"
-- and nothing changed. Owners may now update their own rows (and cannot move a row to another user).
DROP POLICY IF EXISTS "Users can update their own notification accounts" ON public.notification_accounts;
CREATE POLICY "Users can update their own notification accounts"
ON public.notification_accounts
FOR UPDATE
USING (auth.uid() = user_id)
WITH CHECK (auth.uid() = user_id);
