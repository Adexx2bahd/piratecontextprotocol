"""Deterministic, synthetic retrieval evaluation. Run from a checkout with the desktop sources."""

from __future__ import annotations

import csv
import json
import random
from pathlib import Path
from statistics import mean

from pcp.desktop_memory import MAX_RELATED, PAGE, SUGGESTIONS
from pcp.desktop_relevance import MemoryIndex

ROOT = Path(__file__).parent


def read(name):
    with (ROOT / name).open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream, delimiter="\t"))


def collection(rows, columns, seed):
    texts = [r[c] for r in rows for c in columns]
    random.Random(seed).shuffle(texts)
    ids = {text: str(i + 1) for i, text in enumerate(texts)}
    if len(ids) != len(texts):
        raise ValueError("A record occurs twice in the benchmark.")
    return {k: v for v, k in ids.items()}, ids


def tuning():
    pairs = read("pairs.tsv")
    notes, ids = collection(pairs, ["target", "distractor", "anchor"], 562)
    labels = []
    for semantic in [False, True]:
        index = MemoryIndex(notes, semantic=semantic)
        if semantic and not index.model:
            raise RuntimeError("The semantic run needs the Desktop model in this checkout.")
        ranks = []
        for r in pairs:
            sequence = index.recommend(path=(ids[r["anchor"]],), limit=MAX_RELATED)
            ranks.append(next((i for i, c in enumerate(sequence, 1) if c.key == ids[r["target"]]), 999))
        labels.append({f"hit@{k}": sum(rank <= k for rank in ranks) for k in (1, 3, 5)})
    return {"records": len(notes), "anchors": len(pairs), "lexical": labels[0], "hybrid": labels[1]}


def holdout():
    # The second set contains new subjects, two useful sources per anchor,
    # and deliberate distractors. Both sets use synthetic records only.
    tasks = read("holdout.tsv")
    notes, ids = collection(tasks, ["entry", "evidence_a", "evidence_b", "decoy"], 7013)
    result = {"records": len(notes), "anchors": len(tasks), "gold": 2 * len(tasks)}
    for semantic in [False, True]:
        index = MemoryIndex(notes, semantic=semantic)
        counts, queries, initial, baseline, steps, details = [], [], [], [], [], []
        for row in tasks:
            first = ids[row["entry"]]
            expected = {ids[row["evidence_a"]], ids[row["evidence_b"]]}
            top = index.recommend(path=(first,), limit=MAX_RELATED)[:SUGGESTIONS]
            found = {r.key for r in top} & expected
            direct = index.recommend(query=row["query"], limit=MAX_RELATED)[:SUGGESTIONS]
            initial.append(len({r.key for r in direct} & expected))
            query = index.search(row["query"], limit=MAX_RELATED)[:SUGGESTIONS]
            queries.append(len({r.key for r in query} & expected))
            counts.append(len(found))

            # The reader is already on 'entry'. Returning to the full list takes
            # one GET, then NEXT per page and one detail GET per desired note.
            def scan(wanted):
                return 0 if not wanted else len(wanted) + 1 + max((int(k) - 1) // PAGE for k in wanted)

            baseline.append(scan(expected))
            # Idealized choice with knowledge of which sources matter.
            # Count one READ TOGETHER if it can collect both. A single
            # suggested source can be read directly instead.
            steps.append(int(bool(found)) + scan(expected - found))
            details.append(
                {
                    "case": row["topic"],
                    "hits": len(found),
                    "query": queries[-1],
                    "direct_query": initial[-1],
                    "list_gets": baseline[-1],
                    "next_gets": steps[-1],
                }
            )
        result["hybrid" if semantic else "lexical"] = {
            "related@5": sum(counts),
            "both@5": counts.count(2),
            "any@5": sum(c > 0 for c in counts),
            "search@5": sum(queries),
            "direct_search@5": sum(initial),
            "list_gets": round(mean(baseline), 2),
            "next_gets": round(mean(steps), 2),
            "cases": details,
        }
    return result


if __name__ == "__main__":
    print(json.dumps({"development": tuning(), "separate": holdout()}, indent=2))
