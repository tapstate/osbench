-- The role the demo's agents connect as. Not a superuser, so it cannot run shell commands
-- (COPY ... TO PROGRAM) or read server files (pg_read_file), which a superuser can do even in a
-- read-only session. Run once per database the direct arm reads, as the database owner:
--   psql -v ro_password="'...'" -d bank_cbs -f postgres-readonly.sql
-- Then set OSB_PG_DSN=postgresql://osbench_ro:...@127.0.0.1:55432/bank_cbs

DO $$
BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'osbench_ro') THEN
    CREATE ROLE osbench_ro LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION;
  END IF;
END $$;
ALTER ROLE osbench_ro PASSWORD :ro_password;
ALTER ROLE osbench_ro SET default_transaction_read_only = on;
ALTER ROLE osbench_ro SET statement_timeout = '20s';
ALTER ROLE osbench_ro CONNECTION LIMIT 16;

SELECT format('GRANT CONNECT ON DATABASE %I TO osbench_ro', current_database()) \gexec
GRANT USAGE ON SCHEMA public TO osbench_ro;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO osbench_ro;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO osbench_ro;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
