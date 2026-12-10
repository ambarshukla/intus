-- Halcyon's CRM system of record, on Azure SQL Database.
--
-- The four CRM datasets live here as an operational database would hold them:
-- typed columns, nullable where the business allows a gap. Fabric mirrors
-- this database into OneLake, and bronze reads the mirrored tables instead of
-- CSV files (D-043).
--
-- Deliberately NO primary or foreign keys, the way the source CRM behaves in
-- this scenario: two seeded defects are a verbatim duplicate account and
-- opportunities pointing at accounts that do not exist, and the point is that
-- the warehouse detects them downstream. A key here would make them
-- unrepresentable, and the data-quality score would be measuring the loader.
-- Every table is a heap without a primary key; Fabric mirroring supports that.
--
-- Rerunnable: each table is dropped and recreated, then reloaded.

IF SCHEMA_ID('crm') IS NULL EXEC ('CREATE SCHEMA crm');
GO

DROP TABLE IF EXISTS crm.crm_account;
CREATE TABLE crm.crm_account (
    account_id          varchar(16)  NOT NULL,
    account_name        varchar(200) NOT NULL,
    region              varchar(16)  NOT NULL,
    segment             varchar(32)  NOT NULL,
    industry            varchar(64)  NOT NULL,
    created_date        date         NOT NULL,
    owner_employee_id   varchar(16)  NOT NULL,
    status              varchar(16)  NOT NULL,
    churn_date          date         NULL
);
GO

DROP TABLE IF EXISTS crm.crm_subscription;
CREATE TABLE crm.crm_subscription (
    subscription_id     varchar(16)  NOT NULL,
    account_id          varchar(16)  NOT NULL,
    product_code        varchar(32)  NOT NULL,
    product_name        varchar(100) NOT NULL,
    start_date          date         NOT NULL,
    end_date            date         NULL,
    seats               int          NOT NULL,
    arr_usd             bigint       NOT NULL,
    billing_frequency   varchar(16)  NOT NULL
);
GO

DROP TABLE IF EXISTS crm.crm_opportunity;
CREATE TABLE crm.crm_opportunity (
    opportunity_id      varchar(16)  NOT NULL,
    account_id          varchar(16)  NOT NULL,
    owner_employee_id   varchar(16)  NOT NULL,
    product_code        varchar(32)  NOT NULL,
    opportunity_type    varchar(32)  NOT NULL,
    created_date        date         NOT NULL,
    close_date          date         NULL,
    stage               varchar(32)  NOT NULL,
    amount_usd          bigint       NOT NULL,
    probability_pct     int          NOT NULL,
    is_won              bit          NULL
);
GO

DROP TABLE IF EXISTS crm.crm_invoice;
CREATE TABLE crm.crm_invoice (
    invoice_id          varchar(16)  NOT NULL,
    account_id          varchar(16)  NOT NULL,
    subscription_id     varchar(16)  NOT NULL,
    issue_date          date         NOT NULL,
    due_date            date         NOT NULL,
    paid_date           date         NULL,
    amount_usd          bigint       NOT NULL,
    currency            char(3)      NOT NULL,
    status              varchar(16)  NOT NULL
);
GO
