-- fact_subscription: defect-free at the source. Port of
-- warehouse/transform/80_fact_subscription.sql.

CREATE OR ALTER PROCEDURE warehouse.usp_080_fact_subscription
AS
BEGIN
    TRUNCATE TABLE warehouse.fact_subscription;

    INSERT INTO warehouse.fact_subscription (
        subscription_id, account_key, product_key, start_date_key, end_date_key,
        seats, arr_usd, billing_frequency
    )
    SELECT
        source.subscription_id,
        COALESCE(account.account_key, -1),
        COALESCE(product.product_key, -1),
        warehouse.to_date_key(source.start_date),
        warehouse.to_date_key(source.end_date),
        source.seats,
        source.arr_usd,
        NULLIF(source.billing_frequency, '')
    FROM lh_intus.silver.crm_subscription AS source
    LEFT JOIN warehouse.dim_account AS account ON account.account_id = source.account_id
    LEFT JOIN warehouse.dim_product AS product ON product.product_code = source.product_code;
END;
