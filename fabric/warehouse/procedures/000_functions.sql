-- Scalar functions the procedures share: pure expressions over their
-- arguments, one RETURN each, so the engine can inline them.
--
-- Deliberately absent: employee_key_as_of and employee_key_best, the two
-- point-in-time lookup functions the Postgres and Databricks ports have. They
-- were here first, written as scalar functions with a correlated TOP 1 query
-- inside, and the first full build spent over ten minutes on one 520,000-row
-- fact insert before it was stopped: Fabric evaluated the lookup row by row
-- instead of turning it into a join. The procedures now join dim_employee
-- twice instead, once for the version in force on the date and once for the
-- current (latest) version, and take COALESCE(in force, latest, -1): the same
-- contract, as a set operation (D-040).

-- YYYYMMDD integer key for dim_date; NULL in, NULL out (so a nullable date
-- column needs no CASE around the call, unlike the Postgres transforms).
CREATE OR ALTER FUNCTION warehouse.to_date_key (@day date)
RETURNS int
AS
BEGIN
    RETURN CONVERT(int, CONVERT(char(8), @day, 112));
END;
GO

-- 'FY2026-M03': mirrors intus_gen.fiscal.period_for (fiscal year = calendar
-- year). Used by dim_date and by the FIN_CLOSED_PERIOD_POSTING rule, so the
-- two cannot disagree.
CREATE OR ALTER FUNCTION warehouse.fiscal_period (@day date)
RETURNS varchar(16)
AS
BEGIN
    RETURN CONCAT('FY', YEAR(@day), '-M', RIGHT(CONCAT('0', MONTH(@day)), 2));
END;
