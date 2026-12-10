-- The ten facts, ported from warehouse/sql/004_warehouse_facts.sql: same
-- grain, keys and measures. Postgres declared every foreign key DEFERRABLE
-- INITIALLY DEFERRED so that a build could delete a dimension row and reload
-- the facts pointing at it inside one transaction. Fabric enforces no foreign
-- key at all, so the same guarantee, "by commit, every fact key resolves", is
-- checked by warehouse.usp_assert_invariants at the end of the build's
-- transaction instead (D-039). The declarations below still matter: Power BI
-- and the query optimiser read them.

CREATE TABLE warehouse.fact_compensation (
    compensation_id     varchar(64)  NOT NULL,
    employee_key        bigint       NOT NULL,
    date_key            int          NOT NULL,
    pay_grade           varchar(16),
    annual_salary_usd   decimal(12, 2),
    bonus_target_pct    decimal(5, 4),
    equity_units        int,
    currency            varchar(8),
    change_reason       varchar(256)
);

CREATE TABLE warehouse.fact_performance_review (
    review_id              varchar(64)  NOT NULL,
    employee_key           bigint       NOT NULL,
    reviewer_employee_key  bigint,
    date_key               int          NOT NULL,
    review_period          varchar(32),
    rating                 smallint,
    rating_label           varchar(64),
    promotion_recommended  bit
);

CREATE TABLE warehouse.fact_subscription (
    subscription_id     varchar(64)  NOT NULL,
    account_key         bigint       NOT NULL,
    product_key         bigint       NOT NULL,
    start_date_key      int          NOT NULL,
    end_date_key        int,
    seats               int,
    arr_usd             decimal(12, 2),
    billing_frequency   varchar(32)
);

-- subscription_id is a degenerate reference, not a key to fact_subscription.
CREATE TABLE warehouse.fact_invoice (
    invoice_id        varchar(64)  NOT NULL,
    account_key       bigint       NOT NULL,
    subscription_id   varchar(64),
    issue_date_key    int          NOT NULL,
    due_date_key      int          NOT NULL,
    paid_date_key     int,
    amount_usd        decimal(12, 2),
    currency          varchar(8),
    status            varchar(32)
);

CREATE TABLE warehouse.fact_opportunity (
    opportunity_id     varchar(64)  NOT NULL,
    account_key        bigint       NOT NULL,
    owner_employee_key bigint       NOT NULL,
    product_key        bigint       NOT NULL,
    created_date_key   int          NOT NULL,
    close_date_key     int,
    opportunity_type   varchar(64),
    stage              varchar(64),
    amount_usd         decimal(12, 2),
    probability_pct    smallint,
    is_won             bit
);

-- No primary key of its own: the grain (date, account, product) is the key.
CREATE TABLE warehouse.fact_usage_daily (
    date_key         int     NOT NULL,
    account_key      bigint  NOT NULL,
    product_key      bigint  NOT NULL,
    active_users     int,
    sessions         int,
    api_calls        int,
    storage_gb       decimal(12, 3),
    avg_latency_ms   int,
    error_count      int
);

CREATE TABLE warehouse.fact_ai_usage (
    event_id            varchar(64)  NOT NULL,
    employee_id         varchar(64)  NOT NULL,
    employee_key        bigint       NOT NULL,
    department_key      bigint       NOT NULL,
    date_key            int          NOT NULL,
    event_ts            datetime2(6) NOT NULL,
    model               varchar(64),
    feature             varchar(64),
    prompt_tokens       int,
    completion_tokens   int,
    cost_usd            decimal(14, 6),
    latency_ms          int,
    flagged_by_policy   bit
);

CREATE TABLE warehouse.fact_access_event (
    event_id          varchar(64)  NOT NULL,
    employee_id       varchar(64),            -- NULL: SEC_MISSING_ACTOR
    employee_key      bigint       NOT NULL,
    department_key    bigint       NOT NULL,
    date_key          int          NOT NULL,
    event_ts          datetime2(6) NOT NULL,
    system            varchar(64),
    action            varchar(64),
    resource          varchar(256),
    source_ip         varchar(64),
    source_country    varchar(8),
    result            varchar(32),
    mfa_used          bit
);

CREATE TABLE warehouse.fact_gl_actual (
    actual_id                varchar(64)  NOT NULL,
    department_key           bigint       NOT NULL,
    date_key                 int          NOT NULL,
    fiscal_period            varchar(16),
    gl_account               varchar(32),
    gl_account_name          varchar(256),
    amount_usd               decimal(14, 2),
    vendor                   varchar(256),
    description              varchar(1024),
    posted_by_employee_key   bigint       NOT NULL
);

