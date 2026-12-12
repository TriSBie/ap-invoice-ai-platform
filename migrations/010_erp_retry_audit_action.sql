ALTER TABLE approval_logs DROP CONSTRAINT IF EXISTS chk_approval_action;
ALTER TABLE approval_logs ADD CONSTRAINT chk_approval_action
    CHECK (action IN ('SUBMITTED', 'APPROVED', 'REJECTED', 'POSTED_TO_ERP', 'ERP_OUTBOX_RETRIED'));
