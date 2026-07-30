"""CDC + Snowpipe Streaming subsystem — a peer to the batch dlt runner.

A code-first change-data-capture path that streams source changes into Snowflake
with sub-minute latency via the Snowpipe Streaming SDK (High-Performance
Architecture), then a Dynamic Table applies merge + delete downstream. It lives
alongside the batch pipeline runner (pipelines/run.py) and shares the same image,
Makefile, deploy, and observability, but keeps its own typed config (cdc_config.py)
because its execution model (a long-lived streaming loop) differs from batch runs.

Verified source: MySQL / Amazon RDS (binlog). The postgres_wal, sqlserver_cdc, and
generic_incremental adapters are unverified reference templates (see references/).
"""