CREATE TABLE warehouse.fact_budget (
    budget_id                 varchar(64)  NOT NULL,
    department_key            bigint       NOT NULL,
    fiscal_period             varchar(16),
    fiscal_year               smallint,
    fiscal_quarter            smallint,
    gl_account                varchar(32),
    gl_account_name           varchar(256),
    budget_usd                decimal(14, 2),
    approved_by_employee_key  bigint       NOT NULL,
    approved_date_key         int
);

-- --------------------------------------------------------------------------
-- Declared keys (NOT ENFORCED; see the header)
-- --------------------------------------------------------------------------

ALTER TABLE warehouse.fact_compensation ADD CONSTRAINT pk_fact_compensation PRIMARY KEY NONCLUSTERED (compensation_id) NOT ENFORCED;
ALTER TABLE warehouse.fact_compensation ADD CONSTRAINT fk_fact_compensation_employee FOREIGN KEY (employee_key) REFERENCES warehouse.dim_employee (employee_key) NOT ENFORCED;
ALTER TABLE warehouse.fact_compensation ADD CONSTRAINT fk_fact_compensation_date FOREIGN KEY (date_key) REFERENCES warehouse.dim_date (date_key) NOT ENFORCED;

ALTER TABLE warehouse.fact_performance_review ADD CONSTRAINT pk_fact_performance_review PRIMARY KEY NONCLUSTERED (review_id) NOT ENFORCED;
ALTER TABLE warehouse.fact_performance_review ADD CONSTRAINT fk_fact_performance_review_employee FOREIGN KEY (employee_key) REFERENCES warehouse.dim_employee (employee_key) NOT ENFORCED;
ALTER TABLE warehouse.fact_performance_review ADD CONSTRAINT fk_fact_performance_review_reviewer FOREIGN KEY (reviewer_employee_key) REFERENCES warehouse.dim_employee (employee_key) NOT ENFORCED;
ALTER TABLE warehouse.fact_performance_review ADD CONSTRAINT fk_fact_performance_review_date FOREIGN KEY (date_key) REFERENCES warehouse.dim_date (date_key) NOT ENFORCED;

ALTER TABLE warehouse.fact_subscription ADD CONSTRAINT pk_fact_subscription PRIMARY KEY NONCLUSTERED (subscription_id) NOT ENFORCED;
ALTER TABLE warehouse.fact_subscription ADD CONSTRAINT fk_fact_subscription_account FOREIGN KEY (account_key) REFERENCES warehouse.dim_account (account_key) NOT ENFORCED;
ALTER TABLE warehouse.fact_subscription ADD CONSTRAINT fk_fact_subscription_product FOREIGN KEY (product_key) REFERENCES warehouse.dim_product (product_key) NOT ENFORCED;
ALTER TABLE warehouse.fact_subscription ADD CONSTRAINT fk_fact_subscription_start FOREIGN KEY (start_date_key) REFERENCES warehouse.dim_date (date_key) NOT ENFORCED;
ALTER TABLE warehouse.fact_subscription ADD CONSTRAINT fk_fact_subscription_end FOREIGN KEY (end_date_key) REFERENCES warehouse.dim_date (date_key) NOT ENFORCED;

ALTER TABLE warehouse.fact_invoice ADD CONSTRAINT pk_fact_invoice PRIMARY KEY NONCLUSTERED (invoice_id) NOT ENFORCED;
ALTER TABLE warehouse.fact_invoice ADD CONSTRAINT fk_fact_invoice_account FOREIGN KEY (account_key) REFERENCES warehouse.dim_account (account_key) NOT ENFORCED;
ALTER TABLE warehouse.fact_invoice ADD CONSTRAINT fk_fact_invoice_issue FOREIGN KEY (issue_date_key) REFERENCES warehouse.dim_date (date_key) NOT ENFORCED;
ALTER TABLE warehouse.fact_invoice ADD CONSTRAINT fk_fact_invoice_due FOREIGN KEY (due_date_key) REFERENCES warehouse.dim_date (date_key) NOT ENFORCED;
ALTER TABLE warehouse.fact_invoice ADD CONSTRAINT fk_fact_invoice_paid FOREIGN KEY (paid_date_key) REFERENCES warehouse.dim_date (date_key) NOT ENFORCED;

ALTER TABLE warehouse.fact_opportunity ADD CONSTRAINT pk_fact_opportunity PRIMARY KEY NONCLUSTERED (opportunity_id) NOT ENFORCED;
ALTER TABLE warehouse.fact_opportunity ADD CONSTRAINT fk_fact_opportunity_account FOREIGN KEY (account_key) REFERENCES warehouse.dim_account (account_key) NOT ENFORCED;
ALTER TABLE warehouse.fact_opportunity ADD CONSTRAINT fk_fact_opportunity_owner FOREIGN KEY (owner_employee_key) REFERENCES warehouse.dim_employee (employee_key) NOT ENFORCED;
ALTER TABLE warehouse.fact_opportunity ADD CONSTRAINT fk_fact_opportunity_product FOREIGN KEY (product_key) REFERENCES warehouse.dim_product (product_key) NOT ENFORCED;
ALTER TABLE warehouse.fact_opportunity ADD CONSTRAINT fk_fact_opportunity_created FOREIGN KEY (created_date_key) REFERENCES warehouse.dim_date (date_key) NOT ENFORCED;
ALTER TABLE warehouse.fact_opportunity ADD CONSTRAINT fk_fact_opportunity_close FOREIGN KEY (close_date_key) REFERENCES warehouse.dim_date (date_key) NOT ENFORCED;

