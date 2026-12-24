/*
 * Data models for the three Mizan screeners, matching published/v1/*.json field-for-field (a Python test keeps them in sync).
 * Needs kotlinx.serialization (plugin + "org.jetbrains.kotlinx:kotlinx-serialization-json").
 * Every file is { schema, module, display_name, as_of, count, rows: [...] } (Shariah also has "kpis").
 * `rows` is written one row per line but is still ONE valid JSON array: any JSON parser reads it normally.
 */
package com.mizan.data

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable

// ---------------------------------------------------------------- manifest (fetch this first)
@Serializable
data class ManifestFile(
    val path: String,
    val sha256: String,
    val bytes: Long,
    val rows: Int? = null,
    @SerialName("as_of") val asOf: String? = null,
    val stale: Boolean = false,
)

@Serializable
data class ModuleStatus(
    val status: String? = null,            // "ok" | "error" | "not_configured" | "disabled" | null (never run)
    @SerialName("as_of") val asOf: String? = null,
    val published: Boolean = false,
    val stale: Boolean = false,
)

@Serializable
data class Manifest(
    val schema: Int,
    @SerialName("generated_at") val generatedAt: String,
    @SerialName("universe_version") val universeVersion: String? = null,
    @SerialName("universe_count") val universeCount: Int? = null,
    val files: Map<String, ManifestFile>,
    val modules: Map<String, ModuleStatus>,
    val missing: List<String> = emptyList(),   // modules that never published a file, e.g. "annual_report" before its first run
)

// ---------------------------------------------------------------- Screener 1: Swing Setup Radar (technical.json)
@Serializable
data class TechnicalDetails(
    val grade: String? = null,                         // "A" | "B" | "C" | null
    val reason: String = "",
    @SerialName("rr_at_close") val rrAtClose: Double? = null,
    @SerialName("retrace_pct") val retracePct: Double? = null,
    @SerialName("changed_today") val changedToday: Boolean = false,
    @SerialName("state_since") val stateSince: String? = null,
    @SerialName("notify_price") val notifyPrice: Double? = null,   // price to alert at: zone top while waiting, else current close
    @SerialName("zone_hi") val zoneHi: Double? = null,
    @SerialName("zone_lo") val zoneLo: Double? = null,
    @SerialName("weekly_bias") val weeklyBias: Int? = null,        // -1 bearish, 0 none, 1 bullish
    @SerialName("monthly_bias") val monthlyBias: Int? = null,
    @SerialName("data_status") val dataStatus: String = "fresh",   // "fresh" | "stale" | "partial"
    @SerialName("data_issues") val dataIssues: List<String> = emptyList(),
)

@Serializable
data class TechnicalRow(
    val ticker: String,
    val action: String,          // "🟢 BUY TRIGGERED" | "🔵 IN BUY ZONE" | "🟡 WAIT FOR BUY ZONE" | "⚪ FORMING"
    val entry: Double,
    val sl: Double,
    val tp1: Double,
    val tp2: Double,
    val tp3: Double,
    val aligned: String,         // e.g. "ALIGNED ▲ LONGS" | "MIXED — WEAK EDGE"
    val plan: String,            // e.g. "BUY pullbacks" | "AVOID: Macro Downtrend"
    @SerialName("time_received") val timeReceived: String,
    val details: TechnicalDetails = TechnicalDetails(),
) {
    val isActionable: Boolean get() = details.grade == "A" || details.grade == "B"
}

@Serializable
data class TechnicalFile(
    val schema: Int,
    val module: String,
    @SerialName("display_name") val displayName: String,
    @SerialName("as_of") val asOf: String?,
    val count: Int,
    val rows: List<TechnicalRow>,
)

