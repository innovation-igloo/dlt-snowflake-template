"""Batch dlt ingestion — the registry-driven runner for scheduled loads.

Peer to pipelines.cdc (continuous streaming). Everything here is about
run-to-completion dlt pipelines defined in batch/registry.yml, executed by
run.py and (in Snowflake) fired by cron Tasks. Shared helpers live in
pipelines.common.
"""
