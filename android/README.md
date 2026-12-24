# Mizan Android integration kit

Kotlin source files to copy into your **existing** Financial Analytical Dashboard app (this is not a standalone project; your app
already has its own Gradle files). They show the three screeners (Swing Setup Radar, Quality Value Rebound, Shariah Compliance) from
the JSON that Mizan publishes daily. **I could not compile or run Android code here: build it once and tell me about any error.**

| File | What it does |
|---|---|
| `app/src/main/java/com/mizan/data/Models.kt` | Data classes matching `published/v1/*.json` field for field |
| `app/src/main/java/com/mizan/data/MizanRepository.kt` | Downloads and disk-caches the files; the manifest's SHA-256 hashes skip unchanged files |
| `app/src/main/java/com/mizan/ui/MizanViewModel.kt` | `StateFlow<MizanUiState>` your screen observes, plus ready-made filters |

## Where the data lives (public repo, no token needed)
`https://raw.githubusercontent.com/mechvec-debug/mizaan/data/published/v1/` + `manifest.json | technical.json | fundamental.json |
shariah.json | universe.json | status.json | annual_report.json` (the last one only after the annual-report batch has run once).
These are on the **`data`** branch, not `main`.

## Set-up
1. Copy the three files into your app (change the `package` lines if your package names differ).
2. App-level Gradle: `implementation("org.jetbrains.kotlinx:kotlinx-serialization-json:1.7.3")`,
   `implementation("com.squareup.okhttp3:okhttp:4.12.0")`, `implementation("androidx.lifecycle:lifecycle-viewmodel-ktx:2.8.7")`,
   and the plugin `kotlin("plugin.serialization")` (same version as your Kotlin). Already on Retrofit/Ktor? Replace the body of `httpGet()`.
3. `AndroidManifest.xml`: `<uses-permission android:name="android.permission.INTERNET" />` (probably there already).
4. In a Compose screen: `val vm: MizanViewModel = viewModel(); val state by vm.uiState.collectAsState()`; call `vm.refresh()` on pull-to-refresh.

## Things the UI must handle
* **Shariah `status` is nullable per criterion.** `null` = undetermined, not false. Show a third "pending" state; never merge it into pass/fail.
* **`annual_report` may not exist yet.** Check `state.annualReportAvailable` / `"annual_report" in state.missingModules` and show "not yet available".
* **A network failure keeps old data.** `state.error` is set but the lists still hold the last good copy: show a small banner over the list.
* **Updated once a day.** Refresh on screen entry and pull-to-refresh is enough; raw links are cached for about 5 minutes by GitHub.
* If the repo is ever made private these links stop working without a token. Tell me and I will switch to an authenticated route.
