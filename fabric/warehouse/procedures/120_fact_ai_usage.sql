-- fact_ai_usage, AI_COST_MISMATCH and AI_UNKNOWN_MODEL. Port of
-- warehouse/transform/120_fact_ai_usage.sql.
--
-- The rate card is a deliberate second copy of intus_gen.domains.ai_usage's
-- MODELS (D-010); fabric/tests/test_warehouse_sql.py checks it against the
-- generator, as warehouse/tests does for the Postgres copy.

CREATE OR ALTER PROCEDURE warehouse.usp_120_fact_ai_usage
    @run_id bigint
AS
BEGIN
    -- Rule AI_COST_MISMATCH: error, flagged (more than 10% off the rate card).
    INSERT INTO warehouse.dq_exception (
        run_id, dataset, rule_code, severity, disposition, target_key, detail, detected_at
    )
    SELECT
        @run_id, 'ai_usage_event', 'AI_COST_MISMATCH', 'error', 'flagged',
        source.event_id,
        CONCAT('cost_usd ', source.cost_usd, ' does not reconcile to ',
               ROUND(expected.cost_usd, 6), ' from token counts at the known rate'),
        SYSUTCDATETIME()
    FROM lh_intus.silver.ai_usage_event AS source
    JOIN (
        VALUES
            ('atlas-large', 0.0030, 0.0150),
            ('atlas-mini',  0.0008, 0.0040),
            ('orion-pro',   0.0050, 0.0200),
            ('orion-lite',  0.0004, 0.0016)
    ) AS rates (model, input_usd_per_1k, output_usd_per_1k)
      ON rates.model = source.model
    CROSS APPLY (
        SELECT source.prompt_tokens / 1000.0 * rates.input_usd_per_1k
             + source.completion_tokens / 1000.0 * rates.output_usd_per_1k AS cost_usd
    ) AS expected
    WHERE ABS(source.cost_usd - expected.cost_usd) > 0.10 * expected.cost_usd;

    -- Rule AI_UNKNOWN_MODEL: warning, flagged (shadow AI).
    INSERT INTO warehouse.dq_exception (
        run_id, dataset, rule_code, severity, disposition, target_key, detail, detected_at
    )
    SELECT
        @run_id, 'ai_usage_event', 'AI_UNKNOWN_MODEL', 'warning', 'flagged',
        event_id,
        CONCAT('model ', COALESCE(model, 'NULL'), ' is not in the approved catalog'),
        SYSUTCDATETIME()
    FROM lh_intus.silver.ai_usage_event
    WHERE model NOT IN ('atlas-large', 'atlas-mini', 'orion-pro', 'orion-lite');

    TRUNCATE TABLE warehouse.fact_ai_usage;

    INSERT INTO warehouse.fact_ai_usage (
        event_id, employee_id, employee_key, department_key, date_key, event_ts,
        model, feature, prompt_tokens, completion_tokens, cost_usd, latency_ms,
        flagged_by_policy
    )
    SELECT
        source.event_id,
        source.employee_id,
        COALESCE(employee_as_of.employee_key, employee_latest.employee_key, -1),
        COALESCE(department.department_key, -1),
        warehouse.to_date_key(CAST(source.event_ts AS date)),
        source.event_ts,
        NULLIF(source.model, ''),
        NULLIF(source.feature, ''),
        source.prompt_tokens,
        source.completion_tokens,
        source.cost_usd,
        source.latency_ms,
        source.flagged_by_policy
    FROM lh_intus.silver.ai_usage_event AS source
    LEFT JOIN warehouse.dim_department AS department
           ON department.department_code = source.department_code
    LEFT JOIN warehouse.dim_employee AS employee_as_of
           ON employee_as_of.employee_id = source.employee_id
          AND CAST(source.event_ts AS date) >= employee_as_of.valid_from
          AND (employee_as_of.valid_to IS NULL OR CAST(source.event_ts AS date) < employee_as_of.valid_to)
    LEFT JOIN warehouse.dim_employee AS employee_latest
           ON employee_latest.employee_id = source.employee_id
          AND employee_latest.is_current = 1;
END;
