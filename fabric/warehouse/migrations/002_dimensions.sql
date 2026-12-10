-- Conformed dimensions and the data-quality bookkeeping, ported from
-- warehouse/sql/003_warehouse_dimensions.sql. The comments there explain the
-- model; the comments here explain only what Fabric Warehouse changes.
--
-- What Fabric changes, all confirmed by probing a live warehouse before this
-- file was written (docs/BUILD_LOG.md):
--
-- * No `text` or `nvarchar`: `varchar(n)` under the warehouse's UTF-8
--   collation (Latin1_General_100_BIN2_UTF8, case-sensitive like Postgres's
--   default equality). Lengths are generous; an over-long value fails the
--   insert loudly rather than truncating.
-- * No DEFAULT, no CHECK, no indexes. Defaults are written by the procedures.
-- * PRIMARY KEY / UNIQUE / FOREIGN KEY only as NONCLUSTERED ... NOT ENFORCED:
--   metadata for the optimiser and for tools, not a guarantee (a duplicate
--   primary key inserts without error, checked live). The guarantees
--   Postgres enforced (unique keys, no overlapping SCD2 span, one current
--   version, every foreign key resolving) are asserted instead by
--   warehouse.usp_assert_invariants at the end of every build, inside the
--   build's transaction, so a violation rolls the whole build back (D-039).
-- * IDENTITY must be bigint, and its values are large and not sequential
--   (Fabric hands out ranges per compute node). Surrogate keys are opaque, so
--   that changes nothing downstream. Explicit -1 keys for the unknown members
--   go in under SET IDENTITY_INSERT, which Fabric supports.

-- --------------------------------------------------------------------------
-- Transform bookkeeping and data quality
-- --------------------------------------------------------------------------

-- run_id is assigned by usp_build as max + 1 inside the build's transaction
-- rather than by IDENTITY: there is one writer, and a small readable number
-- is worth more here than a generated one.
CREATE TABLE warehouse.transform_run (
    run_id          bigint       NOT NULL,
    started_at      datetime2(6) NOT NULL,
    finished_at     datetime2(6),
    source_seed     bigint,
    source_scale    varchar(16),
    source_as_of    date,
    status          varchar(16)  NOT NULL   -- running | succeeded
);

ALTER TABLE warehouse.transform_run
    ADD CONSTRAINT pk_transform_run PRIMARY KEY NONCLUSTERED (run_id) NOT ENFORCED;

-- Dispositions as in Postgres: rejected | repaired | flagged.
CREATE TABLE warehouse.dq_exception (
    exception_id    bigint IDENTITY,
    run_id          bigint        NOT NULL,
    dataset         varchar(64)   NOT NULL,
    rule_code       varchar(64)   NOT NULL,
    severity        varchar(16)   NOT NULL,   -- error | warning
    disposition     varchar(16)   NOT NULL,
    -- The source row's primary key, components joined by '|': the contract
    -- the defect-manifest scoring depends on, identical to Postgres's.
    target_key      varchar(256)  NOT NULL,
    detail          varchar(1024) NOT NULL,
    detected_at     datetime2(6)  NOT NULL
);

ALTER TABLE warehouse.dq_exception
    ADD CONSTRAINT fk_dq_exception_run FOREIGN KEY (run_id)
    REFERENCES warehouse.transform_run (run_id) NOT ENFORCED;

-- --------------------------------------------------------------------------
-- dim_date
-- --------------------------------------------------------------------------

CREATE TABLE warehouse.dim_date (
    date_key        int          NOT NULL,   -- YYYYMMDD
    full_date       date         NOT NULL,
    year            smallint     NOT NULL,
    quarter         smallint     NOT NULL,
    month           smallint     NOT NULL,
    month_name      varchar(16)  NOT NULL,
    day_of_month    smallint     NOT NULL,
    day_of_week     smallint     NOT NULL,   -- 1 = Monday, ISO
    day_name        varchar(16)  NOT NULL,
    iso_week        smallint     NOT NULL,
    is_weekend      bit          NOT NULL,
    fiscal_period   varchar(16)  NOT NULL,
    fiscal_quarter  varchar(16)  NOT NULL,
    fiscal_year     smallint     NOT NULL
);

ALTER TABLE warehouse.dim_date
    ADD CONSTRAINT pk_dim_date PRIMARY KEY NONCLUSTERED (date_key) NOT ENFORCED;

-- --------------------------------------------------------------------------
-- dim_department
-- --------------------------------------------------------------------------

CREATE TABLE warehouse.dim_department (
    department_key  bigint IDENTITY,
    department_code varchar(64)  NOT NULL,
    department_name varchar(256) NOT NULL,
    cost_center     varchar(64)
);

