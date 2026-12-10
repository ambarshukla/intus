-- fact_invoice and CRM_NEGATIVE_INVOICE. Port of
-- warehouse/transform/90_fact_invoice.sql.
--
-- Postgres's NOT ILIKE '%credit%' becomes LOWER(...) NOT LIKE: the
-- warehouse's collation is binary, so LIKE is case-sensitive here.

CREATE OR ALTER PROCEDURE warehouse.usp_090_fact_invoice
    @run_id bigint
AS
BEGIN
    -- Rule CRM_NEGATIVE_INVOICE: error, flagged (negative and not a credit).
    INSERT INTO warehouse.dq_exception (
        run_id, dataset, rule_code, severity, disposition, target_key, detail, detected_at
    )
    SELECT
        @run_id, 'crm_invoice', 'CRM_NEGATIVE_INVOICE', 'error', 'flagged',
        invoice_id,
        CONCAT('amount_usd ', amount_usd, ' is negative with status ',
               COALESCE(NULLIF(status, ''), 'NULL')),
        SYSUTCDATETIME()
    FROM lh_intus.silver.crm_invoice
    WHERE amount_usd < 0
      AND LOWER(COALESCE(status, '')) NOT LIKE '%credit%';

    TRUNCATE TABLE warehouse.fact_invoice;

    INSERT INTO warehouse.fact_invoice (
        invoice_id, account_key, subscription_id, issue_date_key, due_date_key,
        paid_date_key, amount_usd, currency, status
    )
    SELECT
        source.invoice_id,
        COALESCE(account.account_key, -1),
        source.subscription_id,
        warehouse.to_date_key(source.issue_date),
        warehouse.to_date_key(source.due_date),
        warehouse.to_date_key(source.paid_date),
        source.amount_usd,
        NULLIF(source.currency, ''),
        NULLIF(source.status, '')
    FROM lh_intus.silver.crm_invoice AS source
    LEFT JOIN warehouse.dim_account AS account ON account.account_id = source.account_id;
END;
