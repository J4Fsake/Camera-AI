-- Minimal stand-ins for what Supabase provides, so the P5-1 migration can run on a plain PostgreSQL.
CREATE ROLE anon NOLOGIN;
CREATE ROLE authenticated NOLOGIN;
CREATE ROLE service_role NOLOGIN BYPASSRLS;
CREATE SCHEMA auth;
CREATE FUNCTION auth.uid() RETURNS uuid LANGUAGE sql AS $$ SELECT NULL::uuid $$;
CREATE TYPE public.app_role AS ENUM ('admin', 'user');
CREATE FUNCTION public.has_role(_user_id uuid, _role public.app_role) RETURNS boolean LANGUAGE sql AS $$ SELECT false $$;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT ALL ON TABLES TO service_role;
CREATE TABLE public.cameras (id UUID PRIMARY KEY, user_id UUID NOT NULL, name TEXT NOT NULL);
GRANT USAGE ON SCHEMA public TO anon, authenticated, service_role;
