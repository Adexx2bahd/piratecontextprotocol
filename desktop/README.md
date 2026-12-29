<p align="center">
  <a href="https://freebotter.com/">
    <picture>
      <source media="(max-width: 600px)" srcset="../assets/Freebotter-GitHub-Evergreen.png">
      <img src="../assets/Freebotter-README.jpg" width="100%" alt="Freebotter for Mac, Windows and Linux. Give your free chatbot features others pay for. Requires link access. Features vary by chat and plan.">
    </picture>
  </a>
</p>

<p align="center">
  <a href="#video-demos">Demos</a> ·
  <a href="#quick-start">Quick start</a> ·
  <a href="#releases">Releases</a> ·
  <a href="../docs/freebotter/README.md">User guide</a> ·
  <a href="#faq">FAQ</a> ·
  <a href="#follow-one-request">Architecture</a> ·
  <a href="#build-from-source">Build from source</a>
</p>

# How Freebotter works

**Freebotter** connects your chatbot to your Mac, Windows or Linux computer. Choose a file, a project note or a window, then paste one temporary link into your chat.

**No paid AI subscription needed.** Freebotter works with free chatbot accounts and even in guest mode if the chat can open links you paste. [Pirate Context Protocol (PCP)](../README.md#pirate-context-protocol) uses the chatbot’s existing web tools. You don’t need an API key or a plugin.

## Video demos

Watch Freebotter work with **ChatGPT in guest mode**. Each clip starts in the desktop app and follows the task through to the answer. The recordings are in English, with no audio.

| Feature | Watch on [freebotter.com](https://freebotter.com/#demos) |
| --- | --- |
| **Screen sharing** | [Switch weeks on a chart and compare the new numbers (1:17)](https://freebotter.com/#demo-screen-sharing) |
| **Memory** | [Read a note (0:35)](https://freebotter.com/#demo-memory-read) · [Search older notes (0:49)](https://freebotter.com/#demo-memory-search) · [Save a new note (0:41)](https://freebotter.com/#demo-memory-write) |
| **Terminal** | [Run a pipeline (0:40)](https://freebotter.com/#demo-terminal-pipeline) · [Find duplicates (0:41)](https://freebotter.com/#demo-terminal-duplicates) · [Total two CSV columns (0:42)](https://freebotter.com/#demo-terminal-csv) |

## Quick start

Start with a short document you’re comfortable sharing. You can use the same steps for project notes, files or a combination of both.

1. **Choose what to share.** Open **FileShare → Files & folders** and drop in a document, or select a note in **Projects**.
2. **Check the selection.** Click the selected item count to review everything the link will include. Leave **Allow write** off and choose **5 min** for your first share.
3. **Copy the prompt.** Click **Start & copy prompt**. You get a short [introduction and one private link](../docs/freebotter/README.md#what-the-chat-is-told). The linked pages guide the chat through each step. If you use the hosted relay for the first time, review its terms before sharing.
4. **Ask your question.** Keep Freebotter open. Paste the prompt into your chat and add a task in your own words.

   > Summarize the document in three bullets. List any deadlines and quote the line that gives each date. If you can’t open the document, tell me where you got stuck.

5. **End access.** Compare the answer with your document. Click **Stop sharing** when you’re done.

<details>
<summary>See how to share one file with read-only access</summary>

![Files and folders with only Planning notes.md selected, Allow write off and a five-minute duration.](../docs/freebotter/FileShare-083.png)

</details>

## Personal memory

Open **Memory** and add a fact or preference, or start empty. **Share memory** gives a trusted chat temporary read and write access to your entire active personal memory, including new memories created during the session. Review the warning and use **Start & copy prompt**. Stopping the share leaves the saved changes in place. Archive private memories before sharing. Use **Projects** for a smaller selection.

## Releases

Check [Freebotter releases on GitHub](https://github.com/thom-heinrich/piratecontextprotocol/releases?q=Freebotter) for installers under **Assets**. If there’s no installer for your version, you can [build the app from source](#build-from-source).

Choose the `.dmg` for Apple silicon Macs, the `.exe` for Windows x64 or the `.deb` for Ubuntu 24.04 amd64. See the [installation guide](../docs/freebotter/README.md#installation) for the steps on your system.

> **Windows** — The Freebotter 0.8.4 setup EXE is unsigned. Microsoft Defender SmartScreen may show a warning when you run it.

## FAQ

<details>
<summary>Can I use a free chatbot account or stay signed out?</summary>

Yes, if your chat can open links in that session. Some providers enable web access only after you sign in. Try the [quick start](#quick-start) in the session you plan to use.

</details>

<details>
<summary>Which chatbots work with Freebotter?</summary>

ChatGPT, Claude, Gemini, Grok and DeepSeek have each read a PCP link in individual tests. Opening the first page, following links and reading images are separate capabilities. They can vary by provider, plan and web settings. See the [compatibility notes](https://pcp.cx/try/matrix.html).

</details>

<details>
<summary>Why can’t my chat open the link?</summary>

Check that Freebotter is still open and the share hasn’t expired. A remote chat cannot reach **This computer only** links. Under **Settings → Connection**, choose a reachable relay, start a new share and paste the complete prompt. If the chat can’t browse, select notes in **Projects** and choose **Copy notes as text**.

</details>

<details>
<summary>Can the chat see my other files or change anything?</summary>

An ordinary read-only link covers the items you selected. Anyone holding it can read them and may be able to download originals. **Computer use → Access** is a separate, broader session. Edits require a writer link. [Review permissions](#permissions-and-privacy) before enabling writes.

</details>

<details>
<summary>Can I continue in a different chat?</summary>

Save a short handover note in **Projects** with the decisions, open questions and next step. Select that note and any relevant files, then create a fresh link for the next chat. Freebotter shares your selection. It doesn’t copy your conversation history.

</details>

<details>
<summary>Does Freebotter remove upload or message limits?</summary>

Your provider’s limits still apply. If you’ve run out of uploads, a chat with web access may still be able to read a file by link. **Infinite Uploads** lets you reuse copies stored on your computer. [File size limits](../docs/freebotter/README.md#settings-privacy-and-limits) still apply to each request.

</details>

<details>
<summary>Who can see the data after I stop sharing?</summary>

Stopping a share blocks new requests. The relay can see the content it forwards while the link is active. The chat provider and anyone who received a copy may keep it. You can also [run your own relay](#run-your-own-relay).

</details>

## Follow one request

When you start a hosted share, Freebotter opens an **outbound WebSocket** to the relay. You can leave your router’s inbound ports closed. Here’s how a chat reads a text file you selected.

<p align="center">
  <picture>
    <source media="(max-width: 600px)" srcset="../docs/freebotter/Read-mobile.svg">
    <img src="../docs/freebotter/Read.svg" width="100%" alt="Freebotter opens a WebSocket to the relay. The chat sends an HTTPS GET. The relay forwards the read to Freebotter, which checks access and returns a text preview through the relay.">
  </picture>
</p>

1. **The chat** opens the temporary URL. It follows `FILES` and then the link for the selected file.
2. **The relay** maps the link to an active session and a view the desktop previously offered. It forwards the request over the existing connection.
3. **Freebotter** checks that the session is live and the file belongs to the selection. It returns a preview with line numbers and the links available from that view.
4. **The relay** renders the reply as HTML or Markdown. The chat can then cite the source in its answer.

Here’s a read request and an excerpt of the reply. The share key and view identifier are placeholders.

```text
GET /desk/v1/{share}/{view}
Accept: text/markdown

200 OK
Content-Type: text/markdown; charset=utf-8

ACCESS READ ONLY
File /Planning notes.md
1 │ Send the agenda by Thursday.
2 │ Book the meeting room.
```

After **Stop sharing**, a fresh request to the relay for this file returns `404`. The [local tests](#build-from-source) cover file selection and revocation.

## What can a chat do with a link?

| Feature | How it works |
| --- | --- |
| [Files and folders](../docs/freebotter/README.md#share-files-or-folders) | The chat follows links to previews and available originals. **Infinite Uploads** keeps local copies you can reuse across chats. |
| [Persistent memory](../docs/freebotter/README.md#find-the-right-memories) | A Memory session grants read and write access to all active memories. Freebotter ranks related memories locally using words, identifiers and a multilingual model. **READ TOGETHER** fetches several records in one request. |
| [Screen sharing](../docs/freebotter/README.md#ask-for-the-current-screen) | Preview a window or display. On supported systems, each **SCREEN NOW** request captures a frame. A still image stays fixed. |
| [Share computer](../docs/freebotter/README.md#let-a-chat-browse-and-search-this-computer) | A separate five-minute session lets the chat browse and search live files in the locations you confirm. |
| [Terminal](../docs/freebotter/README.md#run-terminal-commands-in-one-folder) | Choose read-only diagnostics or built-in commands in one folder for five minutes. The command interpreter has no general shell access. |
| [AI collaboration](../docs/freebotter/README.md#have-a-second-ai-review-the-work) | Give one chat an editor link and another a reader link. The reviewer can refresh to see verified new notes. |

## Permissions and privacy

**Anyone with an active link can use its permissions.** Files and projects start read-only. **Share memory** grants read and write access to every active personal memory after confirmation. Search filters only affect the displayed list. Keep links out of screenshots, issue reports and public conversations.

- **On your computer**, Freebotter stores project notes and saved file copies. You decide what to include in each share. The desktop checks requests locally.
- **In transit**, the relay can see the data it forwards. The chat provider can keep what it receives. Stopping a share, closing Freebotter or reaching the time limit blocks new requests. Copies already delivered can remain with recipients.
- **With Allow write**, Freebotter creates a separate writer link. It can allow edits to shared notes and original text files. A complete write URL can change data when fetched, including by an automatic preview. Keep untrusted material read-only. If a reply is lost, check the matching **RECEIPT** before trying again.

See [write permissions by source](../docs/freebotter/README.md#allow-write) and the [relay’s request and receipt formats](../docs/applications/desktop-relay.md#session-writes).

## Run your own relay

Open **Settings → Connection**. The optional hosted relay at `pcp.cx` has its own [terms](legal/relay-terms.txt). Choose **Custom server** to enter the HTTPS origin of a relay you operate. **This computer only** keeps the link on your machine, where a remote web chat cannot reach it.

The [relay guide](../docs/applications/desktop-relay.md) covers a loopback setup, the Docker profile, WebSocket routes and timeouts.

## Build from source

Use a checkout that includes the `desktop/` directory, Python 3.12, Rust, Node.js with npm and the system dependencies listed in the [desktop workflow](../.github/workflows/desktop.yml). From the repository root, activate a virtual environment and run the following commands.

```sh
python -m pip install -e ".[desktop,dev]"
python -m pytest -q tests/test_desktop.py tests/test_desktop_relay.py
python desktop/tools/build.py
```

The tests use synthetic data to check file access, link expiry and revocation. The build produces an installer for the current host under `desktop/src-tauri/target/release/bundle/`.

### Where to start in the code

| Path | Responsibility |
| --- | --- |
| `desktop/ui/` | Shared interface, selection and onboarding |
| `desktop/src-tauri/src/main.rs` | Rust host, native file dialogs and clipboard |
| `desktop/src-tauri/src/owner.rs` | Computer access confirmation and private pipes to the Python process |
| `desktop/native/` | Window and display selection and capture on macOS 14 and later |
| `src/pcp/desktop.py` | Session lifetime, selected sources and outbound connection |
| `src/pcp/desktop_relay.py` | Public HTTP routes, WebSocket messages and response rendering |
| `src/pcp/desktop_guidance.py` | Short clipboard introductions and link-specific navigation instructions |
| `src/pcp/desktop_write.py` | Write permissions, edits and receipts |

<details>
<summary>Installer checks, desktop preview and platform tests</summary>

The build checks the packaged service, including persistence across restart and access revocation. The CI workflow produces **test artifacts** and SHA-256 checksums. It has no release or publishing credentials.

On Ubuntu, run `python desktop/tools/linux_smoke.py path/to/new.deb --upgrade-from path/to/previous.deb` as an ordinary user. It uses isolated package databases and displays with the host's runtime libraries. On Windows, run `python desktop/tools/windows_verify.py` with 7-Zip available. This checks the bundled executables. Verify setup, first launch, update and removal separately on a disposable Windows desktop. Check the signature status of each installer before distribution.

### Preview the desktop interface

Run `python desktop/tools/preview.py dist/Freebotter-Preview.html` to create a self-contained HTML file using the desktop UI, fonts, artwork and a separate in-memory browser bridge. Memory, Projects, Computer use, FileShare and their four subviews each have a first-visit tour. Use the fragment `#welcome/en` to test license acceptance or `#workspace/en/projects` to inspect Projects using fictional data. Use the header **?** to replay the current tour. The preview remembers viewed sections until the page reloads. Add a fragment such as `#tour/de/terminal` or `#tour/pt-BR/screen` to open a particular tour directly. The preview shows the short prompt with a simulated link in the active share. It uses fictional data. Its file picker, screen, clipboard and relay are simulated. The native package excludes the browser bridge.

### Repeat the sharing checks

Run these checks in a checkout with the desktop and development dependencies. They use synthetic inputs. The local relay tests bind to loopback only.

- `python -m pytest -q tests/test_desktop_navigation.py tests/test_desktop_write_qa.py tests/test_desktop_computer.py` covers parallel folder opens, timeouts, refreshed listings, search and writing through offered links.
- `python tests/desktop_folders.py --slow --cycles 2` checks nine synthetic folders for two real five-minute sessions. It compares the original Desktop link, its refresh link and a newly issued link as the underlying file names change. It also delays one folder past its timeout, briefly denies access and makes four folders wait at once. Omit `--slow` for the ordinary case. The test only retries the same read and counts recovered requests separately.
- `python desktop/tests/browser.py` uses Playwright Chromium with simulated native dialogs. Install Playwright and its Chromium build first, or set `PCP_CHROMIUM` to an installed browser executable.
- `python desktop/tests/browser_preview.py` checks the offline preview at six window sizes and rejects unexpected network activity. Run `python desktop/tests/browser_contrast.py` to check warning and destructive controls in light and dark modes.
- `python desktop/tests/links.py` follows real GET links for a decision, notes, files and a terminal copy. Both `browser.py` and `links.py` accept `--engine firefox` or `--engine webkit` when the corresponding Playwright browser is installed.
- `python tests/desktop_interop.py --owner PATH --version 0.6.3` tests an extracted older owner against the relay in this checkout.
- `python tests/desktop_rotation.py --owner PATH` exercises two real five-minute sessions across owner restarts. It checks private and collaborative views, stale edits and a fresh reader. Use `--sequence 5 5 60 60 60 60` for six launches of the same project with different session lengths. This test takes about four hours and ten minutes.
- On Ubuntu, `/usr/bin/python3 -B desktop/tests/linux_qa_batch.py path/to/new.deb` drives native multi-select dialogs on a private display and checks the clipboard, isolated reader and editor links, and revocation. See the desktop CI job for required packages.
- `/usr/bin/python3 -B desktop/tests/linux_qa_capture.py path/to/new.deb` checks the same package on a private X11 display with two test windows. It checks which pixels are visible after covering or closing the selected window, follows NEXT FRAME and verifies the frame ID.
- On macOS, `bash desktop/tests/macos_qa_stream.sh --full` exercises the capture lifecycle with simulated picker and stream events, including the five-minute deadline. `python desktop/tests/macos_qa_files.py --owner PATH` exercises the bundled service with temporary files. Test recording permission, source selection and the preview on a Mac with the installed build. See the [reported desktop checks](../docs/field-studies/freebotter-2026-12-29.md#later-user-checks).
- `python tests/desktop_lifetime.py --owner PATH` starts two five-minute shares with the extracted `pcp-owner` executable. Add `--full` for real 5, 15, 30 and 60 minute sessions in parallel. Keep the computer awake. Each run verifies refresh, download, expiry, a new link and manual stop. The writer also checks the receipt and retries the same save throughout the session.

### Direct Mac distribution

Ordinary test builds use ad hoc signing without notarization. For a public build use the Developer ID Application identity in the build user's unlocked keychain. Keep credentials outside the repository. The following example assumes a configured notarytool profile and a recent Apple silicon host with `syspolicy_check`. Use a fresh output path. The two notarization steps submit the app and then the signed disk image to Apple. This lets both the downloaded image and the installed copy carry their own ticket.

```sh
export APPLE_SIGNING_IDENTITY="Developer ID Application: Example (ABCD123456)"
python desktop/tools/build.py --app-only
app="desktop/src-tauri/target/release/bundle/macos/Freebotter.app"
image="Freebotter-0.8.4-Apple-Silicon.dmg"
python desktop/tools/macos_release.py --notarize-app "$app" --profile freebotter-notary
python desktop/tools/macos_release.py --sign-app-image "$app" --image "$image"
python desktop/tools/macos_release.py --notarize --profile freebotter-notary --image "$image"
python desktop/tools/macos_release.py --verify --image "$image"
```

The notary command also supports a local App Store Connect key via `ASC_KEY_PATH`, `ASC_KEY_ID` and `ASC_ISSUER_ID`. If a submission times out, check its existing status in notarytool before retrying. Recalculate checksums after stapling. Test a browser download on a separate Mac, including first launch and the screen picker, before a broad rollout.

</details>

## Contributing

Start with the [desktop contribution guide](../CONTRIBUTING.md#desktop-changes). For a compatibility report, include the platform, chat service, guest or signed-in mode and the last action you could verify. Use fictional data and remove all access links. Report security issues through the [security policy](../SECURITY.md).

Freebotter is distributed under the [MIT License](../LICENSE). The bundled memory model includes its own [license and attribution](legal/memory-model.txt). The [English writing menu](../src/pcp/writing/english.txt) uses a filtered word list by david47k under [CC BY 3.0](https://creativecommons.org/licenses/by/3.0/). The [build script](../tools/build_writing.py) derives letter groups and ranks possible continuations.
