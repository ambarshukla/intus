-- fact_performance_review: no seeded defects, so no rule section. Port of
-- warehouse/transform/70_fact_performance_review.sql.

CREATE OR ALTER PROCEDURE warehouse.usp_070_fact_performance_review
AS
BEGIN
    TRUNCATE TABLE warehouse.fact_performance_review;

    INSERT INTO warehouse.fact_performance_review (
        review_id, employee_key, reviewer_employee_key, date_key,
        review_period, rating, rating_label, promotion_recommended
    )
    SELECT
        source.review_id,
        COALESCE(employee_as_of.employee_key, employee_latest.employee_key, -1),
        -- No reviewer stays NULL, rather than the unknown member: the review
        -- genuinely had none, which is not the same as an unresolved one.
        COALESCE(reviewer_as_of.employee_key, reviewer_latest.employee_key),
        warehouse.to_date_key(source.submitted_date),
        NULLIF(source.review_period, ''),
        source.rating,
        NULLIF(source.rating_label, ''),
        source.promotion_recommended
    FROM lh_intus.silver.hr_performance_review AS source
    LEFT JOIN warehouse.dim_employee AS employee_as_of
           ON employee_as_of.employee_id = source.employee_id
          AND source.submitted_date >= employee_as_of.valid_from
          AND (employee_as_of.valid_to IS NULL OR source.submitted_date < employee_as_of.valid_to)
    LEFT JOIN warehouse.dim_employee AS employee_latest
           ON employee_latest.employee_id = source.employee_id
          AND employee_latest.is_current = 1
    LEFT JOIN warehouse.dim_employee AS reviewer_as_of
           ON reviewer_as_of.employee_id = NULLIF(source.reviewer_id, '')
          AND source.submitted_date >= reviewer_as_of.valid_from
          AND (reviewer_as_of.valid_to IS NULL OR source.submitted_date < reviewer_as_of.valid_to)
    LEFT JOIN warehouse.dim_employee AS reviewer_latest
           ON reviewer_latest.employee_id = NULLIF(source.reviewer_id, '')
          AND reviewer_latest.is_current = 1;
END;
