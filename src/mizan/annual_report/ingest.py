"""Manual intake of annual reports: PDF in a folder -> the most relevant note pages -> AI -> validated figures WITH their evidence quotes ->
data/evidence/<SYMBOL>.json (tiny, committed to git) -> the next Shariah run settles Criteria 1 and 6 for that stock.
Reuses the annual-report engine unchanged; only the source of the PDF differs."""
from __future__ import annotations

import dataclasses
import shutil
import tempfile
from pathlib import Path

from ..screeners.shariah.evidence import EvidenceStore
from .engine import run_batch
from .identify import Identifier
from .inbox import InboxReportProvider, parse_name
from .prompt import cautions
from .state import UNCHECKED, FAILED, FAILED_FINAL, AnalysisStore, QueueStore


class _Offline:
    """No network is needed: the report is on your disk (the company name is only a hint; the report states it)."""
    def get_info(self, symbol):
        raise RuntimeError("offline")


def run_ingest(*, inbox, evidence_dir, state_dir, llm, cfg, universe, mapper, only=None, dry_run=False, now=None, sleep=None, names=None) -> dict:
    provider = InboxReportProvider(inbox)
    identified, unidentified = {}, []
    if names:                                                      # files saved on a phone keep their own names: read the company from the title pages
        ident, known = Identifier(names, universe), set(universe)
        for p in provider.files():
            if parse_name(p)[0] in known:
                continue
            guess, why = ident.identify_file(p)
            if guess:
                provider.aliases[p.name] = guess
                identified[p.name] = (guess, why)
            else:
                unidentified.append((p.name, why))
    present, uni = provider.symbols(), set(universe)
    out = {"identified": identified, "unidentified": unidentified, "aliases": dict(provider.aliases), "found": present, "unknown": [s for s in present if s not in uni], "skipped_not_selected": [], "already_done": [],
           "results": [], "failed": {}, "stopped": None, "tokens": 0}
    todo = [s for s in present if s in uni and (not only or s in only)]
    out["skipped_not_selected"] = [s for s in present if s in uni and only and s not in only]
    if not todo:
        return out
    tmp = None
    if dry_run:                                          # preview only: nothing is written to your evidence folder
        tmp = Path(tempfile.mkdtemp(prefix="mizan_ingest_"))
        evidence_dir, state_dir = tmp / "evidence", tmp / "state"
    try:
        # a file on your own disk needs no throttle, no daily look-up cap and no waiting period: a revised PDF is picked up straight away
        local_cfg = dataclasses.replace(cfg, discovery_requests_per_minute=60000.0, discovery_per_day=100000, recheck_done_days=0, recheck_missing_days=0)
        queue = QueueStore(Path(state_dir) / "state" / "annual_report" / "queue.json")
        reset = False
        for sym, e in queue.entries.items():                                       # you fixed the PDF: try again now, not after the back-off
            if sym in todo and e["status"] in (FAILED, FAILED_FINAL):
                e.update(status=UNCHECKED, attempts=0, retry_after=None, last_checked=None)
                reset = True
        if reset:
            queue.save()
        rep = run_batch(todo, store_dir=state_dir, provider=provider, llm=llm, evidence=EvidenceStore(evidence_dir), dm=_Offline(),
                        mapper=mapper, cfg=local_cfg, now=now, **({"sleep": sleep} if sleep else {}))
        out.update(stopped=rep.stopped, failed=dict(rep.failed), tokens=rep.tokens_in + rep.tokens_out)
        out["already_done"] = [s for s in todo if s not in rep.processed and s not in rep.failed]
        analyses, store = AnalysisStore(Path(state_dir) / "state" / "annual_report" / "analyses"), EvidenceStore(evidence_dir)
        for s in rep.processed:
            rec = analyses.records(s)[-1]
            fy = rec.get("fiscal_year_end")
            out["results"].append({"symbol": s, "fy_end": fy, "status": rec["status"], "rejected": rec.get("fields_rejected", {}), "pages": rec.get("pages_sent", []),
                                   "fields": {f: {"value_cr": r["value_cr"], "evidence": r["evidence"], "cautions": cautions(r["evidence"])}
                                              for f, r in store.get(s).items() if r.get("fy_end") == fy}})
    finally:
        if tmp:
            shutil.rmtree(tmp, ignore_errors=True)
    return out
