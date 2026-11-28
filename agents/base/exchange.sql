DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_class WHERE relnamespace=to_regnamespace('tank') AND relname='command_threads' AND relrowsecurity) THEN
        RETURN;
    END IF;
    IF EXISTS (SELECT FROM pg_class WHERE oid=to_regclass('agent_base.record_exchange') AND relrowsecurity AND relforcerowsecurity) THEN
        RETURN;
    END IF;
    CREATE TABLE IF NOT EXISTS agent_base.record_exchange (
        tenant_id uuid NOT NULL, import_id uuid NOT NULL, row_number bigint NOT NULL,
        record_id uuid NOT NULL, digest text NOT NULL, before_value text,
        after_value text NOT NULL, undone boolean NOT NULL DEFAULT false,
        PRIMARY KEY(tenant_id,import_id,row_number)
    );
    ALTER TABLE agent_base.record_exchange ENABLE ROW LEVEL SECURITY;
    ALTER TABLE agent_base.record_exchange FORCE ROW LEVEL SECURITY;
    IF NOT EXISTS (SELECT FROM pg_policies WHERE schemaname='agent_base' AND tablename='record_exchange' AND policyname='tenant_access') THEN
        CREATE POLICY tenant_access ON agent_base.record_exchange
          USING (tenant_id=NULLIF(current_setting('app.tenant_id',true),'')::uuid)
          WITH CHECK (tenant_id=NULLIF(current_setting('app.tenant_id',true),'')::uuid);
    END IF;
END
$$;
