-- Existing-database migration for ticket query and claim support.
-- Safe to rerun on MariaDB: the new column and index use IF NOT EXISTS.

ALTER TABLE tickets
    MODIFY COLUMN status VARCHAR(20) NOT NULL DEFAULT 'pending';

ALTER TABLE tickets
    ADD COLUMN IF NOT EXISTS assigned_to VARCHAR(50) NULL;

ALTER TABLE tickets
    ADD INDEX IF NOT EXISTS idx_tickets_status_routing (status, routing_decision);

CREATE TABLE IF NOT EXISTS ticket_operation_logs (
    id              INT AUTO_INCREMENT PRIMARY KEY,
    ticket_id       VARCHAR(30) NOT NULL,
    operator_id     VARCHAR(50) NOT NULL,
    operator_role   VARCHAR(30) NOT NULL,
    action          VARCHAR(30) NOT NULL,
    old_status      VARCHAR(20) NOT NULL,
    new_status      VARCHAR(20) NOT NULL,
    created_at      DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
);
