-- fact_access_event and its three security rules. Port of
-- warehouse/transform/130_fact_access_event.sql, whose comments explain why
-- SEC_IMPOSSIBLE_TRAVEL compares regions rather than countries and requires
-- only the later event to be a successful login.
--
-- Rewrites: interval arithmetic becomes DATEADD/DATEDIFF, and DISTINCT ON
-- (later.event_id) ... ORDER BY gap becomes ROW_NUMBER() keeping the nearest
-- anchor. The country-to-region table is a second copy of the generator's
-- (D-010), checked by fabric/tests/test_warehouse_sql.py.

CREATE OR ALTER PROCEDURE warehouse.usp_130_fact_access_event
    @run_id bigint
AS
BEGIN
    SELECT
        event_id,
        NULLIF(employee_id, '')     AS employee_id,
        department_code,
        event_ts,
        NULLIF(system, '')          AS system,
        NULLIF(action, '')          AS action,
        NULLIF(resource, '')        AS resource,
        NULLIF(source_ip, '')       AS source_ip,
        NULLIF(source_country, '')  AS source_country,
        NULLIF(result, '')          AS result,
        mfa_used
    INTO #access_source
    FROM lh_intus.silver.sec_access_event;

    -- Rule SEC_MISSING_ACTOR: error, flagged.
    INSERT INTO warehouse.dq_exception (
        run_id, dataset, rule_code, severity, disposition, target_key, detail, detected_at
    )
    SELECT
        @run_id, 'sec_access_event', 'SEC_MISSING_ACTOR', 'error', 'flagged',
        event_id,
        'employee_id is NULL; event is unattributable',
        SYSUTCDATETIME()
    FROM #access_source
    WHERE employee_id IS NULL;

    -- Rule SEC_LOGIN_AFTER_TERMINATION: error, flagged. The person exists,
    -- but no version of them covers the event's date because they had left.
    INSERT INTO warehouse.dq_exception (
        run_id, dataset, rule_code, severity, disposition, target_key, detail, detected_at
    )
    SELECT
        @run_id, 'sec_access_event', 'SEC_LOGIN_AFTER_TERMINATION', 'error', 'flagged',
        source.event_id,
        CONCAT('successful login by ', source.employee_id, ' at ',
               CONVERT(varchar(19), source.event_ts, 120), ', ',
               DATEDIFF(day, person.termination_date, CAST(source.event_ts AS date)),
               ' day(s) after termination on ', CONVERT(char(10), person.termination_date, 23)),
        SYSUTCDATETIME()
    FROM #access_source AS source
    JOIN warehouse.dim_employee AS person
      ON person.employee_id = source.employee_id AND person.is_current = 1
    WHERE source.employee_id IS NOT NULL
      AND source.action = 'LOGIN'
      AND source.result = 'SUCCESS'
      AND person.termination_date IS NOT NULL
      AND CAST(source.event_ts AS date) >= person.termination_date
      -- No version covers the event's date: employee_key_as_of's NULL in
      -- the Postgres rule, written as the anti-join it amounts to.
      AND NOT EXISTS (
          SELECT 1 FROM warehouse.dim_employee AS version
          WHERE version.employee_id = source.employee_id
            AND CAST(source.event_ts AS date) >= version.valid_from
            AND (version.valid_to IS NULL OR CAST(source.event_ts AS date) < version.valid_to)
      );

    -- Rule SEC_IMPOSSIBLE_TRAVEL: error, flagged. A successful login within an
    -- hour of another event by the same person from a different region.
    WITH region (country, region) AS (
        SELECT * FROM (
            VALUES
                ('US', 'Americas'), ('CA', 'Americas'), ('BR', 'Americas'),
                ('GB', 'EMEA'), ('IE', 'EMEA'), ('NL', 'EMEA'), ('DE', 'EMEA'),
                ('SG', 'APAC'), ('AU', 'APAC'), ('IN', 'APAC'), ('JP', 'APAC')
        ) AS lookup (country, region)
    ),
    pairs AS (
        SELECT
            later.event_id,
            later.employee_id,
            later.source_country AS later_country,
            later_region.region  AS later_region,
            earlier.source_country AS earlier_country,
            earlier_region.region  AS earlier_region,
            DATEDIFF(second, earlier.event_ts, later.event_ts) AS gap_seconds,
            ROW_NUMBER() OVER (
                PARTITION BY later.event_id
                ORDER BY DATEDIFF_BIG(microsecond, earlier.event_ts, later.event_ts)
            ) AS nearest
        FROM #access_source AS later
        JOIN #access_source AS earlier
          ON  earlier.employee_id = later.employee_id
          AND earlier.event_id <> later.event_id
          AND earlier.event_ts < later.event_ts
          AND later.event_ts <= DATEADD(hour, 1, earlier.event_ts)
        JOIN region AS later_region ON later_region.country = later.source_country
        JOIN region AS earlier_region ON earlier_region.country = earlier.source_country
        WHERE later.employee_id IS NOT NULL
          AND later.action = 'LOGIN' AND later.result = 'SUCCESS'
          AND later_region.region <> earlier_region.region
    )
    INSERT INTO warehouse.dq_exception (
        run_id, dataset, rule_code, severity, disposition, target_key, detail, detected_at
    )
    SELECT
        @run_id, 'sec_access_event', 'SEC_IMPOSSIBLE_TRAVEL', 'error', 'flagged',
        event_id,
        CONCAT(employee_id, ' logged in from ', later_country, ' (', later_region, ') ',
               gap_seconds / 60.0, ' minute(s) after an event from ', earlier_country,
               ' (', earlier_region, ')'),
        SYSUTCDATETIME()
    FROM pairs
    WHERE nearest = 1;

    TRUNCATE TABLE warehouse.fact_access_event;

    INSERT INTO warehouse.fact_access_event (
        event_id, employee_id, employee_key, department_key, date_key, event_ts,
        system, action, resource, source_ip, source_country, result, mfa_used
    )
    SELECT
        source.event_id,
        source.employee_id,
        -- Falls back to the latest version, so a post-termination login still
        -- points at the actual person (see the Postgres transform).
        COALESCE(employee_as_of.employee_key, employee_latest.employee_key, -1),
        COALESCE(department.department_key, -1),
        warehouse.to_date_key(CAST(source.event_ts AS date)),
        source.event_ts,
        source.system,
        source.action,
        source.resource,
        source.source_ip,
        source.source_country,
        source.result,
        source.mfa_used
    FROM #access_source AS source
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
