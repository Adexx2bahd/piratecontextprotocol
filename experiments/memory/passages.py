"""Measure retrieval when evidence appears in the middle of a long project log.

All documents in the long group have the same structure and unrelated meeting
boilerplate. The matching line is embedded only in the middle, surrounded by
paragraphs that would otherwise dominate a document average. Decoys are short.
"""

import argparse
import json
import random
from statistics import median
from time import perf_counter

from evaluate import collection, read

from pcp.desktop_relevance import MemoryIndex

BACKGROUND = [
    "Annual review. The board checked the stationery inventory. A procurement meeting will take place later in the year.",
    "Review minutes. Attendees confirmed access to the shared archive. We will circulate the minutes for comments and additions.",
    "Die Besprechung beginnt mit einem kurzen Rückblick. Die Übersicht der Zuständigkeiten bleibt bis zur Neuwahl bestehen.",
    "Archive maintenance. The old records will be sorted into separate binders. Exact dates are still to be determined.",
    "Archiv. Die Sitzungsleitung dankt allen Teilnehmern und schließt die Sitzung. Der nächste Termin folgt per Rundmail.",
    "Planning. A new copy of these minutes will be available at reception and filed in the central office.",
]


def meeting_log(body, rng):
    lead = rng.choices(BACKGROUND, k=rng.randint(9, 17))
    trail = rng.choices(BACKGROUND, k=rng.randint(9, 17))
    return "\n\n".join([*lead, body, *trail])


def examples(seed):
    tasks = read("holdout.tsv")
    notes, ids = collection(tasks, ["entry", "evidence_a", "evidence_b", "decoy"], 7013)
    rng = random.Random(seed)
    for task in tasks:
        for field in ("evidence_a", "evidence_b"):
            body = task[field]
            notes[ids[body]] = meeting_log(body, rng)
    return tasks, notes, ids


def measure(seed, passages):
    tasks, notes, ids = examples(seed)
    setup = perf_counter()
    index = MemoryIndex(notes, passages=passages)
    build = perf_counter() - setup
    reports = []
    for task in tasks:
        gold = {ids[task[name]]: task[name] for name in ("evidence_a", "evidence_b")}
        start = perf_counter()
        items = index.recommend(path=(ids[task["entry"]],), limit=25, visible=range(5))[:5]
        ms = round(1000 * (perf_counter() - start), 1)
        alone = 0
        after = 0
        for source in gold:
            target = next(k for k in gold if k != source)
            for path in [(source,), (ids[task["entry"]], source)]:
                # Check both directions even if the first menu had no match.
                hit = any(r.key == target for r in index.recommend(path=path, limit=25, visible=range(5))[:5])
                if len(path) == 1:
                    alone += hit
                else:
                    after += hit
        reports.append(
            dict(
                topic=task["topic"],
                hits=sum(c.key in gold for c in items),
                in_excerpt=sum(c.key in gold and gold[c.key] in c.snippet for c in items),
                alone=alone,
                after=after,
                ms=ms,
            )
        )
    return dict(
        records=len(notes),
        cases=len(reports),
        evidence=2 * len(reports),
        seed=seed,
        hits=sum(r["hits"] for r in reports),
        excerpts=sum(r["in_excerpt"] for r in reports),
        from_long_note=sum(r["alone"] for r in reports),
        after_long_note=sum(r["after"] for r in reports),
        setup_seconds=round(build, 2),
        median_ms=median(r["ms"] for r in reports),
        details=reports,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=1730)
    parser.add_argument("--baseline", action="store_true")
    args = parser.parse_args()
    print(json.dumps(measure(args.seed, not args.baseline), indent=2))
