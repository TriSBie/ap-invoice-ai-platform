-- 012_erp_outbox_notify.sql
-- Wake ERP outbox workers immediately when a row becomes dispatchable instead of
-- waiting for their next poll cycle. pg_notify is transactional: the notification
-- is delivered only when the inserting/updating transaction commits (and is lost
-- on rollback), so a missed notification (e.g. listener disconnect) still ends in
-- a dispatch on the worker's poll-fallback timeout.

CREATE OR REPLACE FUNCTION erp_outbox_notify_pending()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    PERFORM pg_notify('erp_outbox_pending', NEW.id::text);
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_erp_outbox_notify_pending ON erp_outbox;
CREATE TRIGGER trg_erp_outbox_notify_pending
    AFTER INSERT OR UPDATE OF status ON erp_outbox
    FOR EACH ROW
    WHEN (NEW.status = 'PENDING')
    EXECUTE FUNCTION erp_outbox_notify_pending();

INSERT INTO schema_migrations (version)
VALUES ('012_erp_outbox_notify')
ON CONFLICT (version) DO NOTHING;
