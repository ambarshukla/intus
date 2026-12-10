-- The guarantees Postgres enforced with constraints, asserted here instead
-- (D-039). Fabric Warehouse accepts PRIMARY KEY, UNIQUE and FOREIGN KEY only
-- as NOT ENFORCED and has no CHECK or exclusion constraints, so nothing in
-- the engine stops a bad build from committing. usp_build calls this last,
-- inside its transaction: any violation raises an error, and the error rolls
-- the whole build back, which is what a deferred constraint failing at
-- COMMIT did in Postgres.
--
-- Each check counts offending rows; a check that passes counts zero. The
-- list mirrors the Postgres DDL: every primary key and unique constraint,
-- the SCD2 no-overlap exclusion constraint, the one-current-version partial
-- unique index, and every fact-to-dimension foreign key (33 of them).

CREATE OR ALTER PROCEDURE warehouse.usp_assert_invariants
AS
BEGIN
    SELECT check_name, violations
    INTO #violation
    FROM (
        -- Dimension keys, surrogate and natural.
        SELECT 'dim_date.date_key unique' AS check_name,
               COUNT(*) - COUNT(DISTINCT date_key) AS violations FROM warehouse.dim_date
        UNION ALL SELECT 'dim_department.department_key unique',
               COUNT(*) - COUNT(DISTINCT department_key) FROM warehouse.dim_department
        UNION ALL SELECT 'dim_department.department_code unique',
               COUNT(*) - COUNT(DISTINCT department_code) FROM warehouse.dim_department
        UNION ALL SELECT 'dim_employee.employee_key unique',
               COUNT(*) - COUNT(DISTINCT employee_key) FROM warehouse.dim_employee
        UNION ALL SELECT 'dim_employee (employee_id, valid_from) unique',
               COUNT(*) - COUNT(DISTINCT CONCAT(employee_id, '|', valid_from)) FROM warehouse.dim_employee
        UNION ALL SELECT 'dim_account.account_key unique',
               COUNT(*) - COUNT(DISTINCT account_key) FROM warehouse.dim_account
        UNION ALL SELECT 'dim_account.account_id unique',
               COUNT(*) - COUNT(DISTINCT account_id) FROM warehouse.dim_account
        UNION ALL SELECT 'dim_product.product_key unique',
               COUNT(*) - COUNT(DISTINCT product_key) FROM warehouse.dim_product
        UNION ALL SELECT 'dim_product.product_code unique',
               COUNT(*) - COUNT(DISTINCT product_code) FROM warehouse.dim_product

        -- SCD2: no two versions of one employee cover the same day, at most
        -- one current version each, and no empty span.
        UNION ALL SELECT 'dim_employee spans do not overlap', COUNT(*)
        FROM warehouse.dim_employee AS a
        JOIN warehouse.dim_employee AS b
          ON  b.employee_id = a.employee_id
          AND b.employee_key <> a.employee_key
          AND a.valid_from <= b.valid_from
          AND (a.valid_to IS NULL OR b.valid_from < a.valid_to)
        UNION ALL SELECT 'dim_employee one current version', COUNT(*)
        FROM (
            SELECT employee_id FROM warehouse.dim_employee WHERE is_current = 1
            GROUP BY employee_id HAVING COUNT(*) > 1
        ) AS multiple
        UNION ALL SELECT 'dim_employee valid_to after valid_from', COUNT(*)
        FROM warehouse.dim_employee WHERE valid_to <= valid_from

        -- Fact primary keys.
        UNION ALL SELECT 'fact_compensation key unique',
               COUNT(*) - COUNT(DISTINCT compensation_id) FROM warehouse.fact_compensation
        UNION ALL SELECT 'fact_performance_review key unique',
               COUNT(*) - COUNT(DISTINCT review_id) FROM warehouse.fact_performance_review
        UNION ALL SELECT 'fact_subscription key unique',
               COUNT(*) - COUNT(DISTINCT subscription_id) FROM warehouse.fact_subscription
        UNION ALL SELECT 'fact_invoice key unique',
               COUNT(*) - COUNT(DISTINCT invoice_id) FROM warehouse.fact_invoice
        UNION ALL SELECT 'fact_opportunity key unique',
               COUNT(*) - COUNT(DISTINCT opportunity_id) FROM warehouse.fact_opportunity
        UNION ALL SELECT 'fact_usage_daily grain unique',
               COUNT(*) - COUNT(DISTINCT CONCAT(date_key, '|', account_key, '|', product_key))
               FROM warehouse.fact_usage_daily
        UNION ALL SELECT 'fact_ai_usage key unique',
               COUNT(*) - COUNT(DISTINCT event_id) FROM warehouse.fact_ai_usage
        UNION ALL SELECT 'fact_access_event key unique',
               COUNT(*) - COUNT(DISTINCT event_id) FROM warehouse.fact_access_event
        UNION ALL SELECT 'fact_gl_actual key unique',
               COUNT(*) - COUNT(DISTINCT actual_id) FROM warehouse.fact_gl_actual
        UNION ALL SELECT 'fact_budget key unique',
               COUNT(*) - COUNT(DISTINCT budget_id) FROM warehouse.fact_budget

        -- Foreign keys: every non-NULL fact key resolves to a dimension row.
        UNION ALL SELECT 'fact_compensation.employee_key', COUNT(*) FROM warehouse.fact_compensation AS f
            WHERE NOT EXISTS (SELECT 1 FROM warehouse.dim_employee AS d WHERE d.employee_key = f.employee_key)
        UNION ALL SELECT 'fact_compensation.date_key', COUNT(*) FROM warehouse.fact_compensation AS f
            WHERE NOT EXISTS (SELECT 1 FROM warehouse.dim_date AS d WHERE d.date_key = f.date_key)
        UNION ALL SELECT 'fact_performance_review.employee_key', COUNT(*) FROM warehouse.fact_performance_review AS f
            WHERE NOT EXISTS (SELECT 1 FROM warehouse.dim_employee AS d WHERE d.employee_key = f.employee_key)
        UNION ALL SELECT 'fact_performance_review.reviewer_employee_key', COUNT(*) FROM warehouse.fact_performance_review AS f
            WHERE f.reviewer_employee_key IS NOT NULL
              AND NOT EXISTS (SELECT 1 FROM warehouse.dim_employee AS d WHERE d.employee_key = f.reviewer_employee_key)
        UNION ALL SELECT 'fact_performance_review.date_key', COUNT(*) FROM warehouse.fact_performance_review AS f
            WHERE NOT EXISTS (SELECT 1 FROM warehouse.dim_date AS d WHERE d.date_key = f.date_key)
        UNION ALL SELECT 'fact_subscription.account_key', COUNT(*) FROM warehouse.fact_subscription AS f
            WHERE NOT EXISTS (SELECT 1 FROM warehouse.dim_account AS d WHERE d.account_key = f.account_key)
        UNION ALL SELECT 'fact_subscription.product_key', COUNT(*) FROM warehouse.fact_subscription AS f
            WHERE NOT EXISTS (SELECT 1 FROM warehouse.dim_product AS d WHERE d.product_key = f.product_key)
        UNION ALL SELECT 'fact_subscription.start_date_key', COUNT(*) FROM warehouse.fact_subscription AS f
            WHERE NOT EXISTS (SELECT 1 FROM warehouse.dim_date AS d WHERE d.date_key = f.start_date_key)
        UNION ALL SELECT 'fact_subscription.end_date_key', COUNT(*) FROM warehouse.fact_subscription AS f
            WHERE f.end_date_key IS NOT NULL
              AND NOT EXISTS (SELECT 1 FROM warehouse.dim_date AS d WHERE d.date_key = f.end_date_key)
        UNION ALL SELECT 'fact_invoice.account_key', COUNT(*) FROM warehouse.fact_invoice AS f
            WHERE NOT EXISTS (SELECT 1 FROM warehouse.dim_account AS d WHERE d.account_key = f.account_key)
        UNION ALL SELECT 'fact_invoice.issue_date_key', COUNT(*) FROM warehouse.fact_invoice AS f
            WHERE NOT EXISTS (SELECT 1 FROM warehouse.dim_date AS d WHERE d.date_key = f.issue_date_key)
        UNION ALL SELECT 'fact_invoice.due_date_key', COUNT(*) FROM warehouse.fact_invoice AS f
            WHERE NOT EXISTS (SELECT 1 FROM warehouse.dim_date AS d WHERE d.date_key = f.due_date_key)
        UNION ALL SELECT 'fact_invoice.paid_date_key', COUNT(*) FROM warehouse.fact_invoice AS f
            WHERE f.paid_date_key IS NOT NULL
              AND NOT EXISTS (SELECT 1 FROM warehouse.dim_date AS d WHERE d.date_key = f.paid_date_key)
        UNION ALL SELECT 'fact_opportunity.account_key', COUNT(*) FROM warehouse.fact_opportunity AS f
            WHERE NOT EXISTS (SELECT 1 FROM warehouse.dim_account AS d WHERE d.account_key = f.account_key)
        UNION ALL SELECT 'fact_opportunity.owner_employee_key', COUNT(*) FROM warehouse.fact_opportunity AS f
            WHERE NOT EXISTS (SELECT 1 FROM warehouse.dim_employee AS d WHERE d.employee_key = f.owner_employee_key)
        UNION ALL SELECT 'fact_opportunity.product_key', COUNT(*) FROM warehouse.fact_opportunity AS f
            WHERE NOT EXISTS (SELECT 1 FROM warehouse.dim_product AS d WHERE d.product_key = f.product_key)
        UNION ALL SELECT 'fact_opportunity.created_date_key', COUNT(*) FROM warehouse.fact_opportunity AS f
            WHERE NOT EXISTS (SELECT 1 FROM warehouse.dim_date AS d WHERE d.date_key = f.created_date_key)
        UNION ALL SELECT 'fact_opportunity.close_date_key', COUNT(*) FROM warehouse.fact_opportunity AS f
            WHERE f.close_date_key IS NOT NULL
              AND NOT EXISTS (SELECT 1 FROM warehouse.dim_date AS d WHERE d.date_key = f.close_date_key)
        UNION ALL SELECT 'fact_usage_daily.date_key', COUNT(*) FROM warehouse.fact_usage_daily AS f
            WHERE NOT EXISTS (SELECT 1 FROM warehouse.dim_date AS d WHERE d.date_key = f.date_key)
        UNION ALL SELECT 'fact_usage_daily.account_key', COUNT(*) FROM warehouse.fact_usage_daily AS f
            WHERE NOT EXISTS (SELECT 1 FROM warehouse.dim_account AS d WHERE d.account_key = f.account_key)
        UNION ALL SELECT 'fact_usage_daily.product_key', COUNT(*) FROM warehouse.fact_usage_daily AS f
            WHERE NOT EXISTS (SELECT 1 FROM warehouse.dim_product AS d WHERE d.product_key = f.product_key)
        UNION ALL SELECT 'fact_ai_usage.employee_key', COUNT(*) FROM warehouse.fact_ai_usage AS f
            WHERE NOT EXISTS (SELECT 1 FROM warehouse.dim_employee AS d WHERE d.employee_key = f.employee_key)
        UNION ALL SELECT 'fact_ai_usage.department_key', COUNT(*) FROM warehouse.fact_ai_usage AS f
            WHERE NOT EXISTS (SELECT 1 FROM warehouse.dim_department AS d WHERE d.department_key = f.department_key)
        UNION ALL SELECT 'fact_ai_usage.date_key', COUNT(*) FROM warehouse.fact_ai_usage AS f
            WHERE NOT EXISTS (SELECT 1 FROM warehouse.dim_date AS d WHERE d.date_key = f.date_key)
        UNION ALL SELECT 'fact_access_event.employee_key', COUNT(*) FROM warehouse.fact_access_event AS f
            WHERE NOT EXISTS (SELECT 1 FROM warehouse.dim_employee AS d WHERE d.employee_key = f.employee_key)
        UNION ALL SELECT 'fact_access_event.department_key', COUNT(*) FROM warehouse.fact_access_event AS f
            WHERE NOT EXISTS (SELECT 1 FROM warehouse.dim_department AS d WHERE d.department_key = f.department_key)
        UNION ALL SELECT 'fact_access_event.date_key', COUNT(*) FROM warehouse.fact_access_event AS f
            WHERE NOT EXISTS (SELECT 1 FROM warehouse.dim_date AS d WHERE d.date_key = f.date_key)
        UNION ALL SELECT 'fact_gl_actual.department_key', COUNT(*) FROM warehouse.fact_gl_actual AS f
            WHERE NOT EXISTS (SELECT 1 FROM warehouse.dim_department AS d WHERE d.department_key = f.department_key)
        UNION ALL SELECT 'fact_gl_actual.date_key', COUNT(*) FROM warehouse.fact_gl_actual AS f
            WHERE NOT EXISTS (SELECT 1 FROM warehouse.dim_date AS d WHERE d.date_key = f.date_key)
        UNION ALL SELECT 'fact_gl_actual.posted_by_employee_key', COUNT(*) FROM warehouse.fact_gl_actual AS f
            WHERE NOT EXISTS (SELECT 1 FROM warehouse.dim_employee AS d WHERE d.employee_key = f.posted_by_employee_key)
        UNION ALL SELECT 'fact_budget.department_key', COUNT(*) FROM warehouse.fact_budget AS f
            WHERE NOT EXISTS (SELECT 1 FROM warehouse.dim_department AS d WHERE d.department_key = f.department_key)
        UNION ALL SELECT 'fact_budget.approved_by_employee_key', COUNT(*) FROM warehouse.fact_budget AS f
            WHERE NOT EXISTS (SELECT 1 FROM warehouse.dim_employee AS d WHERE d.employee_key = f.approved_by_employee_key)
        UNION ALL SELECT 'fact_budget.approved_date_key', COUNT(*) FROM warehouse.fact_budget AS f
            WHERE f.approved_date_key IS NOT NULL
              AND NOT EXISTS (SELECT 1 FROM warehouse.dim_date AS d WHERE d.date_key = f.approved_date_key)
    ) AS checks;

    DECLARE @failed varchar(4000) = (
        SELECT STRING_AGG(CONCAT(check_name, ': ', violations), '; ')
        FROM #violation
        WHERE violations > 0
    );

    IF @failed IS NOT NULL
        THROW 50001, @failed, 1;
END;
