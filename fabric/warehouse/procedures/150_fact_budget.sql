-- fact_budget and FIN_UNAUTHORISED_APPROVER. Port of
-- warehouse/transform/150_fact_budget.sql.

CREATE OR ALTER PROCEDURE warehouse.usp_150_fact_budget
    @run_id bigint
AS
BEGIN
    -- Rule FIN_UNAUTHORISED_APPROVER: error, flagged (kept, mapped to -1).
    INSERT INTO warehouse.dq_exception (
        run_id, dataset, rule_code, severity, disposition, target_key, detail, detected_at
    )
    SELECT
        @run_id, 'fin_budget', 'FIN_UNAUTHORISED_APPROVER', 'error', 'flagged',
        source.budget_id,
        CONCAT('approved_by ', source.approved_by, ' is not a known employee'),
        SYSUTCDATETIME()
    FROM lh_intus.silver.fin_budget AS source
    WHERE NOT EXISTS (
        SELECT 1 FROM warehouse.dim_employee AS person
        WHERE person.employee_id = source.approved_by
    );

    TRUNCATE TABLE warehouse.fact_budget;

    INSERT INTO warehouse.fact_budget (
        budget_id, department_key, fiscal_period, fiscal_year, fiscal_quarter,
        gl_account, gl_account_name, budget_usd, approved_by_employee_key,
        approved_date_key
    )
    SELECT
        source.budget_id,
        COALESCE(department.department_key, -1),
        source.fiscal_period,
        source.fiscal_year,
        source.fiscal_quarter,
        NULLIF(source.gl_account, ''),
        NULLIF(source.gl_account_name, ''),
        source.budget_usd,
        COALESCE(approver_as_of.employee_key, approver_latest.employee_key, -1),
        warehouse.to_date_key(source.approved_date)
    FROM lh_intus.silver.fin_budget AS source
    LEFT JOIN warehouse.dim_department AS department
           ON department.department_code = source.department_code
    LEFT JOIN warehouse.dim_employee AS approver_as_of
           ON approver_as_of.employee_id = source.approved_by
          AND source.approved_date >= approver_as_of.valid_from
          AND (approver_as_of.valid_to IS NULL OR source.approved_date < approver_as_of.valid_to)
    LEFT JOIN warehouse.dim_employee AS approver_latest
           ON approver_latest.employee_id = source.approved_by
          AND approver_latest.is_current = 1;
END;
