-- The warehouse half of the Fabric port: the same two schemas as the Postgres
-- warehouse (warehouse/sql/001_schemas.sql), minus `staging`. Staging's job,
-- landing the extract as text and casting it, is done by the lakehouse here:
-- bronze lands, silver types (D-037), and the procedures in ../procedures read
-- lh_intus.silver.* across databases.
--
-- Files in this folder are migrations: applied once each, in order, and
-- recorded in warehouse.schema_migration with their checksum, so an edited
-- migration is refused rather than silently skipped. Procedures and views are
-- not migrations; they are re-created on every deploy (CREATE OR ALTER).
--
-- Batches are separated by GO lines, the T-SQL client convention: CREATE
-- SCHEMA, CREATE PROCEDURE and CREATE VIEW must each start a batch.

CREATE SCHEMA warehouse;
GO

CREATE SCHEMA reporting;
GO

CREATE TABLE warehouse.schema_migration (
    version     varchar(16)  NOT NULL,
    name        varchar(128) NOT NULL,
    checksum    char(64)     NOT NULL,
    applied_at  datetime2(6) NOT NULL
);
