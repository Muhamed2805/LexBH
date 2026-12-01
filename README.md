# LexBH

LexBH is an open-source agentic RAG system that answers questions about the laws of Bosnia and
Herzegovina and cites the exact article behind each answer.

> **LexBH does not give legal advice.** Its output is general information only and may be
> incomplete, outdated, or wrong. Always check the official text of the law, and consult a
> qualified lawyer about your situation.

This repository currently contains the project foundation (the API service, database, migrations,
tests, and CI), the law parser, storage of parsed laws in PostgreSQL, and full-text search over
stored articles. Question answering is not built yet.

## Requirements

- Docker Desktop

All project tools run in Linux containers.

> **Windows note:** Smart App Control may block native Windows builds of tools such as `pytest`,
> `alembic`, and `uvicorn`, and compiled Python packages such as SQLAlchemy. Keep Smart App Control
> enabled and use the container commands below.

## Setup (Windows PowerShell)

Create your local configuration:

```powershell
Copy-Item .env.example .env
```

Build the development image:

```powershell
docker compose --profile dev build dev
```

## Checks

```powershell
docker compose run --rm dev ruff check .
docker compose run --rm dev ruff format --check .
docker compose run --rm dev mypy src tests migrations
docker compose run --rm dev pytest
docker compose run --rm dev pytest -m integration
```

Plain `pytest` runs unit tests only. Integration tests use the `db` service, which starts
automatically.

## Inspecting a local law file

The inspection tool shows how the parser reads a law file, either a `.txt` file or a `.pdf`
file. It only reads its input.

Real law texts stay in `data/raw/`, which is gitignored. They must never be committed.

```powershell
docker compose run --rm --no-deps dev python -m lexbh.ingestion.cli data/raw/<file>.txt --law-id <slug> --title "<title>" --jurisdiction BIH
```

Add `--articles` for a document outline. Text files are read as UTF-8 by default, so use
`--encoding cp1250` for older Windows files.

A PDF is read from its text layer, and printed page numbers are removed. Footnotes below a
separator rule are removed as well, together with the superscript numbers that cite them, and
the report counts them. Scanned PDFs (which would need OCR) and multi-column layouts are not
supported.

Besides parts, divisions, chapters, and sections named by keyword, the parser reads the group
headings of consolidated texts: `A. TITLE` above a division (a subpart) or inside one (a
chapter), `1. Title` directly above an article (a section), and `a) Title` directly above an
article (a subsection). The final provisions of amending laws, which follow a line of asterisks
and a gazette citation at the end of a consolidated text, are closing text, not articles.

| Exit code | Meaning                                                                       |
| --------- | ----------------------------------------------------------------------------- |
| `0`       | No error-severity diagnostics and no unassigned text                          |
| `1`       | An error-severity diagnostic, unassigned text, or PDF pages to review by hand |
| `2`       | Usage error, unreadable file, damaged text, bad metadata, or no article       |

## Storing a law in the database

The load command parses a law file in the same way and stores the result in PostgreSQL. Apply the
migrations first:

```powershell
docker compose run --rm dev alembic upgrade head
docker compose run --rm dev python -m lexbh.ingestion.load data/raw/<file>.pdf --law-id <slug> --title "<title>" --jurisdiction BIH
```

`--gazette-citation`, `--published-on`, and `--effective-from` (dates as `YYYY-MM-DD`) add
optional metadata.

- A law is stored as a whole in one transaction, together with its structure headings, articles,
  paragraphs, points, diagnostics, and retrieval chunks.
- Each element keeps its character offsets into the stored source text. Before the transaction
  commits, the database checks that every element matches its span.
- Loading a law again replaces the stored version. If the parse result has not changed, nothing
  is written.
- A law is refused when the parser reports an error-severity diagnostic or unassigned text, or
  when PDF pages need review.

| Exit code | Meaning                                                                 |
| --------- | ----------------------------------------------------------------------- |
| `0`       | Stored, replaced, or unchanged                                          |
| `1`       | Refused because of parser findings or PDF pages to review               |
| `2`       | Usage error, unreadable file, bad metadata, or a database error         |

## Searching stored laws

Each article is stored as one or more retrieval chunks:

- An article of up to 1,800 characters is one chunk.
- A longer article is split between paragraphs, and an oversized paragraph between its points.
- A chunk is always an exact span of the law text, so every hit can be cited and checked.
- Each chunk also carries a context line (law title, structure path, article label and title),
  which search weighs above the text.

Full-text search folds Cyrillic to Latin, removes diacritics, and ignores case, so `žalba`,
`zalba`, and `жалба` find the same chunks. It matches longer words by prefix to cover inflection,
and it drops very common words.

```powershell
docker compose run --rm dev python -m lexbh.retrieval.cli "rok za žalbu" --limit 5
```

Add `--law-id <slug>` (repeatable) to search only some laws. The command exits with `0` when it
finds chunks, `1` when nothing matches, and `2` on an error.

After a migration that changes chunking, load each law again. A law whose stored rows would change
is replaced, and an unchanged law is skipped.

## Measuring retrieval

`data/eval/retrieval.jsonl` holds questions in everyday words, each with the articles that answer
it. The file contains no legal text, and its header describes the format and the tags. The
evaluation runs every question against the stored laws and reports, overall and per tag:

- `hit@k`: the share of questions with an answering article among the first k articles
- `recall@k`: the share of answering articles found among the first k
- `MRR`: the mean of 1 / rank of the first answering article

```powershell
docker compose run --rm dev python -m lexbh.evaluation.cli data/eval/retrieval.jsonl --misses --report report.json
```

The command first checks that every answering article is stored, so load the laws named in the
dataset header before you run it. `--k` (repeatable) sets the rank cutoffs, and `--retriever`
selects the retrieval to measure. Compare retrieval changes on this dataset, and never change
a case to suit a retriever.

## Running the API

Build the API image and start PostgreSQL, which is published on `127.0.0.1:5433`:

```powershell
docker compose build api
docker compose up -d db
```

Apply the migrations. They never run automatically on application startup:

```powershell
docker compose run --rm api alembic upgrade head
docker compose run --rm api alembic current
```

Start the API and check it:

```powershell
docker compose up -d api
Invoke-RestMethod http://127.0.0.1:8000/health
Invoke-RestMethod http://127.0.0.1:8000/ready
```

| Endpoint      | Purpose   | Response                                       |
| ------------- | --------- | ---------------------------------------------- |
| `GET /health` | Liveness  | `200` without touching the database            |
| `GET /ready`  | Readiness | `200` if the database answers, otherwise `503` |

Stop everything and keep the database volume:

```powershell
docker compose down
```
