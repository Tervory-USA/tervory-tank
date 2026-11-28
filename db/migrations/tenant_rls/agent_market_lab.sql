-- OPT-IN ONLY. Never included by service startup or schema.sql.
-- Apply as the migration owner after the room schema is initialized.
BEGIN;
DO $rls$
DECLARE
    target record;
    policy_name text;
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_namespace WHERE nspname = 'agent_market_lab') THEN
        RAISE EXCEPTION 'Required schema agent_market_lab does not exist';
    END IF;
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'agent_market_lab_admin') THEN
        CREATE ROLE agent_market_lab_admin LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
    END IF;
    GRANT USAGE ON SCHEMA agent_market_lab TO agent_market_lab_admin;
    GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA agent_market_lab TO agent_market_lab_admin;
    GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA agent_market_lab TO agent_market_lab_admin;
    -- Existing room initialization also runs DDL on room-owned tables.
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'agent_market_lab') THEN
        GRANT agent_market_lab TO agent_market_lab_admin;
    END IF;
    FOR target IN
        SELECT c.oid, c.relname, a.atttypid
        FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace
        JOIN pg_attribute a ON a.attrelid = c.oid
        WHERE n.nspname = 'agent_market_lab' AND c.relkind IN ('r', 'p')
          AND a.attname = 'tenant_id' AND NOT a.attisdropped
    LOOP
        IF target.atttypid <> 'uuid'::regtype THEN
            RAISE EXCEPTION 'Unsupported tenant_id type on agent_market_lab.%', target.relname;
        END IF;
        EXECUTE format('ALTER TABLE %I.%I ENABLE ROW LEVEL SECURITY', 'agent_market_lab', target.relname);
        EXECUTE format('ALTER TABLE %I.%I FORCE ROW LEVEL SECURITY', 'agent_market_lab', target.relname);
        -- Restrictive boundary prevents another permissive policy widening access.
        FOREACH policy_name IN ARRAY ARRAY['tenant_access', 'tenant_boundary'] LOOP
            IF NOT EXISTS (SELECT 1 FROM pg_policy WHERE polrelid = target.oid AND polname = policy_name) THEN
                EXECUTE format($policy$CREATE POLICY %I ON %I.%I AS %s FOR ALL TO PUBLIC
                    USING (current_user = 'agent_market_lab_admin' OR tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid)
                    WITH CHECK (current_user = 'agent_market_lab_admin' OR tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid)$policy$,
                    policy_name, 'agent_market_lab', target.relname,
                    CASE WHEN policy_name = 'tenant_boundary' THEN 'RESTRICTIVE' ELSE 'PERMISSIVE' END);
            ELSE
                EXECUTE format($policy$ALTER POLICY %I ON %I.%I
                    USING (current_user = 'agent_market_lab_admin' OR tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid)
                    WITH CHECK (current_user = 'agent_market_lab_admin' OR tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid)$policy$,
                    policy_name, 'agent_market_lab', target.relname);
            END IF;
        END LOOP;
    END LOOP;
END
$rls$;
COMMIT;
