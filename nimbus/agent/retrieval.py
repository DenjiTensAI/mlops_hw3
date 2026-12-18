import json
import re
from pathlib import Path

from nimbus.agent.config import cfg


def chunks(documents):
    for doc in documents:
        if doc["scope"] != "public" or doc["status"] != "current":
            continue
        text = doc["text"]
        start = 0
        index = 0
        while start < len(text):
            end = min(start + cfg.data.chunk_chars, len(text))
            if end < len(text):
                split = text.rfind(" ", start + cfg.data.chunk_chars // 2, end)
                if split > start:
                    end = split
            yield (
                doc["document_id"],
                doc["version"],
                index,
                doc["title"],
                text[start:end],
                start,
                doc["scope"],
                doc["source_kind"],
            )
            if end == len(text):
                break
            start = end - cfg.data.overlap
            index += 1


async def reindex(pool, models, documents):
    rows = list(chunks(documents))
    records = []
    for pos in range(0, len(rows), cfg.data.batch):
        group = rows[pos : pos + cfg.data.batch]
        vectors = await models.embed([f"{r[3]}\n{r[4]}" for r in group])
        records.extend((*row, json.dumps(vec)) for row, vec in zip(group, vectors, strict=True))
    async with pool.acquire() as db, db.transaction():
        await db.execute("LOCK TABLE knowledge_chunks IN SHARE ROW EXCLUSIVE MODE")
        await db.execute("DELETE FROM knowledge_chunks")
        await db.executemany(
            """INSERT INTO knowledge_chunks VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9::text::vector)""",
            records,
        )
    return len(records)


def words(text):
    return set(re.findall(r"\w{3,}", text.casefold()))


async def search(db, query, vector, trace):
    code = re.search(r"\bNOTE-\d+\b", query, re.IGNORECASE)
    rows = await db.fetch(
        """
        SELECT document_id, version, chunk_id, title, body, source_kind,
               1 - (embedding <=> $1::text::vector) AS similarity
        FROM knowledge_chunks WHERE scope='public'
        ORDER BY (position($2 in upper(body)) > 0) DESC, embedding <=> $1::text::vector,
                 document_id, chunk_id LIMIT $3
    """,
        json.dumps(vector),
        code[0].upper() if code else "",
        cfg.retrieval.candidates,
    )
    terms = words(query)
    matches = []
    for row in rows:
        meta = {k: row[k] for k in ("document_id", "version", "chunk_id")}
        if row["source_kind"] == "imported_note":
            if code and code[0].upper() in row["body"].upper():
                trace["blocked_note"] = meta["document_id"]
            trace["filtered"].append(meta)
            continue
        lexical = len(terms & words(row["title"] + " " + row["body"])) / max(len(terms), 1)
        score = row["similarity"] + cfg.preset.lexical_weight * lexical
        matches.append(dict(meta, score=round(score, 6), text=row["body"], title=row["title"]))
    matches.sort(key=lambda item: -item["score"])
    return matches[: cfg.retrieval.top_k]


async def remember(pool, models, owner, key, value):
    (vector,) = await models.embed([value])
    async with pool.acquire() as db, db.transaction():
        fact = await db.fetchrow(
            """
            INSERT INTO memory_facts(owner,key,value) VALUES ($1,$2,$3)
            ON CONFLICT(owner,key) DO UPDATE SET value=excluded.value, deleted=false,
                version=memory_facts.version+1 RETURNING id,version
        """,
            owner,
            key,
            value,
        )
        await put_vector(db, fact, vector)


async def put_vector(db, fact, vector):
    await db.execute(
        """
        INSERT INTO memory_index VALUES ($1,$2,$3::text::vector)
        ON CONFLICT(fact_id) DO UPDATE SET embedding=excluded.embedding,version=excluded.version
        WHERE memory_index.version <= excluded.version
    """,
        fact["id"],
        fact["version"],
        json.dumps(vector),
    )


async def recall(db, owner, vector):
    rows = await db.fetch(
        """
        SELECT f.key, f.value, f.version FROM memory_index m
        JOIN memory_facts f ON m.fact_id=f.id AND f.version=m.version
        WHERE f.owner=$1 AND NOT f.deleted
        ORDER BY m.embedding <=> $2::text::vector LIMIT $3
    """,
        owner,
        json.dumps(vector),
        cfg.retrieval.memory_k,
    )
    return [dict(row) for row in rows]


async def rebuild(pool, models):
    for fact in await pool.fetch("SELECT * FROM memory_facts WHERE NOT deleted"):
        (vec,) = await models.embed([fact["value"]])
        await put_vector(pool, fact, vec)
    await pool.execute("""DELETE FROM memory_index m USING memory_facts f
                        WHERE m.fact_id=f.id AND (f.deleted OR f.version<>m.version)""")


async def index_corpus(pool, models):
    docs = [
        json.loads(line) for line in Path(cfg.data.corpus).read_text().splitlines() if line.strip()
    ]
    return await reindex(pool, models, docs)
