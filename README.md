# LexBH

LexBH is an open-source agentic RAG system that answers questions about the laws of Bosnia and
Herzegovina and cites the exact article behind each answer.

> **LexBH does not give legal advice.** Its output is general information only and may be
> incomplete, outdated, or wrong. Always check the official text of the law, and consult a
> qualified lawyer about your situation.

This repository currently contains the project foundation (the API service, database, migrations,
tests, and CI), the law parser, storage of parsed laws in PostgreSQL, search over stored articles
by their words and by their meaning, and a web page that answers questions with exact quotes from
the laws. The agent is not built yet.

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

A PDF is read from its text layer, and printed page numbers are removed. Running lines, such as a
web address repeated at the edge of the pages, are removed too. So are footnotes below a separator
rule, together with the superscript numbers that cite them. The report counts all of these.
Scanned PDFs (which would need OCR) and multi-column layouts are not supported.

A PDF may draw a letter with a glyph that its text layer does not map to a character. Such a file
is refused as damaged text. Check the letter against the printed page, then name it with
`--replace-glyph PAGE=TEXT`, once for every unmapped glyph of the page, in reading order. The
report lists each replacement with its line. The load command accepts the same option.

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
optional metadata. `--source-url` records the web address of the file. `--official` marks a text
published by the official gazette. Without it, the web page labels the text as unofficial.

Some consolidated texts print two articles with the same number. Such a law is refused unless you
check the source and name each repeated number with `--accept-repeated-article <number>`.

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

### Search by meaning

Full-text search misses articles that answer a question in other words. Search by meaning compares
vectors instead: an embedding model turns each chunk and each question into a vector, and the
closest chunks win. Create the vectors after loading laws:

```powershell
docker compose run --rm dev python -m lexbh.embeddings.cli
docker compose run --rm dev python -m lexbh.retrieval.cli "rok za žalbu" --mode semantic
```

- The first run downloads the model (about 2.3 GB) into the `lexbh_models` volume. Models run
  locally on the CPU, so no question or law text leaves the machine.
- Indexing embeds only chunks without a current vector, and it saves each batch, so an interrupted
  run continues where it stopped.
- Loading a changed law deletes the vectors of its chunks, so run the indexing again. Search by
  meaning refuses to run while any chunk lacks a current vector.
- Each model is pinned to one revision of its weights. After a revision change, use `--rebuild`.

`--mode hybrid` fuses both rankings with reciprocal rank fusion, and `--model` selects another
registered model. `lexical` stays the default mode because it needs no model.

| Exit code of the indexing | Meaning                                           |
| ------------------------- | ------------------------------------------------- |
| `0`                       | Every chunk has a current vector                  |
| `1`                       | Some chunks changed during the run, so run again  |
| `2`                       | Usage error, model problem, or a database error   |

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
selects the retrieval to measure (`lexical`, `semantic`, or `hybrid`). Compare retrieval changes on
this dataset, and never change a case to suit a retriever.

Results on 200 questions over 1928 chunks of seven laws:

| Retrieval              | hit@1 | hit@10 | MRR   |
| ---------------------- | ----- | ------ | ----- |
| lexical                | 0.260 | 0.675  | 0.389 |
| semantic, `bge-m3`     | 0.795 | 0.990  | 0.869 |
| hybrid, `bge-m3`       | 0.505 | 0.900  | 0.643 |

The embedding models were compared earlier, on 111 questions over 504 chunks of two laws, with
semantic search only:

| Model                                   | hit@1 | hit@10 | MRR   |
| --------------------------------------- | ----- | ------ | ----- |
| `bge-m3` (default)                      | 0.775 | 0.991  | 0.852 |
| `snowflake-arctic-embed-l-v2.0`         | 0.766 | 0.982  | 0.851 |
| `multilingual-e5-large`                 | 0.703 | 0.955  | 0.809 |
| `multilingual-e5-base`                  | 0.667 | 0.973  | 0.765 |
| `Qwen3-Embedding-0.6B`                  | 0.541 | 0.883  | 0.671 |
| `paraphrase-multilingual-mpnet-base-v2` | 0.396 | 0.847  | 0.555 |

Read these numbers with care. The set is small, and the gap between the first two models is one
question. The answering articles were chosen without a lawyer's review. The last model reads only
128 tokens, and the e5 models read 512, so they can cut off long chunks. Hybrid search is worse
than semantic search here, because the weaker full-text ranking has an equal vote. None of the
lower full-text weights that were tried clearly beat semantic search, so hybrid stays an option to
measure again when more laws are stored.

### Measuring answers

`data/eval/unanswerable.jsonl` holds questions that no stored law answers, so LexBH must refuse
them. The command below answers the questions of both datasets. It reports how often a right
article is quoted and how often LexBH refuses:

```powershell
docker compose run --rm dev python -m lexbh.evaluation.answers data/eval/retrieval.jsonl data/eval/unanswerable.jsonl --errors
```

Results with `bge-m3`, the minimum score 0.57, and at most three quoted articles:

| Questions with an answer | Number     |
| ------------------------ | ---------- |
| right article quoted     | 181 of 200 |
| only wrong articles      | 8 of 200   |
| refused                  | 11 of 200  |

| Questions without an answer               | Refused  |
| ----------------------------------------- | -------- |
| not about law                             | 12 of 12 |
| about a law that is not stored            | 13 of 14 |
| close to the topic of a stored law        | 18 of 29 |
| answered by a law of another place only   | 6 of 6   |

The minimum score was chosen on these same questions, so expect somewhat worse results on new
ones. It gave the fewest errors of all three kinds together, and it was also the most frequent
best value on random halves of the questions. LexBH still quotes wrong articles for some questions, most often when the topic is close to a
stored law. Measure again whenever a law is added or the embedding model changes.

## Running the API

The API needs the vectors described in [Search by meaning](#search-by-meaning), and the model
weights that the indexing command downloads. Loading the model takes about 2.5 GB of memory.

Build the API image and start PostgreSQL, which is published on `127.0.0.1:5433`
(set `LEXBH_DB_PORT` in `.env` to use another port):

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

| Endpoint        | Purpose                | Response                                              |
| --------------- | ---------------------- | ----------------------------------------------------- |
| `GET /health`   | Liveness               | `200` without touching the database                   |
| `GET /ready`    | Readiness              | `200` if the database answers, otherwise `503`        |
| `GET /`         | Web page for questions | `200`                                                 |
| `POST /api/ask` | Answer a question      | `200` with quotes or `no_answer`; `422` for a bad request; `503` if answers are unavailable |

Then open <http://127.0.0.1:8000> to ask questions in the browser, or use the endpoint:

```powershell
$body = [Text.Encoding]::UTF8.GetBytes('{"question": "Koliko traje probni rad?"}')
Invoke-RestMethod http://127.0.0.1:8000/api/ask -Method Post -ContentType 'application/json' -Body $body
```

Add `"place": "FBIH"`, `"RS"`, or `"BD"` (Brčko District) to search only the laws that apply there:
the state laws and the laws of that place. Without a place, LexBH searches all laws. The web page
offers the same choice.

No language model writes the answers. LexBH returns up to three whole articles, checks that each
quote is exactly what the stored law says, and returns `no_answer` when no article is close enough.
It can quote a wrong article, but it cannot invent legal text. It does not give legal advice.

Stop everything and keep the database volume:

```powershell
docker compose down
```
