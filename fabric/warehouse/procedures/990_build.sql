-- The whole build, in one transaction: port of what intus_warehouse.transform
-- does from Python for Postgres. Living in the warehouse as a procedure means
-- anything that can call a stored procedure can run the build (the CLI, a
-- Fabric pipeline's stored-procedure activity, a schedule), with no runner
-- process holding the transaction open from outside.
--
-- A half-built star schema is never visible: dimensions, facts, exceptions
-- and the run record commit together after usp_assert_invariants passes, or
-- not at all. A failed build therefore leaves no transform_run row (Postgres
-- recorded 'failed'); the error itself goes back to the caller.
--
-- Step order is the Postgres transform order: dimensions before facts, and
-- 080 (subscriptions) before 090 (invoices).

CREATE OR ALTER PROCEDURE warehouse.usp_build
    @source_seed  bigint      = NULL,
    @source_scale varchar(16) = NULL,
    @source_as_of date        = NULL
AS
BEGIN
    -- No SET XACT_ABORT: Fabric refuses it. The CATCH block does its job,
    -- rolling back on any error before re-raising it.
    SET NOCOUNT ON;

    BEGIN TRY
        BEGIN TRANSACTION;

        DECLARE @run_id bigint = (SELECT COALESCE(MAX(run_id), 0) + 1 FROM warehouse.transform_run);

        INSERT INTO warehouse.transform_run (
            run_id, started_at, finished_at, source_seed, source_scale, source_as_of, status
        )
        VALUES (@run_id, SYSUTCDATETIME(), NULL, @source_seed, @source_scale, @source_as_of, 'running');

        EXEC warehouse.usp_010_dim_date;
        EXEC warehouse.usp_020_dim_department;
        EXEC warehouse.usp_030_dim_employee @run_id = @run_id;
        EXEC warehouse.usp_040_dim_account @run_id = @run_id;
        EXEC warehouse.usp_050_dim_product;
        EXEC warehouse.usp_060_fact_compensation @run_id = @run_id;
        EXEC warehouse.usp_070_fact_performance_review;
        EXEC warehouse.usp_080_fact_subscription;
        EXEC warehouse.usp_090_fact_invoice @run_id = @run_id;
        EXEC warehouse.usp_100_fact_opportunity @run_id = @run_id;
        EXEC warehouse.usp_110_fact_usage_daily @run_id = @run_id;
        EXEC warehouse.usp_120_fact_ai_usage @run_id = @run_id;
        EXEC warehouse.usp_130_fact_access_event @run_id = @run_id;
        EXEC warehouse.usp_140_fact_gl_actual @run_id = @run_id;
        EXEC warehouse.usp_150_fact_budget @run_id = @run_id;

        EXEC warehouse.usp_assert_invariants;

        UPDATE warehouse.transform_run
        SET status = 'succeeded', finished_at = SYSUTCDATETIME()
        WHERE run_id = @run_id;

        COMMIT TRANSACTION;

        SELECT
            @run_id AS run_id,
            (SELECT COUNT(*) FROM warehouse.dq_exception WHERE run_id = @run_id) AS exceptions;
    END TRY
    BEGIN CATCH
        IF @@TRANCOUNT > 0
            ROLLBACK TRANSACTION;
        THROW;
    END CATCH;
END;
