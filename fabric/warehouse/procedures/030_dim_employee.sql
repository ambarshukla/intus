-- dim_employee: the type-2 dimension and its three rules. Port of
-- warehouse/transform/30_dim_employee.sql, whose comments explain the rules
-- and their dispositions; the comments here cover what changed.
--
-- * Silver is already typed (D-037), so the source step only turns empty
--   strings into NULL, as Postgres's nullif(...,'') did before each cast.
-- * daterange(a, b, '[)') && daterange(c, d, '[)') becomes the interval test
--   it stands for: each starts before the other ends, a NULL end meaning
--   "open", and an empty span (end <= start) overlapping nothing, as an empty
--   Postgres range does.
-- * Reconciliation is one MERGE. Postgres 16 has no WHEN NOT MATCHED BY
--   SOURCE, so it needed a DELETE first and an UPDATE clearing is_current
--   (to keep its partial unique index happy mid-statement). Fabric has the
--   clause and no such index, so both disappear. The unknown member (-1) is
--   still excluded from the delete, for the same reason as before.
-- * No exclusion constraint backs the no-overlap rule. usp_assert_invariants
--   checks it at the end of the build instead, inside the transaction (D-039).

CREATE OR ALTER PROCEDURE warehouse.usp_030_dim_employee
    @run_id bigint
