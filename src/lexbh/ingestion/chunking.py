"""Split parsed articles into retrieval chunks.

A chunk is always an exact span of the source text, so that every search hit can be cited and
checked against the law. An article that fits in ``MAX_CHUNK_CHARACTERS`` is one chunk. A longer
article is split between paragraphs, and a paragraph that is still too long is split between its
points. A paragraph without points is never cut inside, so a chunk exceeds the limit only when a
single paragraph or point does.

Each chunk also carries a context line (law title, structure path, and article label and title)
that search indexes and embeds together with the text, because a split chunk often does not name
its subject.
"""

from dataclasses import dataclass

from lexbh.ingestion.models import Article, ParsedLaw

MAX_CHUNK_CHARACTERS = 1800
CONTEXT_SEPARATOR = " > "


@dataclass(frozen=True, slots=True)
class Chunk:
    """A retrieval unit inside one article. ``start`` and ``end`` are source offsets."""

    id: str
    article_id: str
    ordinal: int
    context: str
    text: str
    start: int
    end: int


def article_context(law: ParsedLaw, article: Article) -> str:
    """Describe where an article stands, such as ``Zakon > I Opće odredbe > Član 1 - Predmet``."""
    parts = [law.metadata.title]
    for heading in article.structure_path:
        parts.append(" ".join(part for part in (heading.label, heading.title) if part))
    parts.append(f"{article.label} - {article.title}" if article.title else article.label)
    return CONTEXT_SEPARATOR.join(parts)


def _boundaries(article: Article, limit: int) -> list[int]:
    """Offsets where a chunk may start, besides the start of the article."""
    offsets: list[int] = []
    for index, paragraph in enumerate(article.paragraphs):
        if index > 0:
            offsets.append(paragraph.start)
        if paragraph.end - paragraph.start > limit:
            offsets.extend(point.start for point in paragraph.points)
    return sorted({offset for offset in offsets if article.start < offset < article.end})


def _trimmed_end(source: str, start: int, end: int) -> int:
    while end > start and source[end - 1].isspace():
        end -= 1
    return end


def chunk_article(
    law: ParsedLaw, article: Article, limit: int = MAX_CHUNK_CHARACTERS
) -> list[Chunk]:
    """Split one article greedily, so that each chunk is as long as the limit allows."""
    source = law.source_text
    edges = [*_boundaries(article, limit), article.end]
    spans: list[tuple[int, int]] = []
    start = article.start
    end = start
    for edge in edges:
        if end > start and _trimmed_end(source, start, edge) - start > limit:
            spans.append((start, end))
            start = end
        end = edge
    spans.append((start, end))

    context = article_context(law, article)
    chunks: list[Chunk] = []
    for ordinal, (span_start, span_end) in enumerate(spans, start=1):
        trimmed = _trimmed_end(source, span_start, span_end)
        chunks.append(
            Chunk(
                id=f"{article.id}:k-{ordinal}",
                article_id=article.id,
                ordinal=ordinal,
                context=context,
                text=source[span_start:trimmed],
                start=span_start,
                end=trimmed,
            )
        )
    return chunks


def chunk_law(law: ParsedLaw, limit: int = MAX_CHUNK_CHARACTERS) -> list[Chunk]:
    """Chunk every article of a law, in source order."""
    return [chunk for article in law.articles for chunk in chunk_article(law, article, limit)]
