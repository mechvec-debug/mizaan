/*
 * ViewModel for a "Mizan" screen inside your existing Financial Analytical Dashboard app. All numbers come from Mizan's own backend
 * (GitHub Actions + published JSON); this class only fetches, caches and exposes them. Uses AndroidX ViewModel + StateFlow (swap the
 * two StateFlow lines for MutableLiveData if your app is LiveData-based).
 *
 *     val vm: MizanViewModel = viewModel()
 *     val state by vm.uiState.collectAsState()            // Compose;  in Views: lifecycleScope { vm.uiState.collect { render(it) } }
 *     pull-to-refresh / refresh button -> vm.refresh()
 */
package com.mizan.ui

import android.app.Application
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import com.mizan.data.FundamentalRow
import com.mizan.data.MizanRepository
import com.mizan.data.ShariahKpis
import com.mizan.data.ShariahRow
import com.mizan.data.TechnicalRow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch

data class MizanUiState(
    val loading: Boolean = false,
    val generatedAt: String? = null,                 // show as "Data as of ..."
    val technicalRows: List<TechnicalRow> = emptyList(),
    val fundamentalRows: List<FundamentalRow> = emptyList(),
    val shariahRows: List<ShariahRow> = emptyList(),
    val shariahKpis: ShariahKpis? = null,
    val annualReportAvailable: Boolean = false,
    val missingModules: List<String> = emptyList(),  // e.g. ["annual_report"] before its first run: show "not yet available", not an error
    val error: String? = null,                       // show a banner; the lists above still hold the last good data
)

class MizanViewModel(application: Application) : AndroidViewModel(application) {
    private val repository = MizanRepository(application)
    private val _uiState = MutableStateFlow(MizanUiState())
    val uiState: StateFlow<MizanUiState> = _uiState.asStateFlow()

    init {
        publish(error = null)          // last session's cached data appears instantly, before any network call
        refresh()
    }

    fun refresh() {
        viewModelScope.launch {
            _uiState.value = _uiState.value.copy(loading = true, error = null)
            when (val r = repository.refresh()) {
                is MizanRepository.Result.Success, is MizanRepository.Result.Unchanged -> publish(error = null)
                is MizanRepository.Result.Error -> publish(error = r.message)   // keeps the previously cached rows
            }
        }
    }

    private fun publish(error: String?) {
        _uiState.value = MizanUiState(
            loading = false,
            generatedAt = repository.manifest?.generatedAt,
            technicalRows = repository.technical?.rows.orEmpty(),
            fundamentalRows = repository.fundamental?.rows.orEmpty(),
            shariahRows = repository.shariah?.rows.orEmpty(),
            shariahKpis = repository.shariah?.kpis,
            annualReportAvailable = repository.hasAnnualReportData(),
            missingModules = repository.manifest?.missing.orEmpty(),
            error = error,
        )
    }

    // ---- ready-made list filters for the usual screens ------------------------------------------------
    fun actionableTechnical(): List<TechnicalRow> = uiState.value.technicalRows.filter { it.isActionable }          // grade A or B
    fun fundamentalPass(): List<FundamentalRow> = uiState.value.fundamentalRows.filter { it.status == "🔥 PASS" }
    fun shariahCompliant(): List<ShariahRow> = uiState.value.shariahRows.filter { it.verdict == "COMPLIANT" }       // proven, not merely "not breached"

    /** Tickers that are BOTH an actionable technical setup AND Shariah-compliant. */
    fun actionableAndCompliant(): List<String> {
        val compliant = shariahCompliant().map { it.ticker }.toSet()
        return actionableTechnical().map { it.ticker }.filter { it in compliant }
    }
}
