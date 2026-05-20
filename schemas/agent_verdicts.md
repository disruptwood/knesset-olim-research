# `verification_{codex,claude}.sqlite` + `agent_fixes_log_{codex,claude}.parquet`

Contracts for the LLM verification stage (direct-edit agents, two parallel
engines). For the design overview see
[`docs/verification.md`](../docs/verification.md).

The queue and audit log are split by engine: Codex and Claude operate on
disjoint task sets and write to separate SQLite databases and separate
audit Parquet files. Cross-engine locks are unnecessary because the files
are physically separate.

## Files

| | Codex | Claude |
| --- | --- | --- |
| Queue (SQLite, WAL) | `data/interim/verification_codex.sqlite` | `data/interim/verification_claude.sqlite` |
| Audit log (append-only Parquet) | `data/interim/agent_fixes_log_codex.parquet` | `data/interim/agent_fixes_log_claude.parquet` |
| Pre-LLM canonical backup | `data/interim/_pre_llm_backup_<datetime>/*.parquet` (single snapshot taken before either engine starts) | |

## Task distribution

| `record_type` | Owner | Canonical Parquet writer |
| --- | --- | --- |
| `bill` | Codex | `bills_classified.parquet` |
| `vote` | Codex | `votes_on_bills.parquet` (tone inherited from bills) |
| `quote` | Claude | `quotes_combined.parquet` |
| `anchor`, `int(record_id[0], 16) < 8` | Codex | `classified_codex.parquet` |
| `anchor`, `int(record_id[0], 16) >= 8` | Claude | `classified_claude.parquet` |
| `order` | Codex | `classified_codex.parquet` |

SHA1-derived `record_id`s are uniform → ≈50/50 split. The split is
deterministic so that rebuilding the queue (`--force`) produces the same
assignment.

## Writers and readers

Writers:

- `scripts/verify/41_build_queue.py` creates both SQLite databases and
  populates `tasks`.
- `scripts/verify/_claim_next_batch.py --engine E` atomically marks tasks
  `claimed` in one database.
- `scripts/verify/_claim_bills_batch.py --engine codex` does the same for
  a bill cluster (bill + its votes).
- `scripts/verify/_edit_record.py --engine E` mutates the canonical
  Parquet, appends to the audit log, and updates the task to `done`.
- `scripts/verify/_cleanup_unverified_votes.py --engine codex` marks
  orphaned vote tasks `cascade_excluded` once their bill is processed.
- `scripts/verify/_revert_fix.py --task-id X --engine E` reverts a change
  using the `old_row_json` snapshot.

Readers:

- The agent inspects records via `_show_record.py`, `_show_bill_text.py`,
  `_show_session_window.py`.
- The operator inspects audit logs via `_show_recent_fixes.py` (no
  `--engine` concatenates both).
- The export stage filters canonical files by `excluded_by_agent=False`
  and concatenates `classified_codex` and `classified_claude`.

## SQLite schema (identical in both databases)

```sql
CREATE TABLE tasks (
    task_id          TEXT PRIMARY KEY,
    record_type      TEXT NOT NULL,
    source_id        TEXT NOT NULL,
    bill_id          TEXT,
    session_id       TEXT,
    priority         INTEGER NOT NULL,
    status           TEXT NOT NULL,
    claimed_by       TEXT,
    claimed_at       TEXT,
    completed_at     TEXT,
    final_action     TEXT
);

CREATE INDEX idx_tasks_status_priority ON tasks(status, priority);
CREATE INDEX idx_tasks_record_type ON tasks(record_type, status);
CREATE INDEX idx_tasks_bill_id ON tasks(bill_id) WHERE bill_id IS NOT NULL;
CREATE INDEX idx_tasks_session_id ON tasks(session_id) WHERE session_id IS NOT NULL;
```

### Column meanings

| Column | Notes |
| --- | --- |
| `task_id` | `<record_type>:<source_id>`, e.g. `bill:2196875`, `vote:39255:30058`, `anchor:<record_id>`. |
| `source_id` | `bill_id` / `vote_id:person_id` / `_dedup_key` / `record_id` / `order_id`. |
| `bill_id` | Set on vote tasks for clustering with their bill in Phase 0a / Phase 1. |
| `session_id` | Set on anchor tasks (= `source_native_id` from `records.parquet`) so the cron can group anchors by session and load each session protocol once. |
| `priority` | 0 (highest) → 3 (lowest). |
| `status` | `pending` \| `claimed` \| `done` \| `escalated` \| `cascade_excluded`. |
| `claimed_by` | `codex-<unix-ts>` / `claude-<unix-ts>` / `manual-<unix-ts>`. |
| `final_action` | Last action seen by `_edit_record.py`. |

