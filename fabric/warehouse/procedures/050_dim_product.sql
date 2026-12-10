-- dim_product: one row per product code, one name per code (MAX makes that
-- rule explicit). Port of warehouse/transform/50_dim_product.sql.

CREATE OR ALTER PROCEDURE warehouse.usp_050_dim_product
AS
BEGIN
    MERGE INTO warehouse.dim_product AS target
    USING (
        SELECT product_code, MAX(product_name) AS product_name
        FROM lh_intus.silver.crm_subscription
        WHERE product_code IS NOT NULL AND product_code <> ''
        GROUP BY product_code
    ) AS source
    ON target.product_code = source.product_code

    WHEN MATCHED AND target.product_name IS DISTINCT FROM source.product_name
        THEN UPDATE SET product_name = source.product_name

    WHEN NOT MATCHED BY TARGET THEN
        INSERT (product_code, product_name)
        VALUES (source.product_code, source.product_name);
END;
