-- dim_department: the conformed dimension, HR code and name plus the finance
-- cost centre. Port of warehouse/transform/20_dim_department.sql.
--
-- Postgres compared the row as a tuple, (a, b) IS DISTINCT FROM (c, d);
-- T-SQL has IS DISTINCT FROM for single values only, so the comparison is an
-- OR-chain, the same rewrite the Databricks port needed (D-026).

CREATE OR ALTER PROCEDURE warehouse.usp_020_dim_department
AS
BEGIN
    MERGE INTO warehouse.dim_department AS target
    USING (
        SELECT
            hr.department_code,
            hr.department_name,
            fin.cost_center
        FROM (
            SELECT DISTINCT department_code, department_name
            FROM lh_intus.silver.hr_employee_history
            WHERE department_code IS NOT NULL AND department_code <> ''
        ) AS hr
        LEFT JOIN (
            SELECT department_code, MIN(cost_center) AS cost_center
            FROM lh_intus.silver.fin_budget
            WHERE department_code IS NOT NULL AND department_code <> ''
            GROUP BY department_code
        ) AS fin ON fin.department_code = hr.department_code
    ) AS source
    ON target.department_code = source.department_code

    WHEN MATCHED AND (
            target.department_name IS DISTINCT FROM source.department_name
         OR target.cost_center     IS DISTINCT FROM source.cost_center
    )
        THEN UPDATE SET
            department_name = source.department_name,
            cost_center     = source.cost_center

    WHEN NOT MATCHED BY TARGET THEN
        INSERT (department_code, department_name, cost_center)
        VALUES (source.department_code, source.department_name, source.cost_center);
END;
