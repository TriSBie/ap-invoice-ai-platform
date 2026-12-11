-- 008_approval_logs_immutable.sql
-- Enforce the append-only contract of approval_logs at the database layer.
--
-- 001 documented approval_logs as immutable but nothing stopped UPDATE/DELETE/TRUNCATE, so
-- audit history could be rewritten silently. These triggers reject them with SQLSTATE 23001
-- (restrict_violation):
--   * UPDATE is always rejected: audit history is never rewritten.
--   * DELETE and TRUNCATE are rejected unless the current transaction opted in with
--       SET LOCAL finance_ai_lab.allow_audit_purge = 'on';
--     reserved for test cleanup and a future, explicitly approved retention/purge job.
--     Application code (src/) must NEVER set this flag.
--
-- Scope: this guards against accidental or buggy writes from the app role. It is not a
-- control against a DBA/superuser (who can drop the trigger; the lab role is a superuser).
-- In production the app role should additionally be granted only SELECT/INSERT on
-- approval_logs (no UPDATE/DELETE/TRUNCATE).

CREATE OR REPLACE FUNCTION approval_logs_reject_mutation()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    IF TG_OP IN ('DELETE', 'TRUNCATE')
       AND COALESCE(current_setting('finance_ai_lab.allow_audit_purge', true), '') = 'on' THEN
        IF TG_OP = 'DELETE' THEN
            RETURN OLD;
        END IF;
        RETURN NULL;
    END IF;

    RAISE EXCEPTION 'approval_logs is append-only: % is not allowed', TG_OP
        USING ERRCODE = 'restrict_violation',
              HINT = 'Audit rows are immutable; record a new approval_logs row instead.';
END;
$$;

DROP TRIGGER IF EXISTS trg_approval_logs_no_update_delete ON approval_logs;
CREATE TRIGGER trg_approval_logs_no_update_delete
    BEFORE UPDATE OR DELETE ON approval_logs
    FOR EACH ROW EXECUTE FUNCTION approval_logs_reject_mutation();

DROP TRIGGER IF EXISTS trg_approval_logs_no_truncate ON approval_logs;
CREATE TRIGGER trg_approval_logs_no_truncate
    BEFORE TRUNCATE ON approval_logs
    FOR EACH STATEMENT EXECUTE FUNCTION approval_logs_reject_mutation();

INSERT INTO schema_migrations (version)
VALUES ('008_approval_logs_immutable')
ON CONFLICT (version) DO NOTHING;
