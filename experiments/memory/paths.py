"""Counterfactual reading paths. Every pair of tasks opens the same middle record."""

import json

from evaluate import collection, read

from pcp.desktop_relevance import MemoryIndex


def compare(*, links=True):
    cases = read("paths.tsv")
    notes, ids = collection(cases, ["left", "right", "junction", "left_answer", "right_answer"], 832)
    if links:
        for row in cases:
            for side in ["left", "right"]:
                key = ids[row[side]]
                notes[key] += f" See note.{ids[row['junction']]}."
    idx = MemoryIndex(notes)
    report = {}
    for mode in ("last_only", "trail"):
        items = []
        for row in cases:
            mid = ids[row["junction"]]
            for side in ("left", "right"):
                first = ids[row[side]]
                target = ids[row[side + "_answer"]]
                other = ids[row[("left" if side == "right" else "right") + "_answer"]]
                path = (first, mid) if mode == "trail" else (mid,)
                top = idx.recommend(path=path, covered=(first,), limit=25)
                ranks = {r.key: i for i, r in enumerate(top, 1)}
                items.append(
                    dict(
                        case=row["group"],
                        side=side,
                        rank=ranks.get(target, 999),
                        alternative=ranks.get(other, 999),
                    )
                )
        report[mode] = {
            "observations": len(items),
            "first": sum(r["rank"] == 1 for r in items),
            "top3": sum(r["rank"] <= 3 for r in items),
            "top5": sum(r["rank"] <= 5 for r in items),
            "right_branch_first": sum(r["rank"] < r["alternative"] for r in items),
            "cases": items,
        }
    return report


if __name__ == "__main__":
    print(json.dumps({"linked": compare(), "unlinked": compare(links=False)}, indent=2))
