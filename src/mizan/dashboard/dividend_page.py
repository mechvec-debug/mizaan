"""Mizan dashboard page for Dividend Quality Screener.

Reads dividend_alerts.json if published, or computes live in memory from existing
fundamental + technical outputs (zero Yahoo/NSE calls).
"""
from __future__ import annotations

import json
from pathlib import Path

import pandas as pd

from mizan.screeners.dividend.config import DividendConfig
from mizan.screeners.dividend.run import build_dividend_scan, discover_sources, extract_records
from mizan.screeners.dividend.scanner import write_outputs


try:
    import plotly.express as px
except ImportError:
    px = None


def _records_to_df(records: list[dict]) -> pd.DataFrame:
    rows = []
    for r in records:
        d = r.get("details", {}) or {}
        t = d.get("technical", {}) or {}
        rows.append({
            "Symbol": r.get("ticker"),
            "Company": d.get("company") or r.get("ticker"),
            "Industry": d.get("industry") or "Other",
            "State": r.get("action"),
            "Grade": d.get("grade") or "",
            "Tech Action": t.get("action") or "",
            "Tech Grade": t.get("grade") or "",
            "Price (₹)": d.get("price"),
            "Market Cap (₹ Cr)": r.get("market_cap_cr"),
            "TTM Yield (%)": r.get("ttm_yield_pct"),
            "Median Yield (%)": r.get("median_yield_pct"),
            "Post-Tax Yield (%)": r.get("post_tax_yield_pct"),
            "Payout (%)": r.get("payout_ratio_pct"),
            "Payout Status": d.get("payout_status") or "Unknown",
            "D/E": r.get("debt_to_equity"),
            "ROCE (%)": r.get("roce_pct"),
            "ROE (%)": d.get("roe_pct"),
            "Growth (%)": d.get("earnings_growth_pct"),
            "Score": r.get("quality_score"),
            "Special Spike": bool(d.get("special_spike", False)),
            "Div Source": d.get("div_source") or "missing",
            "AnnualDivHistory": d.get("annual_div_history") or {},
        })
    df = pd.DataFrame(rows)
    numeric_cols = [
        "Price (₹)", "Market Cap (₹ Cr)", "TTM Yield (%)", "Median Yield (%)",
        "Post-Tax Yield (%)", "Payout (%)", "D/E", "ROCE (%)", "ROE (%)",
        "Growth (%)", "Score",
    ]
    for col in numeric_cols:
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce")
    return df


def _load_or_build(ctx, out_dir: Path, force_rebuild: bool = False):
    sources = discover_sources(Path(ctx.store))
    div_path = sources["dividend"]

    if not force_rebuild and div_path is not None and div_path.exists():
        try:
            payload = json.loads(div_path.read_text(encoding="utf-8"))
            records = extract_records(payload)
            if records:
                return records, f"Loaded published file: {div_path}", None, {"sources": {k: str(v) if v else None for k, v in sources.items()}}
        except (OSError, json.JSONDecodeError):
            pass

    res, diag = build_dividend_scan(ctx, DividendConfig(keep_non_passing_records=True))
    return res.records, "Computed in memory from existing fundamental + technical outputs", res, diag


