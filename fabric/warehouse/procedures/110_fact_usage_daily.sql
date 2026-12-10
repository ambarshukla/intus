-- fact_usage_daily, the largest fact (about a million rows at full scale),
-- and its three rules. Port of warehouse/transform/110_fact_usage_daily.sql.
-- DISTINCT ON becomes ROW_NUMBER() with the same tie-break ordering.

CREATE OR ALTER PROCEDURE warehouse.usp_110_fact_usage_daily
    @run_id bigint
AS
BEGIN
    SELECT
        usage_date, account_id, product_code, active_users, sessions, api_calls,
        storage_gb, avg_latency_ms, error_count,
        CONCAT(CONVERT(char(10), usage_date, 23), '|', account_id, '|', product_code) AS grain_key
    INTO #usage_source
    FROM lh_intus.silver.usage_daily;

    -- Rule USAGE_DUPLICATE_EVENT: error, rejected (surplus copies only).
    INSERT INTO warehouse.dq_exception (
        run_id, dataset, rule_code, severity, disposition, target_key, detail, detected_at
    )
    SELECT
        @run_id, 'usage_daily', 'USAGE_DUPLICATE_EVENT', 'error', 'rejected',
        grain_key,
        CONCAT('grain repeated ', COUNT(*), ' times in the extract; kept 1, rejected ',
               COUNT(*) - 1),
        SYSUTCDATETIME()
    FROM #usage_source
    GROUP BY grain_key
    HAVING COUNT(*) > 1;

    -- Rule USAGE_UNKNOWN_ACCOUNT: error, rejected.
    INSERT INTO warehouse.dq_exception (
        run_id, dataset, rule_code, severity, disposition, target_key, detail, detected_at
    )
    SELECT
        @run_id, 'usage_daily', 'USAGE_UNKNOWN_ACCOUNT', 'error', 'rejected',
        source.grain_key,
        CONCAT('account_id ', source.account_id, ' is not in the account extract'),
        SYSUTCDATETIME()
    FROM (SELECT DISTINCT grain_key, account_id FROM #usage_source) AS source
    WHERE NOT EXISTS (
        SELECT 1 FROM warehouse.dim_account AS account
        WHERE account.account_id = source.account_id
    );

    -- Rule USAGE_NEGATIVE_SESSIONS: error, flagged (loaded as-is).
    INSERT INTO warehouse.dq_exception (
        run_id, dataset, rule_code, severity, disposition, target_key, detail, detected_at
    )
    SELECT
        @run_id, 'usage_daily', 'USAGE_NEGATIVE_SESSIONS', 'error', 'flagged',
        grain_key,
        CONCAT('sessions ', sessions, ' is negative'),
        SYSUTCDATETIME()
    FROM #usage_source
    WHERE sessions < 0;

    TRUNCATE TABLE warehouse.fact_usage_daily;

    INSERT INTO warehouse.fact_usage_daily (
        date_key, account_key, product_key, active_users, sessions, api_calls,
        storage_gb, avg_latency_ms, error_count
    )
    SELECT
        warehouse.to_date_key(source.usage_date),
        account.account_key,
        COALESCE(product.product_key, -1),
        source.active_users,
        source.sessions,
        source.api_calls,
        source.storage_gb,
        source.avg_latency_ms,
        source.error_count
    FROM (
        SELECT
            *,
            ROW_NUMBER() OVER (
                PARTITION BY usage_date, account_id, product_code
                ORDER BY active_users, sessions
            ) AS copy_number
        FROM #usage_source
    ) AS source
    -- Inner join: USAGE_UNKNOWN_ACCOUNT rows are excluded here.
    JOIN warehouse.dim_account AS account ON account.account_id = source.account_id
    LEFT JOIN warehouse.dim_product AS product ON product.product_code = source.product_code
    WHERE source.copy_number = 1;
END;
