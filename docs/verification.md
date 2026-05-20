# LLM verification

The verification stage is where keyword-filtered candidates are turned into
labelled records. An LLM agent reads each task, decides on an action from a
small closed vocabulary, and directly mutates the canonical Parquet file
through a narrow set of helper commands. Every mutation appends an audit
row containing the row's pre-state, so any change is reversible in one
command.

Two engines (Claude and Codex) operate concurrently on disjoint task sets.
Each has its own SQLite work queue, its own audit log, and its own canonical
writer files. No file is written by more than one process, so no
cross-engine locking is required.

## Why two engines

Running the verification across two engines:

- Halves wall-clock time by parallelising independent CLIs.
- Provides a free cross-check on records that lend themselves to splits —
  notably anchor classification — where two independent prompts disagree
  more readily than two runs of the same prompt.
- Distributes load across two separate inference budgets.

## Split

Records of each type are owned by exactly one engine:

| | Codex | Claude |
| --- | --- | --- |
| `record_type` | `bill`, `vote`, half of `anchor` | `quote`, half of `anchor` |
| Queue | `verification_codex.sqlite` | `verification_claude.sqlite` |
| Audit log | `agent_fixes_log_codex.parquet` | `agent_fixes_log_claude.parquet` |
| Canonical writes | `bills_classified.parquet`, `votes_on_bills.parquet`, `classified_codex.parquet` | `quotes_combined.parquet`, `classified_claude.parquet` |
| Invocation script | `scripts/verify/42_run_agent_codex.py` | `scripts/verify/42_run_agent.py` |
| System prompt | `scripts/verify/agent_prompt_codex.md` | `scripts/verify/agent_prompt.md` |

Anchors are split 50/50 by `int(record_id[0], 16) < 8` → Codex, otherwise
Claude. SHA1-derived record IDs make this distribution uniform.

## Stage flow

```
manual review baseline (optional)
        │
        ▼  4a. apply_manual_baseline.py
data/interim/manual_baseline.parquet
        │
        ▼  4a. _backup_canonical.sh
data/interim/_pre_llm_backup_<datetime>/*.parquet
        │
        ▼  4b. 41_build_queue.py
verification_codex.sqlite   verification_claude.sqlite
        │                           │
        │   ── phase 0a manual ──   │   ── phase 0b manual ──
        │   two bill clusters       │   one quote batch
        │   tune agent_prompt_codex │   tune agent_prompt
        │
        ▼   ────────── phase 1 cron, parallel ──────────
        │   cron_codex.sh                    cron_claude.sh
        │   */15 * * * * (own lockfile)      */15 * * * * (own lockfile)
        │   bills → codex-anchors            quotes → claude-anchors
        ▼
canonical Parquet files mutated; audit logs grow
        │
        ▼  4h. human pass (_show_recent_fixes.py over both audits)
        │
        ▼  5.  export reads canonical + concat(classified_codex,
                       classified_claude) + overlay(manual_edits_json)
data/final/
```

## Phases

### 0a — manual Codex run (two bill clusters)

The operator runs Codex on two bill clusters by hand to spot prompt
mis-readings before turning on cron. `agent_prompt_codex.md` is tuned
between clusters.

```bash
uv run python scripts/verify/_claim_bills_batch.py --engine codex --first 2 \
  > /tmp/phase0a_bills.json

jq -r '.batches[] | @json' /tmp/phase0a_bills.json | while read -r BATCH_JSON; do
  TASK_IDS=$(echo "$BATCH_JSON" | jq -r '.task_ids | join(",")')
  uv run python scripts/verify/42_run_agent_codex.py \
    --batch "$TASK_IDS" --mode bill-and-votes
done

uv run python scripts/verify/_show_recent_fixes.py --engine codex --since '1 hour ago'
```

### 0b — manual Claude run (one quote batch)

```bash
uv run python scripts/verify/_claim_next_batch.py \
  --engine claude --record-type quote --max-size 25 \
  > /tmp/phase0b_quotes.json

TASK_IDS=$(jq -r '.task_ids | join(",")' /tmp/phase0b_quotes.json)
uv run python scripts/verify/42_run_agent.py --batch "$TASK_IDS" --mode quotes
uv run python scripts/verify/_show_recent_fixes.py --engine claude --since '1 hour ago'
```

### 1 — parallel cron

```cron
*/15 * * * * bash /path/to/scripts/verify/cron_codex.sh
*/15 * * * * bash /path/to/scripts/verify/cron_claude.sh
*/30 * * * * bash /path/to/scripts/verify/release_stale_claims.sh
```

Each engine uses its own PID lockfile
(`data/interim/cron_<engine>.lock`). A tick that finds the lockfile still
held by an earlier run exits without incrementing the idle counter. Each
worker self-stops after four consecutive empty ticks.

### 2 — human pass and export

When both crons have self-stopped:

1. Scan recent fixes across both audit logs:

   ```bash
   uv run python scripts/verify/_show_recent_fixes.py --since '<phase start>'
   ```

   Look for mass deletions in a single session, unexpected tone flips, or
   anchor disagreements between engines on the same session.

2. Revert anything obviously wrong:

   ```bash
   uv run python scripts/verify/_revert_fix.py --task-id <id> --engine <codex|claude>
   ```

