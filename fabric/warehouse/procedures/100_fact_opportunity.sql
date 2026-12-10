-- fact_opportunity, CRM_ORPHAN_OPPORTUNITY and CRM_CLOSED_BEFORE_CREATED.
-- Port of warehouse/transform/100_fact_opportunity.sql.

CREATE OR ALTER PROCEDURE warehouse.usp_100_fact_opportunity
    @run_id bigint
AS
BEGIN
    -- Rule CRM_ORPHAN_OPPORTUNITY: error, rejected (the inner join below
    -- enforces what this records).
    INSERT INTO warehouse.dq_exception (
        run_id, dataset, rule_code, severity, disposition, target_key, detail, detected_at
    )
    SELECT
        @run_id, 'crm_opportunity', 'CRM_ORPHAN_OPPORTUNITY', 'error', 'rejected',
        source.opportunity_id,
        CONCAT('account_id ', source.account_id, ' is not in the account extract'),
        SYSUTCDATETIME()
    FROM lh_intus.silver.crm_opportunity AS source
    WHERE NOT EXISTS (
        SELECT 1 FROM warehouse.dim_account AS account
        WHERE account.account_id = source.account_id
    );

    -- Rule CRM_CLOSED_BEFORE_CREATED: error, flagged.
    INSERT INTO warehouse.dq_exception (
        run_id, dataset, rule_code, severity, disposition, target_key, detail, detected_at
    )
    SELECT
        @run_id, 'crm_opportunity', 'CRM_CLOSED_BEFORE_CREATED', 'error', 'flagged',
        opportunity_id,
        CONCAT('close_date ', CONVERT(char(10), close_date, 23), ' precedes created_date ',
               CONVERT(char(10), created_date, 23)),
        SYSUTCDATETIME()
    FROM lh_intus.silver.crm_opportunity
    WHERE close_date IS NOT NULL AND close_date < created_date;

    TRUNCATE TABLE warehouse.fact_opportunity;

    INSERT INTO warehouse.fact_opportunity (
        opportunity_id, account_key, owner_employee_key, product_key,
        created_date_key, close_date_key, opportunity_type, stage, amount_usd,
        probability_pct, is_won
    )
    SELECT
        source.opportunity_id,
        account.account_key,
        COALESCE(owner_as_of.employee_key, owner_latest.employee_key, -1),
        COALESCE(product.product_key, -1),
        warehouse.to_date_key(source.created_date),
        warehouse.to_date_key(source.close_date),
        NULLIF(source.opportunity_type, ''),
        NULLIF(source.stage, ''),
        source.amount_usd,
        source.probability_pct,
        source.is_won
    FROM lh_intus.silver.crm_opportunity AS source
    JOIN warehouse.dim_account AS account ON account.account_id = source.account_id
    LEFT JOIN warehouse.dim_product AS product ON product.product_code = source.product_code
    LEFT JOIN warehouse.dim_employee AS owner_as_of
           ON owner_as_of.employee_id = source.owner_employee_id
          AND source.created_date >= owner_as_of.valid_from
          AND (owner_as_of.valid_to IS NULL OR source.created_date < owner_as_of.valid_to)
    LEFT JOIN warehouse.dim_employee AS owner_latest
           ON owner_latest.employee_id = source.owner_employee_id
          AND owner_latest.is_current = 1;
END;
