# `scripts/verify/`

Two responsibilities live in this group:

1. URL verification of the optional Deep Research seed
   (`08_verify_urls.py`).
2. The LLM verification stage — two parallel direct-edit agents (Codex and
   Claude) that mutate canonical Parquet files through narrow helpers,
   with an append-only audit log.

For the LLM stage's design overview, see
[`docs/verification.md`](../../docs/verification.md). The SQLite + audit
contracts are documented in
[`schemas/agent_verdicts.md`](../../schemas/agent_verdicts.md).

## URL verification

| Script | Purpose | Output |
| --- | --- | --- |
| `08_verify_urls.py` | For each DR row: HTTP 200 + first chunk (~40 chars) of the quote appears in the HTML after Hebrew normalisation. Adds `url_status`, `quote_found`, `quarantine`. This is **not** human verification — only URL + substring. | enriches `data/interim/dr_verified.parquet` |

## LLM verification — two engines

Engine ownership and physical file split:

| | Codex | Claude |
| --- | --- | --- |
| `record_type` | `bill`, `vote`, `order`, half of `anchor` | `quote`, half of `anchor` |
| Queue | `verification_codex.sqlite` | `verification_claude.sqlite` |
| Audit log | `agent_fixes_log_codex.parquet` | `agent_fixes_log_claude.parquet` |
| Invocation | `42_run_agent_codex.py` | `42_run_agent.py` |
| Prompt | `agent_prompt_codex.md` | `agent_prompt.md` |

### Pre-flight and queue

| Script | Purpose |
| --- | --- |
| `_backup_canonical.sh` | Snapshot canonical Parquet files into `data/interim/_pre_llm_backup_<datetime>/`. |
| `41_build_queue.py` | Populate both SQLite databases. Anchor split is `int(record_id[0], 16) < 8`. |

### Claim / batch (Phase 0 manual, Phase 1 cron)

| Script | Purpose |
| --- | --- |
| `_claim_bills_batch.py --engine codex --first N` | Return JSON batches `{bill_id, task_ids:[bill:X, vote:Y1, ...]}`, atomically marking them `claimed` in the Codex queue. |
| `_claim_next_batch.py --engine E --record-type T --max-size N` | Atomic claim of up to N tasks of one `record_type` from the engine's queue. |
| `_release_batch.py` | Manual claim release. |

### Agent runners + helpers

| Script | Purpose |
| --- | --- |
| `42_run_agent.py` | Claude invocation: `claude -p ... --model opus --allowedTools Read,Bash,WebFetch,WebSearch,Grep --append-system-prompt <batch_brief>`. |
| `42_run_agent_codex.py` | Codex invocation: `codex exec --dangerously-bypass-approvals-and-sandbox -c model_reasoning_effort=high ...`. |
| `agent_prompt.md` | Claude system prompt (quotes + half anchors). |
| `agent_prompt_codex.md` | Codex system prompt (bills + votes + half anchors + orders). |
| `_build_batch_brief.py --engine E --batch IDS --mode M` | Build per-batch task cards to inject into the system prompt. |
| `_edit_record.py --engine E <action> --task-id X ...` | **Single writer** for the engine. Subcommands: `confirm`, `fix`, `delete`, `rewrite-quote`, `classify-anchor`, `classify-order`, `escalate`. Mutates canonical + appends audit row atomically. Engine guard: rejects tasks belonging to the other engine. |
| `_show_record.py --task-id X --engine E` | Read-only task card. |
| `_show_bill_text.py --bill-id X` | Read-only bill DOCX dump. |
| `_show_session_window.py --record-id X --window N` | Anchor plus N neighbouring same-speaker utterances. |
| `_show_recent_fixes.py [--engine E]` | Filter `agent_fixes_log_*.parquet` by time / action / record_type. Without `--engine`, concatenates both. |

### Phase 1 cron (two independent workers)

| Script | Purpose |
| --- | --- |
| `cron_codex.sh` | Codex single-worker tick. Lockfile `cron_codex.lock`, claims from `verification_codex.sqlite`. Order: bills → orders → Codex anchors. Self-stops after four idle ticks. |
| `cron_claude.sh` | Claude single-worker tick. Lockfile `cron_claude.lock`. Order: quotes → Claude anchors. |
| `release_stale_claims.sh` | Releases claims older than 30 minutes back to `pending` in both queues. |
