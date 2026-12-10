-- The seven reporting views, ported from warehouse/sql/005_reporting_views.sql
-- (with 006's tie-break). Same names, same columns in the same order, same
-- numbers: `intus-fabric parity` compares every row against Postgres.
-- Persona, purpose and technique of each view are documented in the Postgres
-- file; the comments here cover only the T-SQL differences:
--
-- * No ORDER BY: a T-SQL view cannot have one (without TOP). Readers order
--   their own queries; parity sorts both sides itself anyway.
-- * AVG over an integer column returns an integer in T-SQL (AVG of 1 and 2
--   is 1). Postgres returns numeric. Every AVG here casts to decimal first;
--   without that the rolling averages are silently truncated.
-- * date_trunc('month', d) and "+ 1 month - 1 day" become DATEFROMPARTS and
--   EOMONTH; generate_series over months becomes GENERATE_SERIES over a
--   month count.
-- * DESC NULLS LAST is T-SQL's default for DESC (NULL sorts lowest).
-- * The dim_date alias is `calendar`, not `date`, to keep clear of the type
--   name.
--
-- Re-created on every deploy (CREATE OR ALTER), like the procedures.

CREATE OR ALTER VIEW reporting.rpt_headcount_trend AS
WITH bounds AS (
    SELECT MIN(hire_date) AS earliest, MAX(COALESCE(termination_date, valid_from)) AS latest
    FROM warehouse.dim_employee
    WHERE employee_key <> -1
),
month_spine AS (
    SELECT DATEADD(month, series.value,
                   DATEFROMPARTS(YEAR(bounds.earliest), MONTH(bounds.earliest), 1)) AS month_start
    FROM bounds
    CROSS APPLY GENERATE_SERIES(0, DATEDIFF(month, bounds.earliest, bounds.latest)) AS series
),
department_months AS (
    SELECT department.department_code, department.department_name, spine.month_start,
           EOMONTH(spine.month_start) AS month_end
    FROM month_spine AS spine
    CROSS JOIN warehouse.dim_department AS department
    WHERE department.department_key <> -1
),
headcount AS (
    SELECT
        dm.department_code,
        dm.department_name,
        dm.month_start,
        dm.month_end,
        COUNT(*) AS headcount
    FROM department_months AS dm
    JOIN warehouse.dim_employee AS employee
      ON employee.department_code = dm.department_code
     AND employee.employee_key <> -1
     AND employee.valid_from <= dm.month_end
     AND (employee.valid_to IS NULL OR dm.month_end < employee.valid_to)
    GROUP BY dm.department_code, dm.department_name, dm.month_start, dm.month_end
)
SELECT
    department_code,
    department_name,
    month_start,
    headcount,
    headcount - LAG(headcount) OVER (
        PARTITION BY department_code ORDER BY month_start
    ) AS headcount_change_mom,
    ROUND(
        AVG(CAST(headcount AS decimal(18, 6))) OVER (
            PARTITION BY department_code ORDER BY month_start
            ROWS BETWEEN 2 PRECEDING AND CURRENT ROW
        ),
        1
    ) AS headcount_3mo_avg
FROM headcount;
GO

CREATE OR ALTER VIEW reporting.rpt_attrition_by_department AS
WITH as_of AS (
    SELECT MAX(valid_from) AS reporting_date FROM warehouse.dim_employee WHERE employee_key <> -1
),
window_bounds AS (
    SELECT reporting_date, DATEADD(month, -12, reporting_date) AS window_start
    FROM as_of
),
leavers AS (
    SELECT department_code, COUNT(DISTINCT employee_id) AS terminations
    FROM warehouse.dim_employee CROSS JOIN window_bounds
    WHERE employee_key <> -1
      AND is_current = 1
      AND termination_date IS NOT NULL
      AND termination_date BETWEEN window_bounds.window_start AND window_bounds.reporting_date
    GROUP BY department_code
),
headcount_at_window_start AS (
    SELECT department_code, COUNT(DISTINCT employee_id) AS headcount
    FROM warehouse.dim_employee CROSS JOIN window_bounds
    WHERE employee_key <> -1
      AND valid_from <= window_bounds.window_start
      AND (valid_to IS NULL OR window_bounds.window_start < valid_to)
    GROUP BY department_code
),
headcount_at_reporting_date AS (
    SELECT department_code, COUNT(DISTINCT employee_id) AS headcount
    FROM warehouse.dim_employee CROSS JOIN window_bounds
    WHERE employee_key <> -1
      AND valid_from <= window_bounds.reporting_date
      AND (valid_to IS NULL OR window_bounds.reporting_date < valid_to)
    GROUP BY department_code
),
average_headcount AS (
    SELECT
        COALESCE(start_count.department_code, end_count.department_code) AS department_code,
        (COALESCE(start_count.headcount, 0) + COALESCE(end_count.headcount, 0)) / 2.0 AS avg_headcount
    FROM headcount_at_window_start AS start_count
    FULL OUTER JOIN headcount_at_reporting_date AS end_count
                 ON end_count.department_code = start_count.department_code
)
SELECT
    department.department_code,
    department.department_name,
    COALESCE(leavers.terminations, 0) AS trailing_12mo_terminations,
    ROUND(average_headcount.avg_headcount, 1) AS avg_headcount,
    ROUND(
        100.0 * COALESCE(leavers.terminations, 0) / NULLIF(average_headcount.avg_headcount, 0), 1
    ) AS attrition_rate_pct,
    RANK() OVER (
        ORDER BY 100.0 * COALESCE(leavers.terminations, 0) / NULLIF(average_headcount.avg_headcount, 0) DESC
    ) AS attrition_rank
FROM warehouse.dim_department AS department
JOIN average_headcount ON average_headcount.department_code = department.department_code
LEFT JOIN leavers ON leavers.department_code = department.department_code
WHERE department.department_key <> -1;
GO

CREATE OR ALTER VIEW reporting.rpt_sales_pipeline_by_rep AS
WITH open_pipeline AS (
    SELECT
        opportunity.owner_employee_key,
        employee.employee_id AS owner_employee_id,
        employee.full_name AS owner_name,
        employee.region,
        opportunity.opportunity_id,
        opportunity.account_key,
        account.account_name,
        calendar.full_date AS created_date,
        opportunity.stage,
        opportunity.amount_usd
    FROM warehouse.fact_opportunity AS opportunity
    JOIN warehouse.dim_employee AS employee ON employee.employee_key = opportunity.owner_employee_key
    JOIN warehouse.dim_account AS account ON account.account_key = opportunity.account_key
    JOIN warehouse.dim_date AS calendar ON calendar.date_key = opportunity.created_date_key
    WHERE opportunity.stage NOT LIKE 'Closed%'
),
rep_totals AS (
    SELECT owner_employee_key, SUM(amount_usd) AS total_open_pipeline_usd
    FROM open_pipeline
    GROUP BY owner_employee_key
)
SELECT
    open_pipeline.owner_employee_id,
    open_pipeline.owner_name,
    open_pipeline.region,
    open_pipeline.opportunity_id,
    open_pipeline.account_name,
    open_pipeline.created_date,
    open_pipeline.stage,
    open_pipeline.amount_usd,
    SUM(open_pipeline.amount_usd) OVER (
        PARTITION BY open_pipeline.owner_employee_key
        ORDER BY open_pipeline.created_date, open_pipeline.opportunity_id
        ROWS UNBOUNDED PRECEDING
    ) AS cumulative_pipeline_usd,
    rep_totals.total_open_pipeline_usd,
    RANK() OVER (ORDER BY rep_totals.total_open_pipeline_usd DESC) AS pipeline_rank
FROM open_pipeline
JOIN rep_totals ON rep_totals.owner_employee_key = open_pipeline.owner_employee_key;
GO

CREATE OR ALTER VIEW reporting.rpt_revenue_trend AS
WITH month_ends AS (
    SELECT DISTINCT EOMONTH(calendar.full_date) AS month_end
    FROM warehouse.dim_date AS calendar
    JOIN warehouse.fact_subscription AS subscription ON subscription.start_date_key = calendar.date_key
),
monthly_arr AS (
    SELECT
        month_ends.month_end,
        SUM(subscription.arr_usd) AS total_arr_usd
    FROM month_ends
    JOIN warehouse.fact_subscription AS subscription
      ON subscription.start_date_key <= warehouse.to_date_key(month_ends.month_end)
     AND (
         subscription.end_date_key IS NULL
         OR subscription.end_date_key > warehouse.to_date_key(month_ends.month_end)
     )
    GROUP BY month_ends.month_end
),
with_growth AS (
    SELECT
        month_end,
        total_arr_usd,
        total_arr_usd - LAG(total_arr_usd) OVER (ORDER BY month_end) AS net_new_arr_usd
    FROM monthly_arr
)
SELECT
    month_end,
    total_arr_usd,
    net_new_arr_usd,
    ROUND(100.0 * net_new_arr_usd / NULLIF(total_arr_usd - net_new_arr_usd, 0), 1) AS mom_growth_pct,
    SUM(COALESCE(net_new_arr_usd, total_arr_usd)) OVER (
        ORDER BY month_end ROWS UNBOUNDED PRECEDING
    ) AS cumulative_net_new_arr_usd
FROM with_growth;
GO

CREATE OR ALTER VIEW reporting.rpt_product_usage_trend AS
WITH daily AS (
    SELECT
        calendar.full_date,
        product.product_code,
        product.product_name,
        SUM(CAST(usage.active_users AS bigint)) AS active_users,
        SUM(CAST(usage.sessions AS bigint)) AS sessions
    FROM warehouse.fact_usage_daily AS usage
    JOIN warehouse.dim_date AS calendar ON calendar.date_key = usage.date_key
    JOIN warehouse.dim_product AS product ON product.product_key = usage.product_key
    GROUP BY calendar.full_date, product.product_code, product.product_name
)
SELECT
    full_date,
    product_code,
    product_name,
    active_users,
    sessions,
    ROUND(
        AVG(CAST(active_users AS decimal(18, 6))) OVER (
            PARTITION BY product_code ORDER BY full_date
            ROWS BETWEEN 6 PRECEDING AND CURRENT ROW
        ),
        1
    ) AS active_users_7day_avg,
    active_users - LAG(active_users, 7) OVER (PARTITION BY product_code ORDER BY full_date)
        AS active_users_change_vs_last_week
FROM daily;
GO

CREATE OR ALTER VIEW reporting.rpt_ai_cost_by_department AS
WITH monthly_cost AS (
    SELECT
        calendar.fiscal_period,
        department.department_code,
        department.department_name,
        SUM(usage.cost_usd) AS total_cost_usd,
        COUNT(*) AS request_count
    FROM warehouse.fact_ai_usage AS usage
    JOIN warehouse.dim_date AS calendar ON calendar.date_key = usage.date_key
    JOIN warehouse.dim_department AS department ON department.department_key = usage.department_key
    WHERE department.department_key <> -1
    GROUP BY calendar.fiscal_period, department.department_code, department.department_name
)
SELECT
    fiscal_period,
    department_code,
    department_name,
    request_count,
    total_cost_usd,
    ROUND(
        100.0 * total_cost_usd / SUM(total_cost_usd) OVER (PARTITION BY fiscal_period), 1
    ) AS pct_of_month_total,
    RANK() OVER (PARTITION BY fiscal_period ORDER BY total_cost_usd DESC) AS department_rank_in_month
FROM monthly_cost;
GO

CREATE OR ALTER VIEW reporting.rpt_budget_variance AS
WITH budget_by_period AS (
    SELECT department_key, fiscal_period, SUM(budget_usd) AS budget_usd
    FROM warehouse.fact_budget
    GROUP BY department_key, fiscal_period
),
actual_by_period AS (
    SELECT department_key, fiscal_period, SUM(amount_usd) AS actual_usd
    FROM warehouse.fact_gl_actual
    GROUP BY department_key, fiscal_period
),
combined AS (
    SELECT
        department.department_code,
        department.department_name,
        COALESCE(budget_by_period.fiscal_period, actual_by_period.fiscal_period) AS fiscal_period,
        COALESCE(budget_by_period.budget_usd, 0) AS budget_usd,
        COALESCE(actual_by_period.actual_usd, 0) AS actual_usd
    FROM warehouse.dim_department AS department
    LEFT JOIN budget_by_period ON budget_by_period.department_key = department.department_key
    LEFT JOIN actual_by_period
           ON actual_by_period.department_key = department.department_key
          AND actual_by_period.fiscal_period = budget_by_period.fiscal_period
    WHERE department.department_key <> -1
      AND (budget_by_period.fiscal_period IS NOT NULL OR actual_by_period.fiscal_period IS NOT NULL)
)
SELECT
    department_code,
    department_name,
    fiscal_period,
    budget_usd,
    actual_usd,
    actual_usd - budget_usd AS variance_usd,
    ROUND(100.0 * (actual_usd - budget_usd) / NULLIF(budget_usd, 0), 1) AS variance_pct,
    SUM(actual_usd - budget_usd) OVER (
        PARTITION BY department_code ORDER BY fiscal_period ROWS UNBOUNDED PRECEDING
    ) AS cumulative_variance_usd,
    ROUND(
        CAST(PERCENT_RANK() OVER (PARTITION BY fiscal_period ORDER BY actual_usd - budget_usd)
             AS decimal(18, 6)),
        3
    ) AS overspend_percentile_in_period
FROM combined;
