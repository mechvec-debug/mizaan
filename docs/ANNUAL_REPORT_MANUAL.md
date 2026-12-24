# Annual reports without BSE: the manual route

BSE refuses requests from programs, so Criteria 1 (core business) and 6 (non-compliant investments) cannot be settled automatically.
YOU do the one step a program cannot do (get the PDF to the system); everything after that is automatic and uses the same engine as
the daily annual-report batch (page selection, AI, validation, evidence with its quote, token budget).

**What to fetch:** `python scripts/annual_report_todo.py` lists the stocks waiting ONLY for an annual report, most interesting first
(actionable Swing Setups and execution-ready Quality Value Rebound stocks on top), the exact file name to use and a page where the report
is one click away. Reports for a March year-end usually appear from about August.

## Route A - from your phone, starts by itself (recommended)

1. On github.com open the repository (on a phone use the browser, menu > *Desktop site*) > **Releases** > **Draft a new release**.
2. **Choose a tag**: type `reports-20261212` (it MUST start with `reports`) and pick *Create new tag on publish*. Target: `main`.
3. **Attach the PDFs** - all 10-15 in one go (multi-select in the file picker). Any file names are fine: the company is read from each
   report's title pages. (Naming a file `SYMBOL__2026-03-31.pdf` is optional and the most reliable.) No 25 MB limit; nothing is stored in the repository.
4. Tap **Publish release** (not *Save draft*).
5. The workflow **Annual reports from a release** starts at once. For about 15 reports allow roughly 10 minutes. It reads each report, saves the evidence,
   refreshes the Shariah verdicts and publishes them. Open Actions > the run > **Summary** to read every figure with its quote and page, and the
   company each file was matched to. Pull to refresh in the app.
6. When everything succeeded the release (and its PDFs) is deleted automatically. If anything failed, the release stays: fix it (rename a file, or
   delete the bad one) and run Actions > *Annual reports from a release* > *Run workflow* with the same tag.
7. **Undo a wrong stock:** on github.com, branch `data`, delete `state/shariah_evidence/SYMBOL.json`, then run the Daily pipeline for `shariah`.

This route saves straight away (that is the point of "the moment I add the files"), so read the summary afterwards. A figure whose quote admits it is
"derived" or "estimated", or that comes from standalone statements, is never saved; the summary says why.

## Route A2 - upload to the data branch or paste links (you start it by hand)

1. **Get the PDFs to GitHub** (either way, or both):
   * **Upload:** open the repo on github.com, switch the branch (top-left dropdown) to **`data`**. First time only: *Add file > Create new
     file*, type `annual_reports_inbox/README.md` as the name (the slash makes the folder), write anything, commit. Then open that folder,
     *Add file > Upload files* and add the PDFs, named `SYMBOL__YEAR-END.pdf` (e.g. `FINCABLES__2026-03-31.pdf`), commit to `data`.
     GitHub's browser upload accepts up to 25 MB per file; on a phone use "Desktop site" if the button is hidden.
   * **Links:** no upload at all. In the next step paste the report links into the **reports** box:
     `FINCABLES 2026-03-31 https://.../report.pdf ; HINDZINC 2026-03-31 https://.../ar.pdf`. Works for any size, but some sites refuse
     downloads from GitHub's servers (the summary then says "upload the PDF instead").
2. **Preview:** Actions tab > **Annual reports intake** > *Run workflow* > mode **preview** (add the links if you use them). When it finishes,
   open the run and read its **Summary**: for every stock, the figures the AI found, each with the quote and page it came from, and
   anything it could not find. **Nothing is saved or deleted in preview.**
3. **Save:** if every quote supports its number, run the same workflow again with mode **save**. It saves the evidence, deletes the PDFs,
   refreshes the Shariah verdicts and publishes them. Pull to refresh in the phone app, open the stock under **Shariah**.
4. **If a quote is wrong:** do not save. If you already saved: on github.com (branch `data`) open `state/shariah_evidence/SYMBOL.json`, delete it,
   then run the Daily pipeline for `shariah` (or wait for the next scheduled run).

**Old reports are deleted:** after *save*, every PDF of that stock in the inbox (the new one and any older one) is removed. A PDF that failed,
or whose name is not a stock in your list, is kept so you can fix it and run again. The figures, their quotes and page numbers stay in the
evidence file, so the PDF itself is not needed again (re-download it from the company any time). GitHub keeps deleted files in its history
until you squash it: run **Data branch maintenance** with `SQUASH` now and then to reclaim the space.

## Route B - on your PC (same engine, with the scripts)
1. Save the PDF in `annual_reports_inbox/` (project folder) as `SYMBOL__YEAR-END.pdf`.
2. `python scripts/ingest_annual_reports.py --dry-run` (preview), then without `--dry-run` to save to `data/evidence/`.
3. `git add data/evidence` > commit > `git pull --rebase origin main` > `git push origin HEAD:main`, then run the Daily pipeline for `shariah`.

## How the AI is shown the report
It never sees a whole report. It gets up to 12 pages: the best 4 for each of three topics (investments, other income, revenue/segments), so a
long segment note cannot push the investments note out. It is told to prefer the audited notes over the Management Discussion, to use
CONSOLIDATED figures, to write the components as `item + item = total` so you can check the sum, and to say the unit exactly as printed (the CODE converts lakh / million to crore, never the AI). It is asked for the **total investments on the balance sheet**, which every report states, so Criterion 6 can be proven whenever that total is under 33% of total assets; the exact non-compliant amount is optional. A figure whose own quote says it is "derived", "estimated" or "not shown" is rejected. Roughly 20,000 tokens per stock.

## Rules the system keeps
* **Nothing is guessed.** A figure the AI cannot find is *not written*; the criterion stays PENDING. 0 is accepted only when the report states
  nil. Every figure is stored with its quote, the fiscal year, the model and the source.
* **Same fiscal year only.** Evidence counts only for the SAME fiscal year as the statements it completes; put the year in the file name.
* **Same file, same result.** An identical PDF is never analysed twice; a revised one is picked up.
* **You are the final check.** Read the quotes. In particular for Criterion 6: confirm the amount really is what you count as non-compliant
  (bonds, debentures, interest-bearing deposits, debt funds) and that it comes from the audited note.
* **Limits still apply:** at most 100 stocks per run and the daily token budget in `config/app.yaml`.

## Needs
`GEMINI_API_KEY` (a GitHub secret for Route A; `.env` for Route B), and `annual_report.daily_token_budget` / `requests_per_minute` /
`model` set in `config/app.yaml` **and pushed** (GitHub runs use the repository's copy, not the one on your PC).

## If BSE access ever works
Nothing here is wasted: the automatic batch writes the same kind of evidence, and a record for the right fiscal year is used wherever it comes from.

## Reading the dry-run output
* **pages shown to the AI** lists the page numbers it was given: if a note you expect is missing from that list, the page picker missed it - tell me the stock.
* **NOT written - not found in the extract - <reason>**: the reason is the AI's own words (e.g. "the investments note is not in the pages provided").
* **CHECK: standalone figure** means the quote is from the standalone statements while the ratios use consolidated ones: confirm the company has no consolidated statements, or discard the figure.
* Criterion 6 now needs only `total_investments`; `non_compliant_investments` is optional.