ALTER TABLE warehouse.dim_department
    ADD CONSTRAINT pk_dim_department PRIMARY KEY NONCLUSTERED (department_key) NOT ENFORCED;
ALTER TABLE warehouse.dim_department
    ADD CONSTRAINT uq_dim_department_code UNIQUE NONCLUSTERED (department_code) NOT ENFORCED;

-- --------------------------------------------------------------------------
-- dim_employee (slowly changing, type 2)
-- --------------------------------------------------------------------------

CREATE TABLE warehouse.dim_employee (
    employee_key        bigint IDENTITY,
    employee_id         varchar(64)  NOT NULL,
    valid_from          date         NOT NULL,
    valid_to            date,                    -- exclusive; NULL means open-ended
    is_current          bit          NOT NULL,   -- latest version, not "still employed"
    first_name          varchar(256),
    last_name           varchar(256),
    full_name           varchar(512),
    work_email          varchar(256),
    region              varchar(64),
    location            varchar(256),
    department_code     varchar(64),
    department_name     varchar(256),
    job_level           smallint,
    job_title           varchar(256),
    manager_employee_id varchar(64),             -- NULL when the manager is not in the extract
    employment_type     varchar(64),
    change_reason       varchar(256),
    hire_date           date,
    termination_date    date,
    termination_reason  varchar(256)
);

ALTER TABLE warehouse.dim_employee
    ADD CONSTRAINT pk_dim_employee PRIMARY KEY NONCLUSTERED (employee_key) NOT ENFORCED;
ALTER TABLE warehouse.dim_employee
    ADD CONSTRAINT uq_dim_employee_version UNIQUE NONCLUSTERED (employee_id, valid_from) NOT ENFORCED;

-- --------------------------------------------------------------------------
-- dim_account (slowly changing, type 1)
-- --------------------------------------------------------------------------

CREATE TABLE warehouse.dim_account (
    account_key         bigint IDENTITY,
    account_id          varchar(64)  NOT NULL,
    account_name        varchar(256) NOT NULL,
    region              varchar(64),
    segment             varchar(64),
    industry            varchar(128),
    created_date        date,
    owner_employee_id   varchar(64),
    status              varchar(64),
    churn_date          date,
    is_active           bit          NOT NULL
);

ALTER TABLE warehouse.dim_account
    ADD CONSTRAINT pk_dim_account PRIMARY KEY NONCLUSTERED (account_key) NOT ENFORCED;
ALTER TABLE warehouse.dim_account
    ADD CONSTRAINT uq_dim_account_id UNIQUE NONCLUSTERED (account_id) NOT ENFORCED;

-- --------------------------------------------------------------------------
-- dim_product
-- --------------------------------------------------------------------------

CREATE TABLE warehouse.dim_product (
    product_key     bigint IDENTITY,
    product_code    varchar(64)  NOT NULL,
    product_name    varchar(256) NOT NULL
);

ALTER TABLE warehouse.dim_product
    ADD CONSTRAINT pk_dim_product PRIMARY KEY NONCLUSTERED (product_key) NOT ENFORCED;
ALTER TABLE warehouse.dim_product
    ADD CONSTRAINT uq_dim_product_code UNIQUE NONCLUSTERED (product_code) NOT ENFORCED;

-- --------------------------------------------------------------------------
-- Unknown members (key -1), see warehouse/sql/004_warehouse_facts.sql
-- --------------------------------------------------------------------------

-- IDENTITY_INSERT can be ON for one table per session at a time, and while
-- it is ON every insert must supply the key, so each is switched off again
-- straight away.
SET IDENTITY_INSERT warehouse.dim_department ON;
INSERT INTO warehouse.dim_department (department_key, department_code, department_name, cost_center)
VALUES (-1, 'UNKNOWN', 'Unknown Department', NULL);
SET IDENTITY_INSERT warehouse.dim_department OFF;

SET IDENTITY_INSERT warehouse.dim_employee ON;
INSERT INTO warehouse.dim_employee (employee_key, employee_id, valid_from, valid_to, is_current, full_name)
VALUES (-1, 'UNKNOWN', '1900-01-01', NULL, 1, 'Unknown Employee');
SET IDENTITY_INSERT warehouse.dim_employee OFF;

SET IDENTITY_INSERT warehouse.dim_account ON;
INSERT INTO warehouse.dim_account (account_key, account_id, account_name, is_active)
VALUES (-1, 'UNKNOWN', 'Unknown Account', 0);
SET IDENTITY_INSERT warehouse.dim_account OFF;

SET IDENTITY_INSERT warehouse.dim_product ON;
INSERT INTO warehouse.dim_product (product_key, product_code, product_name)
VALUES (-1, 'UNKNOWN', 'Unknown Product');
SET IDENTITY_INSERT warehouse.dim_product OFF;
