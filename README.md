# merkazim

A data pipeline for researching the public record of the 25th Knesset on
matters affecting repatriates from the former Soviet Union (Russian-speaking
*olim*).

The pipeline collects four kinds of records from official Knesset sources and
classifies each one by stance:

| Record type | Source |
| --- | --- |
| `speech` | Plenum and committee transcripts (Knesset ODATA + oknesset mirror) |
| `bill`   | Bill metadata and full text (Knesset ODATA) |
| `vote`   | Roll-call votes on bills (Knesset ODATA) |
| `order`  | Ministerial orders (gov.il public API: Interior, Aliyah & Integration, Population & Immigration Authority) |

Stance labels (`pro` / `against` / `neutral` with confidence and rationale)
are produced by a Hebrew-keyword pre-filter followed by an LLM classifier.
Bills, votes, and orders are weighted higher than speeches in aggregate
summaries — actions count more than words.

This repository contains the **pipeline** only. No dataset, no API tokens, and
no third-party editorial source material is included or distributed.

## Status

Experimental. The pipeline runs end-to-end on the 25th Knesset corpus, but
the LLM-verification stage is the active development surface and its outputs
have not been independently audited. Treat counts and labels as research
artifacts, not as a published dataset.

## Stack

Python 3.11–3.13 managed with [uv](https://docs.astral.sh/uv/). Data layer
is Polars + DuckDB + PyArrow on Parquet files; HTTP via httpx with tenacity
retries. Hebrew text normalization, OData v3 pagination, and `.doc` parsing
live in `scripts/helpers/`. The LLM stage shells out to the Claude and Codex
CLIs rather than calling vendor APIs directly.

```
polars · duckdb · pyarrow · httpx · tenacity · regex · pyyaml · rich · typer
```

## Repository layout

```
configs/         Keyword lexicon, pipeline parameters, FSU country codes
docs/            Methodology, data sources, verification design
schemas/         Per-Parquet contracts (one .md per Parquet file)
scripts/
  00_doctor.py   Pre-flight environment check
  fetch/         Stages 02–07: Knesset ODATA, oknesset, gov.il orders API
  normalize/     Stages 10–11: Hebrew normalization, merge into records.parquet
  classify/      Stage 20:     Keyword pre-filter
  verify/        Stages 08, 41–42, helpers: URL verification + LLM agents
  helpers/       Shared library code (importable)
tests/           pytest: Hebrew normalization and keyword regex
```

Data lives under `data/raw/` (caches of upstream sources), `data/interim/`
(pipeline outputs between stages), and `data/final/` (release snapshot).
These directories are gitignored — the pipeline regenerates them from
upstream sources.

## Quickstart

```bash
brew install uv
uv sync
cp .env.example .env          # add HF_TOKEN if you need IsraParlTweet
make doctor                   # preflight: Python, uv, .env, CLI tools, upstream reachability
make fetch                    # 02–07
make normalize                # 10–11
make classify                 # 20
make verify                   # 08
make test                     # pytest
```

`make doctor` must pass before `make fetch`. Every fetch stage caches raw
responses on disk and is idempotent — re-running skips work that is already
done; `--force` rebuilds.

The LLM verification stage (`scripts/verify/41_build_queue.py`,
`42_run_agent*.py`, `cron_*.sh`) requires the Claude CLI and optionally the
Codex CLI to be installed locally. It is documented separately in
[`docs/verification.md`](docs/verification.md).

## Documentation

- [`docs/methodology.md`](docs/methodology.md) — what counts as a record,
  how stance is assigned, weighting.
- [`docs/sources.md`](docs/sources.md) — the upstream sources, their quirks,
  and known gaps.
- [`docs/verification.md`](docs/verification.md) — the two-engine
  direct-edit LLM verification design.
- [`schemas/`](schemas/) — Parquet contracts for every intermediate and
  final table.
- [`scripts/<group>/README.md`](scripts/) — what each script in a group does.

## License

MIT — see [`LICENSE`](LICENSE).

The license covers the code in this repository. Knesset proceedings, bill
texts, ministerial orders, and other upstream materials remain under their
original terms; users of this pipeline are responsible for compliance when
redistributing derived data.
