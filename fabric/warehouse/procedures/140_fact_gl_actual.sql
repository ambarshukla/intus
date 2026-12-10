-- fact_gl_actual, FIN_ORPHAN_COST_CENTER and FIN_CLOSED_PERIOD_POSTING. Port
-- of warehouse/transform/140_fact_gl_actual.sql. The expected period comes
-- from warehouse.fiscal_period, the same function dim_date uses.

CREATE OR ALTER PROCEDURE warehouse.usp_140_fact_gl_actual
    @run_id bigint
AS
BEGIN
    -- Rule FIN_ORPHAN_COST_CENTER: error, flagged.
    INSERT INTO warehouse.dq_exception (
        run_id, dataset, rule_code, severity, disposition, target_key, detail, detected_at
    )
    SELECT
        @run_id, 'fin_actual', 'FIN_ORPHAN_COST_CENTER', 'error', 'flagged',
        source.actual_id,
        CONCAT('cost_center ', source.cost_center, ' does not match any known cost centre'),
        SYSUTCDATETIME()
    FROM lh_intus.silver.fin_actual AS source
    WHERE NOT EXISTS (
        SELECT 1 FROM warehouse.dim_department AS department
        WHERE department.cost_center = source.cost_center
    );

    -- Rule FIN_CLOSED_PERIOD_POSTING: error, flagged.
    INSERT INTO warehouse.dq_exception (
        run_id, dataset, rule_code, severity, disposition, target_key, detail, detected_at
    )
    SELECT
        @run_id, 'fin_actual', 'FIN_CLOSED_PERIOD_POSTING', 'error', 'flagged',
        actual_id,
        CONCAT('fiscal_period ', fiscal_period, ' disagrees with posting_date ',
               CONVERT(char(10), posting_date, 23),
               ' (expected ', warehouse.fiscal_period(posting_date), ')'),
        SYSUTCDATETIME()
    FROM lh_intus.silver.fin_actual
    WHERE fiscal_period <> warehouse.fiscal_period(posting_date);

    TRUNCATE TABLE warehouse.fact_gl_actual;

    INSERT INTO warehouse.fact_gl_actual (
        actual_id, department_key, date_key, fiscal_period, gl_account,
        gl_account_name, amount_usd, vendor, description, posted_by_employee_key
    )
    SELECT
        source.actual_id,
        COALESCE(department.department_key, -1),
        warehouse.to_date_key(source.posting_date),
        source.fiscal_period,
        NULLIF(source.gl_account, ''),
        NULLIF(source.gl_account_name, ''),
        source.amount_usd,
        NULLIF(source.vendor, ''),
        NULLIF(source.description, ''),
        COALESCE(poster_as_of.employee_key, poster_latest.employee_key, -1)
    FROM lh_intus.silver.fin_actual AS source
    LEFT JOIN warehouse.dim_department AS department
           ON department.department_code = source.department_code
    LEFT JOIN warehouse.dim_employee AS poster_as_of
           ON poster_as_of.employee_id = source.posted_by
          AND source.posting_date >= poster_as_of.valid_from
          AND (poster_as_of.valid_to IS NULL OR source.posting_date < poster_as_of.valid_to)
    LEFT JOIN warehouse.dim_employee AS poster_latest
           ON poster_latest.employee_id = source.posted_by
          AND poster_latest.is_current = 1;
END;
