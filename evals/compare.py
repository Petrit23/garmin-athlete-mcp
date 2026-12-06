"""Compare two eval result files side by side, e.g. the full tool menu vs the analysis menu.

    python evals/compare.py evals/results/<full>.json evals/results/<analysis>.json
"""

from __future__ import annotations

import json
import statistics
import sys
from collections import defaultdict
from pathlib import Path


def summarise(path: str) -> tuple[str, dict, dict]:
    data = json.loads(Path(path).read_text())
    by_case: dict[str, list[dict]] = defaultdict(list)
    for r in data["results"]:
        by_case[r["id"]].append(r)

    def agg(rows: list[dict]) -> dict:
        usage = [r.get("usage") or {} for r in rows]
        return {
            "pass": f"{sum(r['pass'] for r in rows)}/{len(rows)}",
            "calls": statistics.fmean(len(r["tools_called"]) for r in rows),
            "in_tok": statistics.fmean(u.get("input_tokens", 0) for u in usage),
            "out_tok": statistics.fmean(u.get("output_tokens", 0) for u in usage),
            "secs": statistics.fmean(r["seconds"] for r in rows),
        }

    return data.get("tools_menu", "?"), {k: agg(v) for k, v in by_case.items()}, agg(data["results"])


def main() -> int:
    if len(sys.argv) != 3:
        print(__doc__)
        return 2
    (name_a, cases_a, tot_a), (name_b, cases_b, tot_b) = summarise(sys.argv[1]), summarise(sys.argv[2])
    cols = ("pass", "calls", "in_tok", "out_tok", "secs")

    def fmt(row: dict) -> str:
        return "  ".join(f"{row[c]:>7}" if isinstance(row[c], str) else f"{row[c]:>7.0f}" if c.endswith("tok")
                         else f"{row[c]:>7.1f}" for c in cols)

    print(f"{'case':<20}  {name_a + ' ' + '/'.join(cols):<48} | {name_b}")
    for case in sorted(set(cases_a) | set(cases_b)):
        a, b = cases_a.get(case), cases_b.get(case)
        print(f"{case:<20}  {fmt(a) if a else '-':<48} | {fmt(b) if b else '-'}")
    print(f"{'TOTAL':<20}  {fmt(tot_a):<48} | {fmt(tot_b)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