def render_dividend(st, ctx, session, spec=None) -> None:
    st.title("💰 Dividend Quality Screener")
    st.caption(
        "Reuses Mizan's shared universe, fundamental metrics, and technical signals "
        "(no separate NSE download or duplicate Yahoo Finance requests)."
    )

    out_dir = Path(ctx.store) / "results" / "technical"

    top1, top2, top3 = st.columns([2, 1.5, 1.5])
    recompute = top2.button("🔄 Recompute from Existing Data", use_container_width=True)
    publish_clicked = False
    if session is not None and session.is_admin:
        publish_clicked = top3.button("💾 Publish to results\\technical", use_container_width=True)
    else:
        top3.caption("Sign in as admin to publish JSON to disk (or run CLI).")

    records, origin_msg, scan_res, diag = _load_or_build(ctx, out_dir, force_rebuild=(recompute or publish_clicked))
    top1.caption(origin_msg)

    if publish_clicked and scan_res is not None:
        paths = write_outputs(scan_res, out_dir)
        st.success(f"Published `{paths['alerts']}` and `{paths['report']}`.")

    if not records:
        st.warning("No dividend records could be loaded or computed yet.")
        with st.expander("Data Sources & Diagnostics", expanded=True):
            st.json(diag)
        return

    df = _records_to_df(records)

    # Filter controls kept in the main area so the left-hand navigation stays clean
    with st.expander("Filter & Post-Tax Settings", expanded=True):
        f1, f2, f3, f4 = st.columns(4)
        min_mcap = f1.number_input("Min Market Cap (₹ Cr)", min_value=0, value=1000, step=500, key="div_mcap")
        min_yield = f2.slider("Min TTM Yield (%)", 0.0, 15.0, 3.5, 0.25, key="div_yield")
        max_de = f3.slider("Max D/E", 0.0, 3.0, 0.50, 0.05, key="div_de")
        min_ret = f4.slider("Min ROCE / ROE (%)", 0.0, 50.0, 12.0, 1.0, key="div_ret")

        g1, g2, g3, g4 = st.columns(4)
        payout_range = g1.slider("Payout Ratio Range (%)", 0, 150, (10, 95), 5, key="div_payout")
        tax_slab = g2.selectbox("Marginal Tax Slab (%)", [0, 5, 10, 15, 20, 30], index=5, key="div_tax")
        corpus = g3.number_input("Target Corpus (₹)", min_value=10000, value=1000000, step=50000, key="div_corpus")
        only_tech_zone = g4.checkbox("Only Technical Buy/Zone", value=False, key="div_tech_zone")

        h1, h2, h3 = st.columns(3)
        exclude_spikes = h1.checkbox("Exclude Special-Dividend Spikes", value=False, key="div_no_spike")
        require_pos_growth = h2.checkbox("Require Positive Earnings Growth", value=False, key="div_pos_g")
        keep_na_de = h3.checkbox("Keep N/A D/E (Banks / NBFCs)", value=True, key="div_keep_na_de")

    # Recompute post-tax yield dynamically from sidebar-independent tax slab & cess (4%)
    eff_tax = (tax_slab / 100.0) * 1.04
    df["Post-Tax Yield (%)"] = (df["TTM Yield (%)"].fillna(0) * (1.0 - eff_tax)).round(2)
    df["Est. Net Div (₹/yr)"] = (corpus * (df["Post-Tax Yield (%)"] / 100.0)).round(0)

    eff_ret = df["ROCE (%)"].fillna(df["ROE (%)"])
    de_ok = (df["D/E"] <= max_de) | (df["D/E"].isna() if keep_na_de else False)
    payout_ok = df["Payout (%)"].between(payout_range[0], payout_range[1]) | df["Payout (%)"].isna()

    mask = (
        (df["Market Cap (₹ Cr)"].fillna(0) >= min_mcap)
        & (df["TTM Yield (%)"].fillna(0) >= min_yield)
        & de_ok
        & (eff_ret.fillna(0) >= min_ret)
        & payout_ok
    )
    if exclude_spikes:
        mask &= ~df["Special Spike"]
    if require_pos_growth:
        mask &= df["Growth (%)"].fillna(-1) > 0
    if only_tech_zone:
        mask &= df["State"] == "DIVIDEND_BUY_ZONE"

    fdf = df[mask].sort_values(["Score", "TTM Yield (%)"], ascending=[False, False]).reset_index(drop=True)

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Passing Stocks", f"{len(fdf)} / {len(df)}")
    c2.metric("Avg TTM Yield", f"{fdf['TTM Yield (%)'].mean():.2f}%" if not fdf.empty else "0.00%")
    c3.metric("Avg Post-Tax Yield", f"{fdf['Post-Tax Yield (%)'].mean():.2f}%" if not fdf.empty else "0.00%")
    c4.metric("Equal-Weight Net Income", f"₹{fdf['Est. Net Div (₹/yr)'].mean():,.0f}/yr" if not fdf.empty else "₹0/yr")

    if fdf.empty:
        st.info("No stocks matched the active filters. Loosen sliders or inspect Diagnostics below if values look blank.")
    else:
        if px is not None:
            plot_df = fdf.copy()
            plot_df["Efficiency (%)"] = plot_df["ROCE (%)"].fillna(plot_df["ROE (%)"]).fillna(0)
            plot_df["Bubble Size"] = plot_df["Market Cap (₹ Cr)"].fillna(1000).clip(lower=500)
            fig = px.scatter(
                plot_df,
                x="Efficiency (%)",
                y="TTM Yield (%)",
                size="Bubble Size",
                color="Payout Status",
                hover_name="Company",
                text="Symbol",
                hover_data={"Market Cap (₹ Cr)": ":,.0f", "D/E": ":.2f", "Score": ":.1f", "Bubble Size": False},
                height=390,
            )
            fig.update_traces(textposition="top center")
            st.plotly_chart(fig, use_container_width=True)

        display_df = fdf.drop(columns=["AnnualDivHistory"])
        st.dataframe(display_df, use_container_width=True, hide_index=True)

        st.download_button(
            "Download Filtered Dividend Stocks (CSV)",
            data=display_df.to_csv(index=False).encode("utf-8"),
            file_name="mizan_dividend_filtered.csv",
            mime="text/csv",
        )

        sym = st.selectbox("5Y Annual Dividend History", fdf["Symbol"].tolist(), key="div_hist_sym")
        hist = fdf.loc[fdf["Symbol"] == sym, "AnnualDivHistory"].iloc[0]
        if hist:
            hdf = pd.DataFrame({"Year": list(hist.keys()), "DPS (₹)": list(hist.values())}).sort_values("Year")
            if px is not None:
                bar = px.bar(hdf, x="Year", y="DPS (₹)", text="DPS (₹)", title=f"{sym} Annual Dividend Per Share", height=300)
                bar.update_xaxes(type="category")
                st.plotly_chart(bar, use_container_width=True)
            else:
                st.bar_chart(hdf.set_index("Year"))
        else:
            st.caption("No multi-year dividend history found in cached OHLCV/fundamental data for this symbol.")

    with st.expander("Data Sources & Field Diagnostics"):
        st.write(f"Target output folder: `{out_dir}`")
        st.write("Dividend data sources:", df["Div Source"].value_counts().to_dict())
        st.json(diag)
