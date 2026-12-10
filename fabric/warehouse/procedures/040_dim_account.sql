-- dim_account: type 1, plus CRM_DUPLICATE_ACCOUNT. Port of
-- warehouse/transform/40_dim_account.sql.
--
-- Postgres's DISTINCT ON (account_id) ... ORDER BY account_id, account_name,
-- created_date becomes ROW_NUMBER() over the same ordering, keeping row 1:
-- the same deterministic tie-break, stated the same way. Its separate DELETE
-- of accounts the extract no longer carries folds into the MERGE.

CREATE OR ALTER PROCEDURE warehouse.usp_040_dim_account
    @run_id bigint
AS
BEGIN
    SELECT
        account_id,
        NULLIF(account_name, '')       AS account_name,
        NULLIF(region, '')             AS region,
        NULLIF(segment, '')            AS segment,
        NULLIF(industry, '')           AS industry,
        created_date,
        NULLIF(owner_employee_id, '')  AS owner_employee_id,
        NULLIF(status, '')             AS status,
        churn_date
    INTO #account_source
    FROM lh_intus.silver.crm_account;

    -- Rule CRM_DUPLICATE_ACCOUNT: error, rejected (surplus copies only).
    INSERT INTO warehouse.dq_exception (
        run_id, dataset, rule_code, severity, disposition, target_key, detail, detected_at
    )
    SELECT
        @run_id, 'crm_account', 'CRM_DUPLICATE_ACCOUNT', 'error', 'rejected',
        account_id,
        CONCAT('account appears ', COUNT(*), ' times in the extract; kept 1, rejected ',
               COUNT(*) - 1),
        SYSUTCDATETIME()
    FROM #account_source
    GROUP BY account_id
    HAVING COUNT(*) > 1;

    SELECT
        account_id, account_name, region, segment, industry, created_date,
        owner_employee_id, status, churn_date,
        -- Derived from the date rather than trusting `status`.
        CAST(CASE WHEN churn_date IS NULL THEN 1 ELSE 0 END AS bit) AS is_active
    INTO #account_final
    FROM (
        SELECT
            *,
            ROW_NUMBER() OVER (
                PARTITION BY account_id ORDER BY account_name, created_date
            ) AS copy_number
        FROM #account_source
    ) AS numbered
    WHERE copy_number = 1;

    MERGE INTO warehouse.dim_account AS target
    USING #account_final AS source
       ON target.account_id = source.account_id

    WHEN MATCHED AND (
            target.account_name      IS DISTINCT FROM source.account_name
         OR target.region            IS DISTINCT FROM source.region
         OR target.segment           IS DISTINCT FROM source.segment
         OR target.industry          IS DISTINCT FROM source.industry
         OR target.created_date      IS DISTINCT FROM source.created_date
         OR target.owner_employee_id IS DISTINCT FROM source.owner_employee_id
         OR target.status            IS DISTINCT FROM source.status
         OR target.churn_date        IS DISTINCT FROM source.churn_date
         OR target.is_active         IS DISTINCT FROM source.is_active
    )
        THEN UPDATE SET
            account_name      = source.account_name,
            region            = source.region,
            segment           = source.segment,
            industry          = source.industry,
            created_date      = source.created_date,
            owner_employee_id = source.owner_employee_id,
            status            = source.status,
            churn_date        = source.churn_date,
            is_active         = source.is_active

    WHEN NOT MATCHED BY TARGET THEN
        INSERT (
            account_id, account_name, region, segment, industry, created_date,
            owner_employee_id, status, churn_date, is_active
        )
        VALUES (
            source.account_id, source.account_name, source.region, source.segment,
            source.industry, source.created_date, source.owner_employee_id,
            source.status, source.churn_date, source.is_active
        )

    -- The unknown member (-1) has no counterpart in any extract.
    WHEN NOT MATCHED BY SOURCE AND target.account_key <> -1 THEN
        DELETE;
END;
