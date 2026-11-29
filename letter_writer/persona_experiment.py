"""How many replies, and which readers? An experiment on :mod:`persona_read`.

For each letter of a drafted job, ``--replies`` (default 20) replies under three conditions:

- addressee: the person the letter is addressed to (the posting's contact role, else the hiring
  manager), asked every time;
- variants: as many variations of that person (experience, temperament, time, priorities);
- panel: recruiter, hiring manager, project manager, senior colleague and CEO, in equal shares.

Then resamples the replies to show what 2, 5 or 10 would have said: how far a letter's mean moves
(standard error) and how often they pick the same best letter as all replies do.

    python -m letter_writer.persona_experiment <opportunity_id> [--reader openai] [--replies 20]

Writes the report (.md, rewritten after each read so it can be watched) and every record (.json)
to trace/<company>.persona/.
"""
from __future__ import annotations

import argparse
import json
import math
import random
import statistics
import sys
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .persona_read import PANEL, format_header, format_read, load_job, out_stem, persona_read, reader_personas, variant_personas

SIZES = (2, 5, 10, 20)


def conditions(meta: Dict[str, Any], replies: int) -> Dict[str, Tuple[List[Dict[str, str]], int]]:
    """condition -> (readers, replies per reader)."""
    addressee = reader_personas(meta, ("addressee",))
    panel = reader_personas(meta, PANEL)
    return {
        "addressee": (addressee, replies),
        "variants": (variant_personas(addressee[0], replies), 1),
        "panel": (panel, max(1, replies // len(panel))),
    }


def reply_means(record: Dict[str, Any]) -> List[float]:
    return [r["mean"] for reader in record["readers"] for r in reader["replies"]]


def stability(means: Dict[str, List[float]], sizes: Sequence[int], draws: int = 2000, seed: int = 0) -> Dict[int, Dict[str, Any]]:
    """Per reply count N: each letter's standard error with N replies and, with two or more
    letters, the share of N-reply resamples (with replacement) whose best letter is the best by
    all replies. Resampling with replacement, N = all replies still shows the uncertainty left."""
    rng = random.Random(seed)
    best = max(means, key=lambda t: statistics.fmean(means[t]))
    out: Dict[int, Dict[str, Any]] = {}
    for n in sizes:
        row: Dict[str, Any] = {"se": {t: statistics.pstdev(v) / math.sqrt(n) for t, v in means.items()}}
        if len(means) > 1:
            same = sum(max(means, key=lambda t: statistics.fmean(rng.choices(means[t], k=n))) == best for _ in range(draws))
            row["same_best"] = same / draws
        out[n] = row
    return out


def _row(cells: Sequence[str]) -> str:
    return "| " + " | ".join(cells) + " |"


def summary(results: Dict[str, Dict[str, Dict[str, Any]]], sizes: Sequence[int]) -> str:
    letters = list(next(iter(results.values())))
    lines = ["## Summary", "", "Mean ± sd of the reply scores (1–5):", ""]
    lines += [_row(["condition", *letters, "best"]), _row(["---"] * (len(letters) + 2))]
    for cond, recs in results.items():
        means = {t: reply_means(r) for t, r in recs.items()}
        best = max(means, key=lambda t: statistics.fmean(means[t]))
        lines.append(_row([cond, *(f"{statistics.fmean(v):.2f} ± {statistics.pstdev(v):.2f}" for v in means.values()), best]))
    lines += [
        "",
        "With N replies: ± how far a letter's mean moves (standard error, the larger letter's)"
        + (" · share of resamples picking the same best letter as all replies" if len(letters) > 1 else "")
        + ":",
        "",
        _row(["condition", *(f"N={n}" for n in sizes)]),
        _row(["---"] * (len(sizes) + 1)),
    ]
    for cond, recs in results.items():
        st = stability({t: reply_means(r) for t, r in recs.items()}, sizes)
        cells = [f"±{max(st[n]['se'].values()):.2f}" + (f" · {st[n]['same_best']:.0%}" if "same_best" in st[n] else "") for n in sizes]
        lines.append(_row([cond, *cells]))
    panel = results.get("panel") or {}
    if panel:
        lines += ["", "Panel by reader (mean of its replies):", "", _row(["reader", *letters]), _row(["---"] * (len(letters) + 1))]
        panel_records = list(panel.values())
        for i, reader in enumerate(panel_records[0]["readers"]):
            lines.append(_row([reader["label"], *(f"{rec['readers'][i]['mean']:.2f}" for rec in panel_records)]))
    return "\n".join(lines) + "\n"


def main(argv: Optional[Sequence[str]] = None) -> int:
    p = argparse.ArgumentParser(prog="python -m letter_writer.persona_experiment", description=__doc__.split("\n")[0])
    p.add_argument("opportunity_id")
    p.add_argument("--reader", default="openai", help="vendor playing every reader (default openai)")
    p.add_argument("--replies", type=int, default=20, help="replies per condition and letter (default 20)")
    args = p.parse_args(argv)
    if args.replies < 2:
        p.error("--replies must be at least 2")

    from .client import get_client
    from .clients.base import ModelVendor

    meta, job_text, letters = load_job(args.opportunity_id)
    if not letters:
        print(f"{args.opportunity_id}: no drafted letters stored", file=sys.stderr)
        return 1
    client = get_client(ModelVendor(args.reader))
    conds = conditions(meta, args.replies)
    sizes = [n for n in SIZES if n < args.replies] + [args.replies]
    stem = out_stem(meta, args.opportunity_id, "experiment")
    setup = f"Experiment · reader vendor: {args.reader} · {args.replies} replies per condition and letter (panel: {conds['panel'][1]} per reader)"
    personas = [persona for readers, _ in conds.values() for persona in readers]
    report = [format_header(args.opportunity_id, meta, job_text, setup, personas)]
    report += [f"<details><summary>Letter: {t}</summary>\n\n{text}\n\n</details>\n" for t, text in letters]
    results: Dict[str, Dict[str, Dict[str, Any]]] = {c: {} for c in conds}
    print(f"{len(conds) * len(letters)} reads of {args.replies} replies; report: {stem}.md", flush=True)

    def save() -> None:
        stem.with_suffix(".md").write_text("\n".join(report), encoding="utf-8")
        stem.with_suffix(".json").write_text(json.dumps(results, indent=2, ensure_ascii=False), encoding="utf-8")

    for cond, (readers, samples) in conds.items():
        for title, text in letters:
            record = persona_read(text, job_text=job_text, meta=meta, client=client, personas=readers, samples=samples)
            results[cond][title] = record
            v = reply_means(record)
            print(f"{cond:9} · {title:14} · mean {statistics.fmean(v):.2f} ± {statistics.pstdev(v):.2f} over {len(v)} replies", flush=True)
            report.append(format_read(f"{cond} · {title}", "", record))
            save()
    report.insert(1, summary(results, sizes))
    save()
    print("\n" + report[1] + f"\nReader cost: ${client.total_cost:.2f} · saved {stem}.md and {stem}.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
