-- fact_compensation and HR_SALARY_OUTLIER. Port of
-- warehouse/transform/60_fact_compensation.sql. Facts are truncate-and-reload
-- here as there: nothing references a fact row's own key.
--
-- T-SQL's PERCENTILE_CONT exists only as a window function, so the extract
-- median is computed once into a variable instead of by CROSS JOIN LATERAL.

CREATE OR ALTER PROCEDURE warehouse.usp_060_fact_compensation
    @run_id bigint
AS
BEGIN
    DECLARE @median float = (
        SELECT DISTINCT PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY annual_salary_usd) OVER ()
        FROM lh_intus.silver.hr_compensation
    );

    -- Rule HR_SALARY_OUTLIER: error, flagged.
    INSERT INTO warehouse.dq_exception (
        run_id, dataset, rule_code, severity, disposition, target_key, detail, detected_at
    )
    SELECT
        @run_id, 'hr_compensation', 'HR_SALARY_OUTLIER', 'error', 'flagged',
        compensation_id,
        CONCAT('annual_salary_usd ', annual_salary_usd, ' exceeds 5x the extract median of ',
               @median),
        SYSUTCDATETIME()
    FROM lh_intus.silver.hr_compensation
    WHERE annual_salary_usd > 5 * @median;

    TRUNCATE TABLE warehouse.fact_compensation;

    INSERT INTO warehouse.fact_compensation (
        compensation_id, employee_key, date_key, pay_grade, annual_salary_usd,
        bonus_target_pct, equity_units, currency, change_reason
    )
    SELECT
        source.compensation_id,
        COALESCE(employee_as_of.employee_key, employee_latest.employee_key, -1),
        warehouse.to_date_key(source.effective_from),
        NULLIF(source.pay_grade, ''),
        source.annual_salary_usd,
        source.bonus_target_pct,
        source.equity_units,
        NULLIF(source.currency, ''),
        NULLIF(source.change_reason, '')
    FROM lh_intus.silver.hr_compensation AS source
    LEFT JOIN warehouse.dim_employee AS employee_as_of
           ON employee_as_of.employee_id = source.employee_id
          AND source.effective_from >= employee_as_of.valid_from
          AND (employee_as_of.valid_to IS NULL OR source.effective_from < employee_as_of.valid_to)
    LEFT JOIN warehouse.dim_employee AS employee_latest
           ON employee_latest.employee_id = source.employee_id
          AND employee_latest.is_current = 1;
END;
