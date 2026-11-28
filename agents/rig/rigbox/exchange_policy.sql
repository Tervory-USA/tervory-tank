DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_class WHERE relnamespace=to_regnamespace('tank') AND relname='command_threads' AND relrowsecurity) THEN
        RETURN;
    END IF;
    IF EXISTS (SELECT FROM pg_class WHERE oid=to_regclass('agent_rig.catalogue_exchange') AND relrowsecurity AND relforcerowsecurity) THEN
        RETURN;
    END IF;
    CREATE TABLE IF NOT EXISTS agent_rig.catalogue_exchange (
        tenant_id uuid NOT NULL, import_id uuid NOT NULL, row_number bigint NOT NULL, sku text NOT NULL,
        digest text NOT NULL, before_value jsonb NOT NULL, after_value jsonb NOT NULL, undone boolean NOT NULL DEFAULT false,
        PRIMARY KEY (tenant_id,import_id,row_number)
    );
    ALTER TABLE agent_rig.catalogue_exchange ENABLE ROW LEVEL SECURITY;
    ALTER TABLE agent_rig.catalogue_exchange FORCE ROW LEVEL SECURITY;
    IF NOT EXISTS (SELECT FROM pg_policies WHERE schemaname='agent_rig' AND tablename='catalogue_exchange' AND policyname='tenant_access') THEN
        CREATE POLICY tenant_access ON agent_rig.catalogue_exchange
          USING (tenant_id=NULLIF(current_setting('app.tenant_id',true),'')::uuid)
          WITH CHECK (tenant_id=NULLIF(current_setting('app.tenant_id',true),'')::uuid);
    END IF;
END
$$;