ALTER TABLE warehouse.fact_usage_daily ADD CONSTRAINT pk_fact_usage_daily PRIMARY KEY NONCLUSTERED (date_key, account_key, product_key) NOT ENFORCED;
ALTER TABLE warehouse.fact_usage_daily ADD CONSTRAINT fk_fact_usage_daily_date FOREIGN KEY (date_key) REFERENCES warehouse.dim_date (date_key) NOT ENFORCED;
ALTER TABLE warehouse.fact_usage_daily ADD CONSTRAINT fk_fact_usage_daily_account FOREIGN KEY (account_key) REFERENCES warehouse.dim_account (account_key) NOT ENFORCED;
ALTER TABLE warehouse.fact_usage_daily ADD CONSTRAINT fk_fact_usage_daily_product FOREIGN KEY (product_key) REFERENCES warehouse.dim_product (product_key) NOT ENFORCED;

ALTER TABLE warehouse.fact_ai_usage ADD CONSTRAINT pk_fact_ai_usage PRIMARY KEY NONCLUSTERED (event_id) NOT ENFORCED;
ALTER TABLE warehouse.fact_ai_usage ADD CONSTRAINT fk_fact_ai_usage_employee FOREIGN KEY (employee_key) REFERENCES warehouse.dim_employee (employee_key) NOT ENFORCED;
ALTER TABLE warehouse.fact_ai_usage ADD CONSTRAINT fk_fact_ai_usage_department FOREIGN KEY (department_key) REFERENCES warehouse.dim_department (department_key) NOT ENFORCED;
ALTER TABLE warehouse.fact_ai_usage ADD CONSTRAINT fk_fact_ai_usage_date FOREIGN KEY (date_key) REFERENCES warehouse.dim_date (date_key) NOT ENFORCED;

ALTER TABLE warehouse.fact_access_event ADD CONSTRAINT pk_fact_access_event PRIMARY KEY NONCLUSTERED (event_id) NOT ENFORCED;
ALTER TABLE warehouse.fact_access_event ADD CONSTRAINT fk_fact_access_event_employee FOREIGN KEY (employee_key) REFERENCES warehouse.dim_employee (employee_key) NOT ENFORCED;
ALTER TABLE warehouse.fact_access_event ADD CONSTRAINT fk_fact_access_event_department FOREIGN KEY (department_key) REFERENCES warehouse.dim_department (department_key) NOT ENFORCED;
ALTER TABLE warehouse.fact_access_event ADD CONSTRAINT fk_fact_access_event_date FOREIGN KEY (date_key) REFERENCES warehouse.dim_date (date_key) NOT ENFORCED;

ALTER TABLE warehouse.fact_gl_actual ADD CONSTRAINT pk_fact_gl_actual PRIMARY KEY NONCLUSTERED (actual_id) NOT ENFORCED;
ALTER TABLE warehouse.fact_gl_actual ADD CONSTRAINT fk_fact_gl_actual_department FOREIGN KEY (department_key) REFERENCES warehouse.dim_department (department_key) NOT ENFORCED;
ALTER TABLE warehouse.fact_gl_actual ADD CONSTRAINT fk_fact_gl_actual_date FOREIGN KEY (date_key) REFERENCES warehouse.dim_date (date_key) NOT ENFORCED;
ALTER TABLE warehouse.fact_gl_actual ADD CONSTRAINT fk_fact_gl_actual_posted_by FOREIGN KEY (posted_by_employee_key) REFERENCES warehouse.dim_employee (employee_key) NOT ENFORCED;

ALTER TABLE warehouse.fact_budget ADD CONSTRAINT pk_fact_budget PRIMARY KEY NONCLUSTERED (budget_id) NOT ENFORCED;
ALTER TABLE warehouse.fact_budget ADD CONSTRAINT fk_fact_budget_department FOREIGN KEY (department_key) REFERENCES warehouse.dim_department (department_key) NOT ENFORCED;
ALTER TABLE warehouse.fact_budget ADD CONSTRAINT fk_fact_budget_approver FOREIGN KEY (approved_by_employee_key) REFERENCES warehouse.dim_employee (employee_key) NOT ENFORCED;
ALTER TABLE warehouse.fact_budget ADD CONSTRAINT fk_fact_budget_approved_date FOREIGN KEY (approved_date_key) REFERENCES warehouse.dim_date (date_key) NOT ENFORCED;
