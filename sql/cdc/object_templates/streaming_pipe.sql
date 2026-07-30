-- HPA streaming pipe. The SDK opens channels against this pipe (config: snowflake.pipe).
-- Name must NOT end in the reserved '-STREAMING' suffix — use e.g. <TABLE>_CDC_PIPE.
-- Create as the role that OWNS the target schema (needs CREATE PIPE on the schema).

CREATE OR REPLACE PIPE {{database}}.{{schema}}.{{pipe}}
  AS COPY INTO {{database}}.{{schema}}.{{landing_table}}
     FROM TABLE (DATA_SOURCE (TYPE => 'STREAMING'))
     MATCH_BY_COLUMN_NAME = CASE_INSENSITIVE;

-- If a non-owning role runs the streaming client, grant it:
-- GRANT OPERATE, MONITOR ON PIPE {{database}}.{{schema}}.{{pipe}} TO ROLE {{role}};
-- GRANT INSERT ON TABLE {{database}}.{{schema}}.{{landing_table}} TO ROLE {{role}};
