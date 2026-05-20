.PHONY: install doctor fetch normalize classify verify all clean test lint format

install:
	uv sync

doctor:
	uv run python scripts/00_doctor.py

# Stages 02–07: Knesset ODATA (plenum, committees, bills, roster),
# oknesset mirror for committee documents, gov.il orders API.
fetch:
	uv run python scripts/fetch/02_fetch_odata_plenum.py
	uv run python scripts/fetch/02b_download_plenum_docs.py
	uv run python scripts/fetch/02c_parse_plenum_docs.py
	uv run python scripts/fetch/03_fetch_oknesset_committees.py
	uv run python scripts/fetch/03b_download_committee_docs.py
	uv run python scripts/fetch/03c_parse_committee_docs.py
	uv run python scripts/fetch/04_fetch_odata_bills.py
	uv run python scripts/fetch/05_fetch_odata_roster.py
	uv run python scripts/fetch/06_fetch_orders.py
	uv run python scripts/fetch/07_merge_dr.py

# Stage 10 exposes normalize() as a library (no Parquet output);
# stage 11 produces records.parquet.
normalize:
	uv run python scripts/normalize/11_merge_records.py

# Stage 20: keyword pre-filter → candidates.parquet.
classify:
	uv run python scripts/classify/20_keyword_filter.py

# Stage 08: URL verification for the DR seed.
# The LLM verification stage is operated separately via scripts/verify/cron_*.sh.
verify:
	uv run python scripts/verify/08_verify_urls.py

all: fetch normalize classify

clean:
	rm -rf data/raw data/interim

test:
	uv run pytest

lint:
	uv run ruff check .
	uv run ruff format --check .

format:
	uv run ruff format .
