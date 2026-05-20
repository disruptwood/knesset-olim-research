# `scripts/classify/`

Stage 20: the Hebrew keyword pre-filter. The LLM tone-classification step
itself lives under [`scripts/verify/`](../verify/) because it is structured
as a direct-edit verification stage rather than a stateless batch
classifier.

| Script | Purpose | Output |
| --- | --- | --- |
| `20_keyword_filter.py` | CLI wrapper around [`scripts/helpers/_keyword_filter.py`](../helpers/_keyword_filter.py). For each row of `records.parquet`, runs the regex against `text` / `bill_title` and marks `pass`. Anchors in plenum / committee pull in ±3 (`WINDOW`) neighbouring utterances by the same speaker in the same session. Media records (pre-classified upstream) pass through with `decision='media'`. | `data/interim/candidates.parquet` |

## Decisions per row

- `pass` — anchor (direct regex match).
- `context` — neighbouring utterance pulled in by an anchor (atom = speaker
  thread, not single utterance).
- `media` — pre-classified record from the Deep Research seed or other
  upstream review.

## Conventions

- Keyword lexicon and parameters live in
  [`configs/keywords.yaml`](../../configs/keywords.yaml) and
  [`configs/pipeline.yaml`](../../configs/pipeline.yaml).
- Run with `--sample N` or `--dry-run` to inspect before full execution.
