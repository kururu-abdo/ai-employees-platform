-- Row-Level Security for the platform DB (Postgres only).
-- Defence in depth: the Store already scopes every query by tenant_id;
-- RLS makes a missing WHERE clause return nothing instead of leaking.
-- DRAFT. The app does not yet set app.tenant_id per transaction.
-- Isolate privileged operations before activation. No admin policy is defined here.
-- Apply as the table owner AFTER the app has created the schema:
--   psql "$DATABASE_URL" -f migrations/001_postgres_rls.sql

-- tenants: a tenant sees only its own row.
ALTER TABLE tenants ENABLE ROW LEVEL SECURITY;
ALTER TABLE tenants FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON tenants;
CREATE POLICY tenant_isolation ON tenants
  USING (id = current_setting('app.tenant_id', true))
  WITH CHECK (id = current_setting('app.tenant_id', true));

-- Every tenant-owned table: same shape, tenant_id column.
DO $$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY[
    'employees','connectors','audit_log','leads','messages','channels',
    'conversations','conversation_messages','processed_messages',
    'employee_tasks','employee_knowledge','web_links','web_policies','customer_requests','contracts','subscriptions','invoices']
  LOOP
    EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', t);
    EXECUTE format('DROP POLICY IF EXISTS tenant_isolation ON %I', t);
    EXECUTE format(
      'CREATE POLICY tenant_isolation ON %I '
      'USING (tenant_id = current_setting(''app.tenant_id'', true)) '
      'WITH CHECK (tenant_id = current_setting(''app.tenant_id'', true))', t);
  END LOOP;
END $$;

-- Notes:
-- * channels.phone_number_id / verify_token webhook lookups happen before
--   the tenant is known: run those through a narrow BYPASSRLS role or a
--   SECURITY DEFINER function exposing only (id, tenant_id, employee_id).
-- * processed_messages.tenant_id may be NULL for unknown numbers; those
--   rows are invisible to tenant policies, which is intended.
-- * Verify: SET app.tenant_id = '<tenant-a>'; SELECT count(*) FROM employees;
--   must equal tenant A's employees only.
