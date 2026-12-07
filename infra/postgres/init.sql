-- Runs once, when the development database volume is first created.
--
-- reachloop      owns the schema and runs migrations (superuser in development only).
-- reachloop_app  is the role the API connects as. It is not a superuser and cannot
--                bypass row-level security, so every query is confined to one workspace.

CREATE ROLE reachloop_app LOGIN PASSWORD 'reachloop_app' NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE;

CREATE DATABASE reachloop_test OWNER reachloop;