### Atomic claim (Phase 1 cron)

```sql
BEGIN IMMEDIATE;
  UPDATE tasks
     SET status='claimed', claimed_by=:uuid, claimed_at=datetime('now')
   WHERE task_id IN (
       SELECT task_id FROM tasks
        WHERE status='pending' AND record_type=:phase_record_type
        ORDER BY priority, session_id NULLS LAST, task_id
        LIMIT :batch_size
   );
COMMIT;
```

### Atomic claim (Phase 0a / bill cluster)

```sql
BEGIN IMMEDIATE;
  UPDATE tasks
     SET status='claimed', claimed_by=:uuid, claimed_at=datetime('now')
   WHERE bill_id=:bill_id
     AND status='pending';
COMMIT;
```

Picks up the bill plus all its votes at once.

### Priorities

| Priority | Meaning |
| --- | --- |
| 0 | New records without a manual decision. |
| 1 | `manual_decision='keep'` — fast sanity check. |
| 2 | `manual_decision='edit'` — verify the manual edit. |
| 3 | `manual_decision='escalate'`. |

Records with `manual_decision='remove'` are not queued.

### Stale claim recovery

`scripts/verify/release_stale_claims.sh` runs every 30 minutes against
both databases:

```sql
UPDATE tasks
   SET status='pending', claimed_by=NULL, claimed_at=NULL
 WHERE status='claimed'
   AND claimed_at < datetime('now', '-30 minutes');
```

## `agent_fixes_log_{codex,claude}.parquet`

Append-only audit log; one row per agent action (including `confirm`,
so that the log records every task an agent has touched).

| Column | Type | Description |
| --- | --- | --- |
| `log_id` | str | `sha1(task_id + action + applied_at + engine)`. |
| `engine` | str | `codex` \| `claude` (redundant with the file name; useful after concat). |
| `task_id` | str | References `tasks.task_id` in the same engine. |
| `record_type` | str | `bill` \| `vote` \| `quote` \| `anchor` \| `order`. |
| `source_id` | str | The natural key. |
| `action` | str | `confirm` \| `fix` \| `delete` \| `rewrite-quote` \| `classify-anchor` \| `classify-order` \| `escalate`. |
| `field` | str | For `fix`: the field that changed. |
| `old_value_json` | str | Serialised previous value (null for `confirm` / `classify-*`). |
| `new_value_json` | str | Serialised new value. |
| `old_row_json` | str | Full pre-mutation snapshot of the canonical row, used by `_revert_fix.py`. |
| `target_parquet` | str | One of the canonical writer files. |
| `agent_reason` | str | One- or two-sentence rationale from the agent. |
| `agent_uuid` | str | Engine + Unix timestamp of the invocation. |
| `cascade_triggered` | bool | True if this action triggered a bill → votes cascade. |
| `cascade_affected_count` | int | Number of vote rows affected by the cascade. |
| `applied_at` | str | ISO 8601. |
| `reverted_at` | str | ISO 8601 if `_revert_fix.py` later undid this action. |
| `revert_reason` | str | Reason for the revert. |

### Idempotency

Before mutating, `_edit_record.py` looks for an existing row in its own
audit log with matching `(task_id, action, new_value_json)` that has not
been reverted. A match is treated as a no-op with a stderr warning.

### Engine guard

`_edit_record.py --engine E` rejects task IDs that don't belong to engine
`E`:

- `bill` / `vote` / `order` → Codex.
- `quote` → Claude.
- `anchor` → routed by `int(record_id[0], 16) < 8`.

### Bill → votes cascade (Codex only)

`_edit_record.py delete --task-id bill:X --engine codex`:

1. Marks the bill row `excluded_by_agent=True` in
   `bills_classified.parquet`.
2. Marks all vote rows with `bill_id=X` in `votes_on_bills.parquet` the
   same way.
3. Updates vote tasks in the Codex database to
   `status='cascade_excluded'`,
   `final_action='cascade_excluded_via_bill_delete'`.
4. Writes one audit row with `cascade_triggered=True`,
   `cascade_affected_count=N`.

`_edit_record.py fix --field tone` on a bill mutates only the bill row and
triggers a tone re-derivation on the vote table; it does not re-enqueue
vote tasks because they travel in the same bill cluster.

### Revert

`scripts/verify/_revert_fix.py --task-id X --engine E [--field F]`:

1. Finds the most recent un-reverted audit row for `(task_id, field)` in
   the engine's audit log.
2. Restores the canonical row from `old_row_json`.
3. Appends a new audit row with `reverted_at` and `revert_reason` set.
4. Optionally re-enqueues the task to `status='pending'` (`--re-enqueue`).
