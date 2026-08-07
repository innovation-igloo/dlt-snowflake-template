"""Relational batch ingestion -- run-to-completion loads from SQL databases.

Owns two things: the source types it claims (SUPPORTED_SOURCES) and how to build them
(build_source). Everything else comes from pipelines.common.

Peer to pipelines.api_batch (HTTP sources) and pipelines.cdc (continuous streaming).
Pipelines are declared in registries/*.yml and executed through pipelines/run.py, which
dispatches by source type.
"""
