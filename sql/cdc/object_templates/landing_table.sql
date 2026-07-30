-- Landing table: append-only change log. Fill in business columns to match the source,
-- then the 4 contract columns. Create as the role that owns the target schema.
-- _landed_at uses SYSDATE() (UTC) — do NOT use CURRENT_TIMESTAMP() (per-batch, account-local).

CREATE OR REPLACE TABLE {{database}}.{{schema}}.{{landing_table}} (
    -- >>> business columns (match source table) <<<
    id              NUMBER,
    -- ... add the rest of the source columns here ...

    -- >>> standard CDC contract columns <<<
    _cdc_op         VARCHAR,        -- 'I' | 'U' | 'D'
    _deleted        BOOLEAN,        -- TRUE on delete
    _cdc_seq        NUMBER,         -- ordering key (latest wins)
    _cdc_read_at    TIMESTAMP_NTZ,  -- UTC capture time
    _landed_at      TIMESTAMP_NTZ DEFAULT SYSDATE()
);
