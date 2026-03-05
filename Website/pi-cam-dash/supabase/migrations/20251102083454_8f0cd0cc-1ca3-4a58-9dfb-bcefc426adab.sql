-- Add password column to cameras table
ALTER TABLE public.cameras 
ADD COLUMN password TEXT;