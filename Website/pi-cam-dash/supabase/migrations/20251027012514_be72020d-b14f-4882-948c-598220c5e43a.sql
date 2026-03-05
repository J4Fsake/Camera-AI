-- Create restricted zones table to store polygon coordinates
CREATE TABLE public.restricted_zones (
  id UUID NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  user_id UUID NOT NULL,
  camera_id UUID NOT NULL,
  name TEXT NOT NULL,
  polygon_points JSONB NOT NULL,
  created_at TIMESTAMP WITH TIME ZONE DEFAULT now(),
  updated_at TIMESTAMP WITH TIME ZONE DEFAULT now()
);

-- Enable RLS
ALTER TABLE public.restricted_zones ENABLE ROW LEVEL SECURITY;

-- Users can view their own restricted zones
CREATE POLICY "Users can view own restricted zones"
ON public.restricted_zones
FOR SELECT
USING (auth.uid() = user_id);

-- Users can insert their own restricted zones
CREATE POLICY "Users can insert own restricted zones"
ON public.restricted_zones
FOR INSERT
WITH CHECK (auth.uid() = user_id);

-- Users can update their own restricted zones
CREATE POLICY "Users can update own restricted zones"
ON public.restricted_zones
FOR UPDATE
USING (auth.uid() = user_id);

-- Users can delete their own restricted zones
CREATE POLICY "Users can delete own restricted zones"
ON public.restricted_zones
FOR DELETE
USING (auth.uid() = user_id);

-- Admins can view all restricted zones
CREATE POLICY "Admins can view all restricted zones"
ON public.restricted_zones
FOR SELECT
USING (has_role(auth.uid(), 'admin'::app_role));

-- Admins can delete all restricted zones
CREATE POLICY "Admins can delete all restricted zones"
ON public.restricted_zones
FOR DELETE
USING (has_role(auth.uid(), 'admin'::app_role));

-- Add foreign key to cameras
ALTER TABLE public.restricted_zones
ADD CONSTRAINT restricted_zones_camera_id_fkey
FOREIGN KEY (camera_id) REFERENCES public.cameras(id) ON DELETE CASCADE;

-- Add trigger for updated_at
CREATE TRIGGER update_restricted_zones_updated_at
BEFORE UPDATE ON public.restricted_zones
FOR EACH ROW
EXECUTE FUNCTION public.update_updated_at_column();