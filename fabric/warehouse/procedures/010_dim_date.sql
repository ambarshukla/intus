-- dim_date: generated, not derived; port of warehouse/transform/10_dim_date.sql.
-- Same range (2010-2035, D-015) and idempotent the same way: only dates not
-- already present are inserted, and a date's attributes never change.
--
-- Month and day names come from CHOOSE rather than DATENAME, whose output
-- follows the session's SET LANGUAGE. A join column must not depend on who
-- is connected (the Postgres transform makes the same point about to_char).

CREATE OR ALTER PROCEDURE warehouse.usp_010_dim_date
AS
BEGIN
    WITH days AS (
        SELECT
            day,
            -- ISO day of week, 1 = Monday, whatever SET DATEFIRST says.
            (DATEPART(weekday, day) + @@DATEFIRST - 2) % 7 + 1 AS iso_dow
        FROM (
            SELECT DATEADD(day, value, CAST('2010-01-01' AS date)) AS day
            FROM GENERATE_SERIES(0, DATEDIFF(day, '2010-01-01', '2035-12-31'))
        ) AS series
    )
    INSERT INTO warehouse.dim_date (
        date_key, full_date, year, quarter, month, month_name,
        day_of_month, day_of_week, day_name, iso_week, is_weekend,
        fiscal_period, fiscal_quarter, fiscal_year
    )
    SELECT
        warehouse.to_date_key(day),
        day,
        YEAR(day),
        DATEPART(quarter, day),
        MONTH(day),
        CHOOSE(MONTH(day), 'January', 'February', 'March', 'April', 'May', 'June',
               'July', 'August', 'September', 'October', 'November', 'December'),
        DAY(day),
        iso_dow,
        CHOOSE(iso_dow, 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday',
               'Saturday', 'Sunday'),
        DATEPART(iso_week, day),
        CASE WHEN iso_dow >= 6 THEN 1 ELSE 0 END,
        warehouse.fiscal_period(day),
        CONCAT('FY', YEAR(day), '-Q', DATEPART(quarter, day)),
        YEAR(day)
    FROM days
    WHERE NOT EXISTS (
        SELECT 1 FROM warehouse.dim_date AS existing
        WHERE existing.date_key = warehouse.to_date_key(days.day)
    );
END;
