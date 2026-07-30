# Tuning: Freshness vs Efficiency (and an honest Openflow comparison)

## Latency model

End-to-end latency (source change → committed in the landing table) is dominated by the **flush
cadence**, not the tool:

```
latency ≈ commit_time (~2.5s on HPA) + flush_wait   (avg ≈ flush_interval/2, max ≈ flush_interval)
```

Measured on the verified MySQL path (500 changes/s, 10,000 rows/run, single-clock:
flush-confirmed walltime − source commit time; source clock ≈ client clock):

| `flush_interval_s` | P50 | P75 | P95 | Max |
|--------------------|-----|-----|-----|-----|
| 1s  | 3.3s | 3.7s | 4.3s | 4.7s |
| 5s  | 5.4s | 6.7s | 8.0s | 8.7s |
| 10s | 7.5s | 10.0s | 12.0s | 12.6s |
| 14s | 10.0s | 12.5s | 16.4s | 17.3s |

Fit: **P50 ≈ 2.6 + interval/2**, **Max ≈ 2.8 + interval**. The knob is `streaming.flush_interval_s`.

## The trade-off

| Flush cadence | Latency | Efficiency |
|---------------|---------|-----------|
| Short (≈1s) | Low | More, smaller commits → more API calls, smaller files, more micro-partitions to compact |
| Long (≈10–30s) | Higher | Larger batches → fewer commits, better file sizes, cheaper per row |

Pick the largest interval that still meets the freshness SLO. The **Dynamic Table** `target_lag` adds
separately on top of the landing latency for the *merged* current-state table — lower it only if
consumers read the merged table and need it fresher.

## Honest comparison to Openflow

Openflow (NiFi-based) and this dlt+SDK approach **both write through Snowpipe Streaming**, so at a
matched flush cadence their latency is comparable. In one measured run the dlt path showed ~3.5s vs
Openflow's ~14–16s — but that gap was a **tuning artifact** (dlt flushing at 1s vs Openflow at its
~14s default), not a capability difference. At a matched ~14s cadence the dlt path measured P50 ~10s /
P75 ~12.5s — the same neighborhood as Openflow (Openflow sits a few seconds higher due to NiFi
orchestration overhead on top of the streaming commit).

**Fair framing for clients:**
- Latency: **comparable** when tuned the same; both bounded by the ~1s HPA floor.
- The real differentiators are **operational**, not latency:
  - **Openflow** — managed, GA, deletes + schema-evolution built in, less to run.
  - **dlt + Snowpipe Streaming (this skill)** — code-first and in git, multi-source under one
    pattern, no NiFi to learn — but you own the streaming service, channel recovery, and the
    downstream merge.

Do **not** market this as "faster than Openflow." Market it as: *a code-first, NiFi-free CDC pattern
with latency on par with Openflow, that clients fully control.*

## Measurement gotchas
- A landing column `DEFAULT CURRENT_TIMESTAMP()` is evaluated **per batch** and in **account-local
  time** → unreliable for per-row latency (can even read *before* capture). Use `SYSDATE()` (UTC) for
  the landing default, and measure latency **client-side** (flush-confirmed walltime − `_cdc_read_at`),
  as `streaming_writer.py` does.
- Compare on a **single clock**. Cross-system diffs (source vs Snowflake) are only valid if the clocks
  agree — verify skew before trusting them.