AS
BEGIN
    SELECT
        employee_id,
        valid_from,
        valid_to,
        NULLIF(first_name, '')          AS first_name,
        NULLIF(last_name, '')           AS last_name,
        NULLIF(work_email, '')          AS work_email,
        NULLIF(region, '')              AS region,
        NULLIF(location, '')            AS location,
        NULLIF(department_code, '')     AS department_code,
        NULLIF(department_name, '')     AS department_name,
        CAST(job_level AS smallint)     AS job_level,
        NULLIF(job_title, '')           AS job_title,
        NULLIF(manager_id, '')          AS manager_id,
        NULLIF(employment_type, '')     AS employment_type,
        NULLIF(change_reason, '')       AS change_reason,
        hire_date,
        termination_date,
        NULLIF(termination_reason, '')  AS termination_reason
    INTO #employee_source
    FROM lh_intus.silver.hr_employee_history;

    -- Rule HR_OVERLAPPING_SPAN: error, rejected (the later-starting version).
    SELECT DISTINCT later.employee_id, later.valid_from
    INTO #employee_overlap
    FROM #employee_source AS later
    JOIN #employee_source AS earlier
      ON  earlier.employee_id = later.employee_id
      AND earlier.valid_from  < later.valid_from
      AND (earlier.valid_to IS NULL OR earlier.valid_to > earlier.valid_from)
      AND (later.valid_to   IS NULL OR later.valid_to   > later.valid_from)
      AND (earlier.valid_to IS NULL OR later.valid_from < earlier.valid_to)
      AND (later.valid_to   IS NULL OR earlier.valid_from < later.valid_to);

    INSERT INTO warehouse.dq_exception (
        run_id, dataset, rule_code, severity, disposition, target_key, detail, detected_at
    )
    SELECT
        @run_id, 'hr_employee_history', 'HR_OVERLAPPING_SPAN', 'error', 'rejected',
        CONCAT(employee_id, '|', CONVERT(char(10), valid_from, 23)),
        'SCD2 span overlaps an earlier version of the same employee',
        SYSUTCDATETIME()
    FROM #employee_overlap;

    -- Rule HR_ORPHAN_MANAGER: warning, repaired (manager pointer nulled).
    SELECT source.employee_id, source.valid_from, source.manager_id
    INTO #employee_orphan_manager
    FROM #employee_source AS source
    WHERE source.manager_id IS NOT NULL
      AND NOT EXISTS (
          SELECT 1 FROM #employee_source AS manager
          WHERE manager.employee_id = source.manager_id
      );

    INSERT INTO warehouse.dq_exception (
        run_id, dataset, rule_code, severity, disposition, target_key, detail, detected_at
    )
    SELECT
        @run_id, 'hr_employee_history', 'HR_ORPHAN_MANAGER', 'warning', 'repaired',
        CONCAT(employee_id, '|', CONVERT(char(10), valid_from, 23)),
        CONCAT('manager_id ', manager_id, ' is not in the employee population; set to NULL'),
        SYSUTCDATETIME()
    FROM #employee_orphan_manager;

    -- Rule HR_MISSING_TERMINATION_REASON: warning, flagged.
    INSERT INTO warehouse.dq_exception (
        run_id, dataset, rule_code, severity, disposition, target_key, detail, detected_at
    )
    SELECT
        @run_id, 'hr_employee_history', 'HR_MISSING_TERMINATION_REASON', 'warning', 'flagged',
        CONCAT(employee_id, '|', CONVERT(char(10), valid_from, 23)),
        CONCAT('employee terminated on ', CONVERT(char(10), termination_date, 23),
               ' with no reason recorded'),
        SYSUTCDATETIME()
    FROM #employee_source
    WHERE termination_date IS NOT NULL
      AND termination_reason IS NULL;

    -- Validated source: rejections removed, orphan managers repaired, and
    -- is_current recomputed over the surviving versions.
    SELECT
        source.employee_id,
        source.valid_from,
        source.valid_to,
        CAST(CASE WHEN ROW_NUMBER() OVER (
            PARTITION BY source.employee_id ORDER BY source.valid_from DESC
        ) = 1 THEN 1 ELSE 0 END AS bit) AS is_current,
        source.first_name,
        source.last_name,
        -- `+`, not CONCAT: NULL if either part is NULL, as Postgres's || is.
        source.first_name + ' ' + source.last_name AS full_name,
        source.work_email,
        source.region,
        source.location,
        source.department_code,
        source.department_name,
        source.job_level,
        source.job_title,
        CASE WHEN orphan.employee_id IS NULL THEN source.manager_id END AS manager_employee_id,
        source.employment_type,
        source.change_reason,
        source.hire_date,
        source.termination_date,
        source.termination_reason
    INTO #employee_final
    FROM #employee_source AS source
    LEFT JOIN #employee_overlap AS overlap
           ON overlap.employee_id = source.employee_id
          AND overlap.valid_from  = source.valid_from
    LEFT JOIN #employee_orphan_manager AS orphan
           ON orphan.employee_id = source.employee_id
          AND orphan.valid_from  = source.valid_from
    WHERE overlap.employee_id IS NULL;

    MERGE INTO warehouse.dim_employee AS target
    USING #employee_final AS source
       ON target.employee_id = source.employee_id
      AND target.valid_from  = source.valid_from

    WHEN MATCHED AND (
            target.valid_to            IS DISTINCT FROM source.valid_to
         OR target.is_current          IS DISTINCT FROM source.is_current
         OR target.first_name          IS DISTINCT FROM source.first_name
         OR target.last_name           IS DISTINCT FROM source.last_name
         OR target.full_name           IS DISTINCT FROM source.full_name
         OR target.work_email          IS DISTINCT FROM source.work_email
         OR target.region              IS DISTINCT FROM source.region
         OR target.location            IS DISTINCT FROM source.location
         OR target.department_code     IS DISTINCT FROM source.department_code
         OR target.department_name     IS DISTINCT FROM source.department_name
         OR target.job_level           IS DISTINCT FROM source.job_level
         OR target.job_title           IS DISTINCT FROM source.job_title
         OR target.manager_employee_id IS DISTINCT FROM source.manager_employee_id
         OR target.employment_type     IS DISTINCT FROM source.employment_type
         OR target.change_reason       IS DISTINCT FROM source.change_reason
         OR target.hire_date           IS DISTINCT FROM source.hire_date
         OR target.termination_date    IS DISTINCT FROM source.termination_date
         OR target.termination_reason  IS DISTINCT FROM source.termination_reason
    )
        THEN UPDATE SET
            valid_to            = source.valid_to,
            is_current          = source.is_current,
            first_name          = source.first_name,
            last_name           = source.last_name,
            full_name           = source.full_name,
            work_email          = source.work_email,
            region              = source.region,
            location            = source.location,
            department_code     = source.department_code,
            department_name     = source.department_name,
            job_level           = source.job_level,
            job_title           = source.job_title,
            manager_employee_id = source.manager_employee_id,
            employment_type     = source.employment_type,
            change_reason       = source.change_reason,
            hire_date           = source.hire_date,
            termination_date    = source.termination_date,
            termination_reason  = source.termination_reason

    WHEN NOT MATCHED BY TARGET THEN
        INSERT (
            employee_id, valid_from, valid_to, is_current, first_name, last_name,
            full_name, work_email, region, location, department_code,
            department_name, job_level, job_title, manager_employee_id,
            employment_type, change_reason, hire_date, termination_date,
            termination_reason
        )
        VALUES (
            source.employee_id, source.valid_from, source.valid_to, source.is_current,
            source.first_name, source.last_name, source.full_name, source.work_email,
            source.region, source.location, source.department_code,
            source.department_name, source.job_level, source.job_title,
            source.manager_employee_id, source.employment_type, source.change_reason,
            source.hire_date, source.termination_date, source.termination_reason
        )

    WHEN NOT MATCHED BY SOURCE AND target.employee_key <> -1 THEN
        DELETE;
END;