3. Run the export stage. It concatenates `classified_codex.parquet` and
   `classified_claude.parquet`, then overlays `manual_edits_json` from the
   manual baseline.

## Action vocabulary

All mutations go through `_edit_record.py` with one action per invocation:

```bash
uv run python scripts/verify/_edit_record.py <action> --engine <codex|claude> \
  --task-id <id> [args] --reason '<short rationale>'
```

| Action | Applies to | Effect |
| --- | --- | --- |
| `confirm` | any | Task `done`; canonical row unchanged. |
| `fix --field F --new-value V` | bill / vote / quote / classified-anchor | Replace one field on one row. |
| `delete` | any | Mark `excluded_by_agent=True`; for bills, cascade to associated votes. |
| `rewrite-quote --new-text T [--new-source-url U]` | quote | Replace `quote_he` text wholesale. |
| `classify-anchor --tone T --fsu F [--final-text T] [--final-record-id Y]` | anchor | Classify an anchor; optionally swap in a different slice. |
| `classify-order --tone T --fsu F --direction-manual D` | order | Classify a ministerial order. |
| `escalate` | any | Mark `escalated`; excluded from final output, awaits human review. |

The action vocabulary is closed. The agent is told it does not have
permission to invent new actions.

Per-record-type `--field` whitelists:

| `record_type` | Fields |
| --- | --- |
| `bill`  | `tone`, `fsu_specificity`, `affects_olim_how`, `main_initiator_person_id`, `bill_status`, `duplicate_of` |
| `vote`  | `mk_stance_vs_olim`, `vote_for_option_he`, `is_keep_round` |
| `quote` | `tone`, `mk_name_he` + `person_id` (paired), `rendering_type`, `duplicate_of` |

## Helper contracts

- **One action per command.** Two fields change → two invocations.
- **Pre-state snapshot.** Each audit row stores the full JSON of the row
  before mutation in `old_row_json`.
- **Idempotency.** `(task_id, action, new_value, engine)` is the dedup key.
  Re-running the same action is a no-op with a warning and exit 0.
- **Bill → votes cascade.** `delete --task-id bill:X --engine codex`:
  1. Marks the bill `excluded_by_agent=True` in `bills_classified.parquet`.
  2. Marks all its votes `excluded_by_agent=True` in
     `votes_on_bills.parquet`.
  3. Sets vote task rows in the codex queue to
     `status='cascade_excluded'`, `final_action='cascade_excluded_via_bill_delete'`.
  4. Appends one audit row with `cascade_triggered=True` and
     `cascade_affected_count=N`.
- **Enum validation.** Helper raises if `--new-value` is not in the
  field's allowed enum. The agent must either fix the value or `escalate`.
- **Engine guard.** A `task_id` belongs to exactly one queue; the helper
  raises if `--engine` does not match.

## Queue

Both SQLite files share the schema documented in
[`schemas/agent_verdicts.md`](../schemas/agent_verdicts.md):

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
```

### Atomic claim

```sql
BEGIN IMMEDIATE;
  UPDATE tasks
     SET status='claimed', claimed_by=:uuid, claimed_at=datetime('now')
   WHERE task_id IN (
     SELECT task_id FROM tasks
      WHERE status='pending' AND record_type=:record_type
      ORDER BY priority, session_id NULLS LAST, task_id
      LIMIT :batch_size
   );
COMMIT;
```

`BEGIN IMMEDIATE` blocks concurrent writers within the same database
(serialising same-engine cron ticks). The two engines do not contend
because they use different files.

### Priorities

| Priority | Meaning |
| --- | --- |
| 0 | New record without a manual decision. |
| 1 | `manual_decision='keep'` — sanity-check pass. |
| 2 | `manual_decision='edit'` — verify a manual edit. |
| 3 | `manual_decision='escalate'`. |

Records with `manual_decision='remove'` are not queued.

### Stale claim recovery

`release_stale_claims.sh` releases `claimed` rows older than 30 minutes
back to `pending` in both databases on a 30-minute cron.

## Read-only helpers

| Script | Purpose |
| --- | --- |
| `_show_record.py --task-id X --engine E` | Inspect a single task. |
| `_show_bill_text.py --bill-id X` | Dump the full bill text. |
| `_show_session_window.py --record-id X --window N` | Show an anchor with N same-speaker neighbours in the same session. |
| `_show_recent_fixes.py [--engine E] [--since T] [--action A]` | Filter audit log. Without `--engine`, concatenates both. |

## Risks

- **Recall is bounded by the keyword filter.** The verifier mutates
  existing candidates; it does not discover new records. A missed keyword
  upstream is a permanently missed record.
- **Single-pass verdicts.** Phase 0 manual runs, audit spot checks, and
  one-command reverts are the only mitigation. There is no second opinion
  on records owned by a single engine.
- **Engine disagreement on anchors.** Codex and Claude classify disjoint
  halves of the anchor set. Direct verdict comparison is not possible;
  divergent patterns (one engine deletes far more than the other) are an
  indirect signal that prompts have drifted.
- **Sandbox.** Codex is invoked with
  `--dangerously-bypass-approvals-and-sandbox` so that helper scripts
  run unattended. The compensating controls are: enum-validated helpers,
  the audit log, the canonical pre-LLM backup, and visible Phase 0a stdout
  during prompt tuning.
