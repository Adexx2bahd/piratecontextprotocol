# Freebotter 0.7.0 desktop tests · 29 December 2026

These tests used disposable profiles and synthetic records. Browser actions, local model decisions and live relay traffic were measured separately. No fresh ChatGPT guest session was verified. The external reader returned an internal error before the desktop saw a request.

## How many GETs does a reader need?

On 24 questions with two relevant sources each, a local Qwen3 4B reader obtained 46 of 48 sources with two choices after opening a relevant note. Keeping the original menu fixed yielded 43. Starting with only the task and the entry link, the reader obtained 35 of 48 in at most four requests. The harness submitted the query. These are small, inspected synthetic sets. They do not predict a provider's success rate.

An exact **FULL** row can already contain the complete source. In the mixed set, 21 of 48 target records were visible in full on the relevant note page. One **READ TOGETHER** brought this to 45. A single **RELATED 1** instead brought it to 34. Grouping transfers more text. The 36 combinations of length, entry point and action in [the visibility test](../../experiments/memory/visibility.py) gave identical aggregate results on Apple Silicon, Windows x64 and Linux x64. [The experiment notes](../../experiments/memory/README.md) cover the scoring, data, controls and reproducible commands.

## Reopening Desktop

Four slow directories could occupy all four per-share read slots. The old queue returned HTTP 429 for the other five of nine simultaneous reads. Relay 0.7.0-r1 allows up to six seconds in the queue while keeping the total read budget at twelve. Two controlled bursts over pcp.cx returned all nine listings with delays of 2.6 and 4.4 seconds. Write limits were unchanged.

The extended run covered 180 five-minute loopback sessions on macOS and Linux, with 5,220 groups of nine concurrent directory reads. In all 120 groups with four slow directories, all nine reads succeeded on the first attempt. Across the tests with one blocked folder, 960 other folder reads completed. Twelve deliberately slow reads returned the expected timeout. Under load, five reads returned HTTP 429. All five succeeded after the specified wait.

The [repeatable folder check](../../tests/desktop_folders.py) uses a real loopback relay and one synthetic Home directory. Across four further five-minute sessions on three platforms, the original Desktop link, its refresh link and a newly issued link agreed after all 116 file name changes. The test removes and replaces its own fixtures. A read grant never writes to the shared folder.

## Memory continuity and writing

The [rotation test](../../tests/desktop_rotation.py) launches the owner from a desktop package. It alternates private and collaborative sessions. It checks that two paths through a common summary lead to different recommendations, a new reader sees only the requested decision, expired links stop working, and retries preserve the exact receipt without duplicating a write.

| Packaged owner | Successive grants in minutes | Confirmed edits | Confirmed additions |
| --- | --- | ---: | ---: |
| Apple Silicon | 30, 30, 30, 30, 30, 30 | 48 | 48 |
| Windows x64 | 5, 5, 5, 5, 15, 60 | 31 | 31 |
| Ubuntu amd64 | 5, 5, 5, 15, 15, 60 | 33 | 33 |
| **Total** | **18 sessions** | **112** | **112** |

The Windows harness logged 38 connection resets while closing old HTTP sockets. A loopback control with no desktop owner reproduced two WinError 10054 callbacks after an idle period. All three client policies received 54 expected HTTP replies each. The same test with explicit connection closure logged no callback errors. A further two Windows launches and one launch on each other platform passed with that reader.

Two earlier Linux stress cases returned HTTP 503 without proof of the outcome. The first test stopped before checking the receipt. In the second the receipt was no longer available. A third was verified with the original receipt. Another test process was killed under memory pressure. Both databases passed integrity checks on restart and all 31 records were distinct. Under heavy disk load a startup and shutdown exceeded the test timeout. The repeated Linux rotation used a temporary filesystem in memory. All 63 project records were distinct, the edited note reached revision 34 and SQLite integrity and foreign key checks passed.

Two separate pcp.cx controls delayed the response after an actual commit. **RECENT WRITES** yielded matching receipts for the edit and the addition. Replaying each exact GET with its original nonce left one copy. An unavailable receipt means the outcome remains unknown. Check the original content before starting a new operation.

A write link grants authority to its holder. One offline model treated embedded file text as a save request. The test harness blocked that action because it knew the expected intent. A real relay cannot check that intent. Use read-only access for untrusted material.

## What was exercised

| System | Evidence | Open in the 0.7.0 test run |
| --- | --- | --- |
| macOS on Apple Silicon | 596 Python checks, five skips and 22 native checks. Signed and notarized app and disk image. Gatekeeper accepted both on another Mac. | Real permission prompt and window selection with the user's account. |
| Windows x64 | 591 Python checks, ten skips and 21 native checks. Tested extracted binaries under a restricted token. | Unsigned installer. No interactive install, upgrade, removal or SmartScreen test. |
| Ubuntu 24.04 amd64 | 1,025 Python checks including 601 desktop and writing checks, plus 20 native checks. DEB install, upgrade from 0.6.3, batch picker and private X11 display capture. | Wayland and other distributions. |
| Hosted desktop relay | Chromium, Firefox and WebKit followed 39 links each. A local model selected sources, the harness verified the decision and saved it, and another model retrieved it from a new grant. | Live chatbot navigation, caching and permission to open generated URLs vary by client. |

The initial macOS fixture path was hidden and correctly rejected. The tests now create visible folders. On Windows, pytest's optional `current` shortcuts caused a cleanup error under restricted rights. The Windows rerun disabled only those shortcuts. The desktop's own file checks were unchanged.

## Later user checks

A user subsequently reported successful screen sharing on macOS and a successful Windows installation. These observations cover the setups tested and are separate from the 0.7.0 results above. Windows upgrade, removal and SmartScreen behavior still need separate checks.

[Run the sharing checks](../../desktop/README.md#repeat-the-sharing-checks) · [Relay behavior](../applications/desktop-relay.md)
