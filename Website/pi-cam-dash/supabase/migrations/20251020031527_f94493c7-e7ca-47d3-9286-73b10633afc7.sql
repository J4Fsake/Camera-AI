-- Add INSERT policy for admins to create cameras for any user
CREATE POLICY "Admins can insert cameras for any user"
ON public.cameras
FOR INSERT
TO authenticated
WITH CHECK (has_role(auth.uid(), 'admin'::app_role));