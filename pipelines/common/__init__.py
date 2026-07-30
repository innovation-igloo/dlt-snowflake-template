"""Shared code used by both the batch runner and the CDC subsystem.

Keeps mode-agnostic helpers (structured logging, Snowflake connection/SPCS
detection) in one place so `pipelines.cdc` never has to import from
`pipelines.batch` and vice versa.
"""