// ---------------------------------------------------------------- Screener 2: Quality Value Rebound (fundamental.json)
// Title-Case names exactly as published (the original screener's columns): map 1:1, never rename on the wire.
@Serializable
data class FundamentalRow(
    @SerialName("Ticker") val ticker: String,
    @SerialName("Market Cap") val marketCap: Double,            // Rs crore
    @SerialName("Current price") val currentPrice: Double,
    @SerialName("PE") val pe: Double,
    @SerialName("OPM") val opm: Double,
    @SerialName("Sales growth") val salesGrowth: Double,
    @SerialName("ROE") val roe: Double,
    @SerialName("ROCE") val roce: Double,
    @SerialName("EPS current") val epsCurrent: Double,
    @SerialName("Volume") val volume: Long,
    @SerialName("RSI") val rsi: Double,
    @SerialName("Status") val status: String,     // "🔥 PASS" | "👀 WATCH" | "WAIT (Price)" | "WAIT (Valuation)" | "WAIT (Fund)"
    @SerialName("Sector") val sector: String,
    @SerialName("Drawdown %") val drawdownPct: Double,
    @SerialName("Above 52W Low %") val above52wLowPct: Double,
    @SerialName("Higher Low") val higherLow: String,            // "Yes" | "No"
    @SerialName("Tech Score") val techScore: Int,
    @SerialName("Stop Loss") val stopLoss: Double,
    @SerialName("Target 1") val target1: Double,
    @SerialName("Target 2") val target2: Double,
    @SerialName("Risk Reward") val riskReward: Double,
    @SerialName("Notes") val notes: String,
    @SerialName("Updated") val updated: String,
)

@Serializable
data class FundamentalFile(
    val schema: Int,
    val module: String,
    @SerialName("display_name") val displayName: String,
    @SerialName("as_of") val asOf: String?,
    val count: Int,
    val rows: List<FundamentalRow>,
)

// ---------------------------------------------------------------- Screener 3: Shariah Compliance (shariah.json)
@Serializable
data class ShariahMetric(
    val metric: String,
    val threshold: String,
    val status: Boolean? = null,       // true = pass, false = breach, null = UNDETERMINED (never fold null into pass or fail)
)

@Serializable
data class ShariahUndetermined(
    val criterion: String,
    val reason: String,
)

@Serializable
data class ShariahRow(
    val ticker: String,
    @SerialName("bse_code") val bseCode: String,
    val sector: String,
    @SerialName("market_cap_cr") val marketCapCr: Double,
    @SerialName("financial_date") val financialDate: String,
    @SerialName("is_compliant") val isCompliant: Boolean,
    @SerialName("failure_reason") val failureReason: String,
    val metrics: Map<String, ShariahMetric>,          // the six criteria keyed by name, e.g. "Criteria 1: Core Business"
    val verdict: String,                              // "COMPLIANT" | "NON_COMPLIANT" | "UNDETERMINED"
    val breached: List<String> = emptyList(),
    val undetermined: List<ShariahUndetermined> = emptyList(),
    @SerialName("data_source") val dataSource: String,         // "yahoo" | "xbrl" | "none"
    @SerialName("fiscal_year_end") val fiscalYearEnd: String? = null,
    @SerialName("xbrl_scale") val xbrlScale: String? = null,
    @SerialName("evidence_used") val evidenceUsed: List<String> = emptyList(),
    @SerialName("evaluated_at") val evaluatedAt: String,
)

@Serializable
data class ShariahKpis(
    val total: Int,
    val compliant: Int,
    @SerialName("non_compliant") val nonCompliant: Int,
    val undetermined: Int,
)

@Serializable
data class ShariahFile(
    val schema: Int,
    val module: String,
    @SerialName("display_name") val displayName: String,
    @SerialName("as_of") val asOf: String?,
    val count: Int,
    val kpis: ShariahKpis,
    val rows: List<ShariahRow>,
)

// ---------------------------------------------------------------- Annual Report Intelligence (annual_report.json)
// Absent until the first annual-report run completes: check Manifest.missing before using it.
@Serializable
data class AnnualReportSummary(
    @SerialName("total_eligible_stocks") val totalEligibleStocks: Int,
    @SerialName("reports_available") val reportsAvailable: Int,
    @SerialName("reports_processed") val reportsProcessed: Int,
    @SerialName("reports_pending") val reportsPending: Int,
    @SerialName("reports_failed") val reportsFailed: Int,
    @SerialName("last_successful_processing_date") val lastSuccessfulProcessingDate: String? = null,
    @SerialName("next_scheduled_batch") val nextScheduledBatch: String? = null,
)

@Serializable
data class AnnualReportFile(
    val schema: Int,
    val module: String,
    @SerialName("display_name") val displayName: String,
    @SerialName("as_of") val asOf: String?,
    val count: Int? = null,
    val summary: AnnualReportSummary,
)
