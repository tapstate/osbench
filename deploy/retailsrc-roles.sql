-- Read-only roles on retailsrc, the one Postgres copy of the retailer (docs/retail/DESIGN.md) that
-- Tapstate captures changes from and the change generator writes to. Modelled on banksrc-roles.sql.
-- The direct sources agent reads it too, so all agents see the same live rows; each of its six
-- systems connects as its own role, which reaches only its own schema, so the systems stay separate.
--
--   osb_oms, osb_pos, osb_inventory, osb_loyalty, osb_returns, osb_service   one schema each
--   osb_oracle   every schema: the live checker, which computes expected
--                answers at run time (never given to an agent)
--
-- Not superusers, so no COPY ... TO PROGRAM or pg_read_file. Run once, as the database owner:
--   psql -v ro_password="'...'" -v oracle_password="'...'" -d retailsrc -f retailsrc-roles.sql
-- Then set OSB_RETAILSRC_URL, OSB_RETAILSRC_PASSWORD and OSB_ORACLE_DSN (see osbench.env.example).
-- The six system roles share one password; they are separate for isolation, not for secrecy.

SELECT format('CREATE ROLE %I LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION', r)
FROM unnest(ARRAY['osb_oms', 'osb_pos', 'osb_inventory', 'osb_loyalty', 'osb_returns', 'osb_service',
                  'osb_oracle']) AS r
WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = r) \gexec

-- No role may create anything anywhere in retailsrc.
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
SELECT format('REVOKE ALL ON DATABASE %I FROM PUBLIC', current_database()) \gexec

SELECT format($f$
  ALTER ROLE %1$I PASSWORD %2$L;
  ALTER ROLE %1$I SET default_transaction_read_only = on;
  ALTER ROLE %1$I SET statement_timeout = '20s';
  ALTER ROLE %1$I SET search_path = %3$I;
  ALTER ROLE %1$I CONNECTION LIMIT 16;
  GRANT CONNECT ON DATABASE %4$I TO %1$I;
  GRANT USAGE ON SCHEMA %3$I TO %1$I;
  GRANT SELECT ON ALL TABLES IN SCHEMA %3$I TO %1$I;
  ALTER DEFAULT PRIVILEGES IN SCHEMA %3$I GRANT SELECT ON TABLES TO %1$I;
$f$, 'osb_' || s, :ro_password, s, current_database())
FROM unnest(ARRAY['oms', 'pos', 'inventory', 'loyalty', 'returns', 'service']) AS s \gexec

-- The live checker reads every system (the same role as on banksrc; OSB_ORACLE_DSN names the database).
ALTER ROLE osb_oracle PASSWORD :oracle_password;
ALTER ROLE osb_oracle SET default_transaction_read_only = on;
ALTER ROLE osb_oracle SET statement_timeout = '20s';
ALTER ROLE osb_oracle CONNECTION LIMIT 8;
SELECT format('GRANT CONNECT ON DATABASE %I TO osb_oracle', current_database()) \gexec
SELECT format('GRANT USAGE ON SCHEMA %1$I TO osb_oracle; GRANT SELECT ON ALL TABLES IN SCHEMA %1$I TO osb_oracle;', s)
FROM unnest(ARRAY['oms', 'pos', 'inventory', 'loyalty', 'returns', 'service']) AS s \gexec

-- Check: each system role sees exactly its own schema's tables.
SELECT r AS role, string_agg(DISTINCT t.table_schema, ',') AS readable_schemas
FROM unnest(ARRAY['osb_oms', 'osb_pos', 'osb_inventory', 'osb_loyalty', 'osb_returns', 'osb_service']) AS r
LEFT JOIN information_schema.tables t
  ON t.table_schema IN ('oms', 'pos', 'inventory', 'loyalty', 'returns', 'service')
 AND has_table_privilege(r, format('%I.%I', t.table_schema, t.table_name), 'SELECT')
GROUP BY r ORDER BY r;
