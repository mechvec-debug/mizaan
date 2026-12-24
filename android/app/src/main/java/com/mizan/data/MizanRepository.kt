/*
 * Downloads Mizan's published data from GitHub raw and caches it on disk. The manifest's SHA-256 hashes decide which files changed,
 * so an unchanged day costs one tiny request. A network failure never discards the last good data.
 *
 *     val repo = MizanRepository(context)               // owner/repo/branch default to mechvec-debug / mizaan / data
 *     when (val r = repo.refresh()) {                   // suspend: call from a coroutine
 *         is MizanRepository.Result.Success, is MizanRepository.Result.Unchanged -> show(repo.technical, repo.fundamental, repo.shariah)
 *         is MizanRepository.Result.Error -> show(repo.technical, repo.fundamental, repo.shariah) + banner(r.message)   // old data still there
 *     }
 * Needs: kotlinx-coroutines, kotlinx-serialization-json, OkHttp (or replace httpGet() with your own HTTP client), INTERNET permission.
 */
package com.mizan.data

import android.content.Context
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.Json
import okhttp3.OkHttpClient
import okhttp3.Request
import java.io.File
import java.io.IOException
import java.util.concurrent.TimeUnit

class MizanRepository(
    context: Context,
    owner: String = "mechvec-debug",
    repo: String = "mizaan",
    branch: String = "data",
) {
    sealed class Result {
        object Success : Result()                         // new data downloaded
        object Unchanged : Result()                       // manifest hashes match the cache: nothing to download
        data class Error(val message: String) : Result()  // cached data (if any) is left untouched
    }

    private val base = "https://raw.githubusercontent.com/$owner/$repo/$branch/published/v1"
    private val cacheDir = File(context.filesDir, "mizan_cache").apply { mkdirs() }
    private val json = Json { ignoreUnknownKeys = true; isLenient = true }
    private val client = OkHttpClient.Builder().connectTimeout(15, TimeUnit.SECONDS).readTimeout(30, TimeUnit.SECONDS).build()

    var manifest: Manifest? = null; private set
    var technical: TechnicalFile? = null; private set
    var fundamental: FundamentalFile? = null; private set
    var shariah: ShariahFile? = null; private set
    var annualReport: AnnualReportFile? = null; private set    // stays null until "annual_report" leaves Manifest.missing
    var lastError: String? = null; private set

    init { loadFromDisk() }

    suspend fun refresh(): Result = withContext(Dispatchers.IO) {
        val manifestText = try { httpGet("$base/manifest.json") } catch (e: Exception) { return@withContext fail(describe(e)) }
        val fresh = try { json.decodeFromString<Manifest>(manifestText) } catch (e: Exception) { return@withContext fail("manifest.json is not valid: ${e.message}") }
        val old = manifest
        val unchanged = old != null && old.generatedAt == fresh.generatedAt && old.files.keys == fresh.files.keys &&
            old.files.all { (n, m) -> fresh.files[n]?.sha256 == m.sha256 }
        if (unchanged) { manifest = fresh; lastError = null; return@withContext Result.Unchanged }
        try {
            for ((name, meta) in fresh.files) {
                if (old?.files?.get(name)?.sha256 == meta.sha256 && File(cacheDir, name).exists()) continue   // this file did not change
                File(cacheDir, name).writeText(httpGet("$base/${meta.path}"))
            }
            File(cacheDir, "manifest.json").writeText(manifestText)
            manifest = fresh
            parseCache(fresh)
            lastError = null
            Result.Success
        } catch (e: Exception) { fail(describe(e)) }
    }

    /** True once the annual-report batch has published its first file. */
    fun hasAnnualReportData(): Boolean = manifest?.missing?.contains("annual_report") == false

    private fun fail(msg: String): Result { lastError = msg; return Result.Error(msg) }

    private fun loadFromDisk() {
        val f = File(cacheDir, "manifest.json")
        if (!f.exists()) return
        try { manifest = json.decodeFromString<Manifest>(f.readText()); manifest?.let { parseCache(it) } } catch (_: Exception) { /* corrupt cache: refresh() rebuilds it */ }
    }

    private fun parseCache(m: Manifest) {
        fun <T> read(name: String, parse: (String) -> T): T? =
            File(cacheDir, name).takeIf { it.exists() }?.let { try { parse(it.readText()) } catch (_: Exception) { null } }
        technical = read("technical.json") { json.decodeFromString<TechnicalFile>(it) }
        fundamental = read("fundamental.json") { json.decodeFromString<FundamentalFile>(it) }
        shariah = read("shariah.json") { json.decodeFromString<ShariahFile>(it) }
        if (!m.missing.contains("annual_report")) annualReport = read("annual_report.json") { json.decodeFromString<AnnualReportFile>(it) }
    }

    private fun httpGet(url: String): String =
        client.newCall(Request.Builder().url(url).build()).execute().use {
            if (!it.isSuccessful) throw IOException("HTTP ${it.code} for $url")
            it.body?.string() ?: throw IOException("empty response for $url")
        }

    private fun describe(e: Exception): String = when (e) {
        is java.net.UnknownHostException -> "No internet connection"
        is java.net.SocketTimeoutException -> "Mizan data server timed out"
        else -> e.message ?: e.javaClass.simpleName
    }
}
