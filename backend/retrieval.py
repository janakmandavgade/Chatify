"""PDF text extraction, chunking and BM25 ranking.

Pure Python, no embeddings API and no ML model download: good enough to pick
the relevant passages of a few documents, and it runs on a tiny VM.
"""
import io
import math
import re
from collections import Counter

from pypdf import PdfReader

_TOKEN = re.compile(r"[a-z0-9]+")
_STOP = set(
    "a an and are as at be but by for from has have i if in into is it its of on or "
    "that the their there these this to was were what when where which who why will with "
    "you your does do did how can about tell me my please give any some so than then them they we our "
    "also just should would could into over under here been being having more most other such only same "
    "too very much many there their what which while whom whose".split()
)


def tokenize(text):
    return [t for t in _TOKEN.findall(text.lower()) if t not in _STOP]


def extract_pdf_text(data: bytes):
    """Return (text, page_count). Raises ValueError for unreadable files."""
    try:
        reader = PdfReader(io.BytesIO(data))
        pages = [(page.extract_text() or "") for page in reader.pages]
    except Exception as exc:  # pypdf raises many types
        raise ValueError(f"could not read PDF: {exc}") from exc
    return "\n".join(pages), len(pages)


def chunk_text(text, size, overlap):
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if not text:
        return []
    chunks, start = [], 0
    while start < len(text):
        end = min(len(text), start + size)
        # Prefer to cut at a paragraph, line or sentence boundary.
        if end < len(text):
            window = text[start:end]
            for sep in ("\n\n", "\n", ". "):
                cut = window.rfind(sep)
                if cut > size // 2:
                    end = start + cut + len(sep)
                    break
        chunk = text[start:end].strip()
        if chunk:
            chunks.append(chunk)
        if end >= len(text):
            break
        start = end - overlap if end - overlap > start else end
    return chunks


def bm25_top(query, chunks, k):
    """chunks: list of dicts with a 'text' key. Returns the best k (score > 0)."""
    if not chunks:
        return []
    scored = sorted(zip(bm25_scores(query, chunks), range(len(chunks))), key=lambda x: -x[0])
    best = [chunks[i] for s, i in scored[:k] if s > 0]
    # Nothing matched (e.g. "summarize this"): fall back to the opening chunks.
    return best or chunks[:k]


_BROAD = re.compile(
    r"\b(summar\w*|overview|tl;?dr|gist|outline|compare|comparison|differen\w*|both|each|every|all\s+(?:the\s+)?"
    r"(?:docs?|documents?|files?|pdfs?|attachments?)|these\s+(?:docs?|documents?|files?|pdfs?)|what\s+(?:is|are)\s+"
    r"(?:this|these|the)\s+(?:docs?|documents?|files?|pdfs?)\s+about)\b",
    re.I,
)


def is_broad_question(query):
    """Questions about the documents as a whole ("summarize all docs", "compare them")."""
    return bool(_BROAD.search(query))


def bm25_scores(query, chunks, k1=1.5, b=0.75):
    q = tokenize(query)
    if not q or not chunks:
        return [0.0] * len(chunks)
    docs = [tokenize(c["text"]) for c in chunks]
    n = len(docs)
    avgdl = sum(len(d) for d in docs) / n or 1
    df = Counter()
    for d in docs:
        df.update(set(d))
    scores = []
    for d in docs:
        tf = Counter(d)
        s = 0.0
        for term in q:
            if term in tf:
                idf = math.log(1 + (n - df[term] + 0.5) / (df[term] + 0.5))
                s += idf * tf[term] * (k1 + 1) / (tf[term] + k1 * (1 - b + b * len(d) / avgdl))
        scores.append(s)
    return scores


def select_context(query, chunks, doc_order, top_k, max_chars):
    """Pick excerpts so that every document is represented.

    chunks: dicts with doc_id, idx, text. doc_order: doc ids in upload order.
    1. Each document contributes its best chunk first (round-robin), so no
       document is left out when several are attached.
    2. Remaining slots go to the highest-scoring chunks overall.
    3. Broad questions ("summarize all docs") or documents with no keyword
       match use each document's opening chunks instead of ranked ones.
    Stops at top_k chunks (broad: 2*top_k; never fewer than one per document,
    two for broad) or max_chars of text, but always keeps one chunk per document.
    Returns the chosen chunks sorted by document order, then position.
    """
    if not chunks:
        return []
    broad = is_broad_question(query)
    scores = bm25_scores(query, chunks)
    by_doc = {}
    for chunk, score in zip(chunks, scores):
        by_doc.setdefault(chunk["doc_id"], []).append((score, chunk))
    order = [d for d in doc_order if d in by_doc] + [d for d in by_doc if d not in doc_order]

    queues = {}
    for doc_id in order:
        items = by_doc[doc_id]
        if broad or max(s for s, _ in items) <= 0:
            items = sorted(items, key=lambda x: x[1]["idx"])  # opening sections first
        else:
            items = sorted(items, key=lambda x: (-x[0], x[1]["idx"]))
        queues[doc_id] = items

    # Broad questions need more of each document; max_chars still caps the total.
    limit = max(top_k * 2, len(order) * 2) if broad else max(top_k, len(order))
    chosen, used = [], 0

    def take(doc_id, force=False):
        nonlocal used
        if not queues[doc_id]:
            return False
        score, chunk = queues[doc_id][0]
        if not force and (len(chosen) >= limit or used + len(chunk["text"]) > max_chars):
            return False
        queues[doc_id].pop(0)
        chosen.append(chunk)
        used += len(chunk["text"])
        return True

    # Round 1: one chunk per document, always.
    for doc_id in order:
        take(doc_id, force=True)
    if broad:
        # Broad: keep taking opening chunks round-robin, evenly across documents.
        progress = True
        while progress:
            progress = any([take(d) for d in order])
    else:
        # Specific: fill remaining slots with the best chunks overall.
        rest = sorted(
            ((s, c["doc_id"]) for d in order for s, c in queues[d]),
            key=lambda x: -x[0],
        )
        for score, doc_id in rest:
            if score <= 0:
                break
            if not take(doc_id):
                break
    pos = {d: i for i, d in enumerate(order)}
    return sorted(chosen, key=lambda c: (pos[c["doc_id"]], c["idx"]))
