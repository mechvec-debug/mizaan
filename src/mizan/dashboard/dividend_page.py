"""Mizan dashboard page for Dividend Quality Screener.

Reuses Mizan's shared universe, fundamental/data.json, and cached raw/info/yahoo/*.json
(zero separate NSE downloads and zero extra Yahoo Finance calls).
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
            "Price (₹)": d.get("price"),
            "Market Cap (₹ Cr)": r.get("market_cap_cr"),
            "TTM Yield (%)": r.get("ttm_yield_pct"),
            "5Y Avg/Med Yield (%)": r.get("median_yield_pct") if r.get("median_yield_pct") is not None else d.get("five_year_avg_yield_pct"),
            "TTM Div (₹)": d.get("ttm_div"),
            "Last Div (₹)": d.get("last_div_value"),
            "Last Div Date": d.get("last_div_date") or "",
            "Ex-Div Date": d.get("ex_dividend_date") or "",
            "Payout (%)": r.get("payout_ratio_pct"),
            "Payout Status": d.get("payout_status") or "Unknown",
            "D/E": r.get("debt_to_equity"),
            "ROCE (%)": r.get("roce_pct"),
            "ROE (%)": d.get("roe_pct"),
            "Growth (%)": d.get("earnings_growth_pct"),
            "FCF (₹ Cr)": d.get("fcf_cr"),
            "P/E": d.get("pe"),
            "Score": r.get("quality_score"),
            "Grade": d.get("grade") or "",
            "Special Spike": bool(d.get("special_spike", False)),
            "Industry": d.get("industry") or "Other",
            "Div Source": d.get("div_source") or "missing",
            "Tech Action": t.get("action") or "",
            "Tech Grade": t.get("grade") or "",
            "AnnualDivHistory": d.get("annual_div_history") or {},
        })
    df = pd.DataFrame(rows)
    numeric_cols = [
        "Price (₹)", "Market Cap (₹ Cr)", "TTM Yield (%)", "5Y Avg/Med Yield (%)",
        "TTM Div (₹)", "Last Div (₹)", "Payout (%)", "D/E", "ROCE (%)",
        "ROE (%)", "Growth (%)", "FCF (₹ Cr)", "P/E", "Score",
    ]
    for col in numeric_cols:
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce")
    return df


def _fmt_avg_pct(series: pd.Series) -> str:
    clean = series.dropna()
    return f"{clean.mean():.2f}%" if not clean.empty else "0.00%"


def _load_or_build(ctx, out_dir: Path, force_rebuild: bool = False):
    sources = discover_sources(Path(ctx.store))
    div_path = sources["dividend"]

    if not force_rebuild and div_path is not None and div_path.exists():
        try:
            payload = json.loads(div_path.read_text(encoding="utf-8"))
            records = extract_records(payload)
            if records:
                return (
                    records,
                    f"Loaded published file: {div_path}",
                    None,
                    {"sources": {k: str(v) if v else None for k, v in sources.items()}},
                )
        except (OSError, json.JSONDecodeError):
            pass

    res, diag = build_dividend_scan(ctx, DividendConfig(keep_non_passing_records=True))
    return res.records, "Computed in memory from cached Mizan data (zero Yahoo calls)", res, diag


def render_dividend(st, ctx, session, spec=None) -> None:
    st.title("💰 Sami's Dividend Quality Screener")
    st.caption(
        "Dividend-focused screen reusing Mizan's shared universe, fundamental/data.json, "
        "and cached raw/info/yahoo JSON files (no extra NSE or Yahoo requests)."
    )

    out_dir = Path(ctx.store) / "results" / "technical"

    top1, top2, top3 = st.columns([2, 1.5, 1.5])
    recompute = top2.button("🔄 Recompute from Cached Data", use_container_width=True)
    publish_clicked = False
    if session is not None and session.is_admin:
        publish_clicked = top3.button("💾 Publish to results\\technical", use_container_width=True)
    else:
        top3.caption("Sign in as admin to publish JSON to disk (or run CLI).")

    records, origin_msg, scan_res, diag = _load_or_build(
        ctx, out_dir, force_rebuild=(recompute or publish_clicked)
    )
    top1.caption(origin_msg)

    if publish_clicked and scan_res is not None:
        paths = write_outputs(scan_res, out_dir)
        st.success(f"Published `{paths['alerts']}` and `{paths['report']}`.")

    if not records:
        st.warning("No dividend records could be loaded or computed yet.")
        with st.expander("Data Sources & Field Diagnostics", expanded=True):
            st.json(diag)
        return

    df = _records_to_df(records)

    with st.expander("Dividend Filter & Post-Tax Settings", expanded=True):
        f1, f2, f3, f4 = st.columns(4)
        min_mcap = f1.number_input("Min Market Cap (₹ Cr)", min_value=0, value=1000, step=500, key="div_mcap")
        min_yield = f2.slider("Min TTM Yield (%)", 0.0, 15.0, 1.5, 0.25, key="div_yield")
        max_de = f3.slider("Max D/E", 0.0, 3.0, 0.50, 0.05, key="div_de")
        min_ret = f4.slider("Min ROCE / ROE (%)", 0.0, 50.0, 12.0, 1.0, key="div_ret")

        g1, g2, g3, g4 = st.columns(4)
        payout_range = g1.slider("Payout Ratio Range (%)", 0, 150, (0, 100), 5, key="div_payout")
        tax_slab = g2.selectbox("Marginal Tax Slab (%)", [0, 5, 10, 15, 20, 30], index=5, key="div_tax")
        corpus = g3.number_input("Target Corpus (₹)", min_value=10000, value=1000000, step=50000, key="div_corpus")
        exclude_spikes = g4.checkbox("Exclude Special-Dividend Spikes", value=False, key="div_no_spike")

        h1, h2, h3 = st.columns(3)
        require_pos_growth = h1.checkbox("Require Positive Earnings Growth", value=False, key="div_pos_g")
        keep_na_de = h2.checkbox("Keep N/A D/E (Banks / NBFCs)", value=True, key="div_keep_na_de")
        show_tech = h3.checkbox("Show Technical Signal Overlay", value=False, key="div_show_tech")

    # Post-tax income calculation (slab + 4% cess) & ₹10,000 resident TDS flag per company/year
    eff_tax = (tax_slab / 100.0) * 1.04
    df["Post-Tax Yield (%)"] = (df["TTM Yield (%)"] * (1.0 - eff_tax)).round(2)
    df["Est. Gross Div (₹/yr)"] = (corpus * (df["TTM Yield (%)"] / 100.0)).round(0)
    df["Est. Net Div (₹/yr)"] = (corpus * (df["Post-Tax Yield (%)"] / 100.0)).round(0)
    df["TDS Applies (>₹10k)"] = df["Est. Gross Div (₹/yr)"].apply(
        lambda x: "Yes (10%)" if pd.notna(x) and x > 10000 else ("No" if pd.notna(x) else "")
    )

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

    fdf = df[mask].sort_values(["TTM Yield (%)", "Score"], ascending=[False, False], na_position="last").reset_index(drop=True)

    if df["TTM Yield (%)"].notna().sum() == 0:
        st.warning(
            "No dividend payout values loaded from cached files yet. "
            "Check 'raw_info_dir' and 'yahoo_info_hits' under Diagnostics below."
        )

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Passing Dividend Stocks", f"{len(fdf)} / {len(df)}")
    c2.metric("Avg TTM Yield", _fmt_avg_pct(fdf["TTM Yield (%)"]))
    c3.metric("Avg Post-Tax Yield", _fmt_avg_pct(fdf["Post-Tax Yield (%)"]))
    net_clean = fdf["Est. Net Div (₹/yr)"].dropna()
    c4.metric(
        "Equal-Weight Net Income",
        f"₹{net_clean.mean():,.0f}/yr" if not net_clean.empty else "₹0/yr",
    )

    if fdf.empty:
        st.info("No stocks matched the active dividend filters. Loosen the sliders above to view more candidates.")
    else:
        # Pure dividend-first column order (technical columns hidden unless toggled on)
        display_cols = [
            "Symbol",
            "Company",
            "Price (₹)",
            "Market Cap (₹ Cr)",
            "TTM Yield (%)",
            "5Y Avg/Med Yield (%)",
            "Post-Tax Yield (%)",
            "TTM Div (₹)",
            "Last Div (₹)",
            "Ex-Div Date",
            "Est. Net Div (₹/yr)",
            "TDS Applies (>₹10k)",
            "Payout (%)",
            "Payout Status",
            "D/E",
            "ROCE (%)",
            "ROE (%)",
            "Growth (%)",
            "FCF (₹ Cr)",
            "P/E",
            "Score",
            "Special Spike",
            "Industry",
            "Div Source",
        ]
        if show_tech:
            display_cols.extend(["Tech Action", "Tech Grade"])

        if px is not None:
            col_l, col_r = st.columns(2)
            plot_df = fdf.dropna(subset=["TTM Yield (%)"]).copy()
            if not plot_df.empty:
                with col_l:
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
                        title="Dividend Yield vs. Capital Efficiency (ROCE / ROE)",
                        hover_data={
                            "5Y Avg/Med Yield (%)": ":.2f",
                            "Payout (%)": ":.1f",
                            "D/E": ":.2f",
                            "Bubble Size": False,
                        },
                        color_discrete_map={
                            "Sustainable (<=70%)": "#16a34a",
                            "High (70%-95%)": "#eab308",
                            "Stretched (>95%)": "#dc2626",
                            "Unknown": "#6b7280",
                        },
                        height=380,
                    )
                    fig.update_traces(textposition="top center")
                    st.plotly_chart(fig, use_container_width=True)

                with col_r:
                    top_cash = plot_df.dropna(subset=["Est. Net Div (₹/yr)"]).head(12)
                    bar_cash = px.bar(
                        top_cash,
                        x="Symbol",
                        y="Est. Net Div (₹/yr)",
                        color="Payout Status",
                        text="Est. Net Div (₹/yr)",
                        title=f"Est. Post-Tax Annual Income on ₹{corpus:,.0f} (Top 12)",
                        height=380,
                    )
                    bar_cash.update_traces(texttemplate="₹%{text:,.0f}", textposition="outside")
                    st.plotly_chart(bar_cash, use_container_width=True)

        st.subheader("Dividend Quality Candidates")
        st.dataframe(
            fdf[display_cols],
            use_container_width=True,
            hide_index=True,
            column_config={
                "Price (₹)": st.column_config.NumberColumn(format="₹%.2f"),
                "Market Cap (₹ Cr)": st.column_config.NumberColumn(format="₹%.0f"),
                "TTM Yield (%)": st.column_config.NumberColumn(format="%.2f%%"),
                "5Y Avg/Med Yield (%)": st.column_config.NumberColumn(format="%.2f%%"),
                "Post-Tax Yield (%)": st.column_config.NumberColumn(format="%.2f%%"),
                "TTM Div (₹)": st.column_config.NumberColumn(format="₹%.2f"),
                "Last Div (₹)": st.column_config.NumberColumn(format="₹%.2f"),
                "Est. Net Div (₹/yr)": st.column_config.NumberColumn(format="₹%.0f"),
                "Payout (%)": st.column_config.NumberColumn(format="%.1f%%"),
                "D/E": st.column_config.NumberColumn(format="%.2f"),
                "ROCE (%)": st.column_config.NumberColumn(format="%.1f%%"),
                "ROE (%)": st.column_config.NumberColumn(format="%.1f%%"),
                "Growth (%)": st.column_config.NumberColumn(format="%.1f%%"),
                "FCF (₹ Cr)": st.column_config.NumberColumn(format="₹%.0f"),
                "P/E": st.column_config.NumberColumn(format="%.1f"),
            },
        )

        st.download_button(
            "Download Filtered Dividend Stocks (CSV)",
            data=fdf[display_cols].to_csv(index=False).encode("utf-8"),
            file_name="mizan_dividend_filtered.csv",
            mime="text/csv",
        )

        st.subheader("Dividend Payout Details & History")
        sym = st.selectbox("Inspect payout details for a stock:", fdf["Symbol"].tolist(), key="div_hist_sym")
        row = fdf[fdf["Symbol"] == sym].iloc[0]

        m1, m2, m3, m4 = st.columns(4)
        m1.metric("TTM Dividend / Share", f"₹{row['TTM Div (₹)']:.2f}" if pd.notna(row["TTM Div (₹)"]) else "—")
        m2.metric("Last Dividend / Share", f"₹{row['Last Div (₹)']:.2f}" if pd.notna(row["Last Div (₹)"]) else "—")
        m3.metric("Last Ex-Dividend Date", row["Ex-Div Date"] or "—")
        m4.metric(
            "5Y Avg / Median Yield",
            f"{row['5Y Avg/Med Yield (%)']:.2f}%" if pd.notna(row["5Y Avg/Med Yield (%)"]) else "—",
        )

        hist = row["AnnualDivHistory"]
        if hist:
            hdf = pd.DataFrame({"Year": list(hist.keys()), "DPS (₹)": list(hist.values())}).sort_values("Year")
            if px is not None:
                bar = px.bar(hdf, x="Year", y="DPS (₹)", text="DPS (₹)", title=f"{sym} Annual Dividend Per Share", height=300)
                bar.update_xaxes(type="category")
                st.plotly_chart(bar, use_container_width=True)
            else:
                st.bar_chart(hdf.set_index("Year"))
        else:
            st.caption(
                "Showing summary metrics from cached raw/info/yahoo JSON. Multi-year annual DPS bars "
                "require cached OHLCV Dividends history."
            )

    with st.expander("Data Sources & Field Diagnostics"):
        st.write(f"Target output folder: `{out_dir}`")
        st.write("Dividend data sources:", df["Div Source"].value_counts().to_dict())
        st.json(diag)
