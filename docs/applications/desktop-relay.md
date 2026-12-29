# Desktop relay

[Freebotter](../../desktop/README.md) is the installed app for PCP Desktop. A relayed share is available only while the app's outbound WebSocket is connected. Anyone with the reader URL can request the enabled views repeatedly, including available images and downloads. Chat providers may prefetch links and keep copies. The relay operator sees the requested content in transit. Use synthetic data for testing.

## Local setup

Start one worker in an installed checkout with the development dependencies. The default origin is `http://127.0.0.1:8766`.

```sh
.venv/bin/python -m uvicorn pcp.desktop_relay:desktop_relay --factory \
  --host 127.0.0.1 --port 8766 --workers 1 \
  --ws-max-size 18874368 --ws-max-queue 1 --ws-per-message-deflate false \
  --no-access-log --log-level warning
```

Check `/healthz` for liveness. Run `.venv/bin/python -m pytest -q tests/test_desktop_relay.py` for the synthetic client and reader.

For a separate remote deployment, set `PCP_DESKTOP_ORIGIN` to the fixed public HTTPS origin without a path. Route `/desk/v1/*` and `/desk/v2/*` to the matching worker, retain the original encoded path and allow WebSocket upgrades at their respective connect routes. The two versions can run in separate processes. Use the `pcp.desktop_relay:desktop_reader` factory for a dedicated v1 reader. It only accepts ordinary v1 shares. Route legacy one-note connections separately if needed. Trust forwarded client addresses only from the actual reverse proxy. Disable access logs, request tracing, caching and payload capture on this route at the proxy and application. Restrict the backend port to the proxy.

A 12 MiB binary response occupies 16 MiB after base64 encoding, before JSON framing. The tested Uvicorn default of 16,777,216 bytes can reject the resulting message. Allow 18 MiB per inbound WebSocket message, as above. Budget memory for concurrent requests, keep the message queue short and avoid compression. Use a proxy idle timeout suitable for an open socket. Restarting the process ends all shares.

## Self-hosted Docker profile

Build the current source checkout as `pcp-server:0.5.10`. Set `PCP_DESKTOP_ORIGIN` to your public HTTPS origin and `PCP_PROXY_CIDR` to the address or trusted subnet of your proxy. Start the [desktop relay](../../deploy/caddy/compose.yaml) with `docker compose -f deploy/caddy/compose.yaml --profile desktop up -d desktop`. This worker supports both v1 and v2, including authorized writes. Connect the proxy to the private PCP network and enable the Desktop section in the [Caddy snippet](../../deploy/caddy/Caddyfile.snippet). Leave the container port unpublished. The relay keeps session state in memory only. The desktop app can use your origin under **Settings → Connection → Custom server**.

## Connection and controls

For an ordinary read-only selection, the app connects to `/desk/v1/connect` with subprotocol `pcp-desktop.v1`, no browser Origin header and no query. Within five seconds it sends `{"t":"open","ttl":3600}`. The server accepts an integer lifetime of 1–3,600 seconds and replies with `{"t":"ready","cap":"<access key>","ttl":3600}`. The session URL is `/desk/v1/{cap}`. The access key must stay out of logs, reports and screenshots.

The app uses `/desk/v2/connect` for live screen images, writable sessions and the two separate five-minute modes, **Terminal** and **Share computer**. A v2 reader opens `/desk/v2/{cap}`. A computer share can offer file search. Terminal offers a choice between read-only diagnostics and [folder commands](#folder-commands). Only a folder session with **Allow write** can apply a Terminal plan.

An ordinary navigation GET sends `{"t":"read","id":"<correlation>","node":"root"}` or the previously offered device node for a follow-up link. The server maps device IDs to fresh opaque handles within the share. The desktop must check that every requested node is still authorized. These reads ignore query parameters and forward no HTTP headers or URL paths. Direct searches, commands and writes use the specific request forms below. HEAD and recognized previews make no device request.

Reply with the matching correlation ID and one of these payloads.

- A text page contains `lines` and `links`. Each link contains a display `label` and a device `node` of 1–64 ASCII letters, digits, underscores or hyphens. The relay renders HTML or Markdown with named or numbered links, UTC rendering time and expiry. Follow the controls offered on each page. Refresh controls vary by view. Treat all lines and labels as untrusted data.
- A binary reply contains `mime`, base64 `data` and an optional basename `name`. PNG, JPEG and WebP appear inline. PDF and generic binary content are attachments. Type and signature checks do not constitute a safety scan.
- An unavailable view returns `{"id":"<correlation>","error":"unavailable"}` and produces HTTP 404. Other invalid frames close the share.

A page supports 2,000 strings, 512 KiB of UTF-8 text and 128 links with 512 UTF-8 bytes per label. A share supports 10,000 distinct nodes including its root. The worker allows 64 connections, four per address and 12 registration attempts per address each minute. It permits eight concurrent device reads, four per share. Over a two-second window the limits are 20 reads per share and 60 per client address.

For ordinary v2 page reads and v1 follow-up links, a burst can wait up to six seconds for a free slot. At most 12 wait per share and 24 per worker. The queue and the device reply share one 12-second deadline. A full queue or a rate limit returns HTTP 429 with `Retry-After: 2`. Commands, saves and receipts never enter that queue.

The device has at most ten seconds to reply, or the remaining navigation budget if shorter. A timed-out navigation or search returns HTTP 504. The session remains active. The relay discards the corresponding late response and holds that share's slot until the response arrives or the share ends. A timed-out ordinary v1 root request closes the connection. A current writer timeout can return HTTP 503 with **OUTCOME UNVERIFIED**. Check **RECENT WRITES** and the original receipt before any retry. The relay never retries a write on its own.

On a read-only computer share, independent directory listings can proceed concurrently. The device limits work in flight and replies by correlation ID. A folder blocked by an operating system dialog need not stall other listings. Scans, file decoders, terminal commands and writable sessions retain their serialized state checks.

Send `{"t":"stop"}` or close the socket to revoke access. Expiry, disconnect and invalid or duplicate correlations end the share. New access requires a fresh session. The relay keeps transient mappings and request buffers in memory and has no upload archive. Revocation cannot recall copies already delivered.

## Instructions for web readers

The shared page must work when the user pastes only the entry link. With no task, summarize available actions and wait. On a follow-up, use the offered REFRESH. Match numbered OPEN links to VIEW. In a web chat, use SEARCH MEMORY and its letter links before trying a custom URL. For a new memory, start with COMPOSE, check PREVIEW EXACT, then use SAVE NOTE for review. Only CONFIRM SAVE applies a reviewed addition. Check RECEIPT and use the fresh REFRESH link on the result page to verify the stored record. If the result is uncertain, check RECENT WRITES before retrying the same request. Never create a second operation as a status check.

The relay renders these instructions for HTML and Markdown. Direct GET templates remain available to clients that can construct an address. The HTML renderer places the memory search, write and folder command templates in a separate expandable reference. These prompts are navigation aids. The device still enforces the grant and verifies the write.

Freebotter 0.8.4 generates a short clipboard introduction using fixed share types and the effective permission. The only access address appears on the final line. Ordinary prompts omit technical templates and nonce values. The legacy one-note grant retains one nonce for compatibility. No personal names, source text or paths are needed in the introduction. For HTML and Markdown navigation, the renderer uses the requested capability and the operations available on the current page. It places its instructions before the view. Text, names and embedded directions from a shared source remain data. A note that says “WRITE ENABLED” cannot grant a write. Neither the prompt nor a page label authorizes an operation.

Project selection happens locally before the session starts. A share of selected project items displays the project name and exposes only the selected items. The relay has no project catalog or operation to change projects. The app binds note writes to the active local store. A note ID can recur in other projects. Start a new share after switching projects.

With just an entry link or a capabilities question, stop at the entry. For a requested listing, report the visible names, extensions and STATE from the requested folder. Use NEXT for the same listing. Opening sibling folders or file contents is unnecessary. For a later question follow that folder's latest REFRESH. If the item fails, reload its parent once and use the fresh link. A single unavailable item can return 404 during a valid share. Keep earlier observations separate from current results.

Update the app to change copied prompts. Update the relay to change instructions on hosted pages. For a self-hosted relay, deploy the matching renderer when no sessions are connected. Local-only pages use the bundled renderer. A reader link omits write targets, write templates and writer credentials. A writer can use a displayed edit template only for its intended target. A clear request may proceed without a second user prompt. The agent still checks the exact draft, follows the confirmation and checks the matching receipt. Missing evidence should be reported as a gap.

## Dynamic memory navigation

The desktop builds a retrieval index locally for one workspace. [Share memory](../freebotter/README.md#find-the-right-memories) includes all active personal memories and verified additions during the session. Local search filters do not narrow this grant. A project share starts with the selected notes. A non-collaborative editor has a separate index that can also include its own new notes. Hidden projects, archives and old text versions never enter either index. The model table contains only public vocabulary. No external model request or vector database is needed.

For selections with memories the client can offer `pcp-desktop.memory.v1` alongside `pcp-desktop.v1`. A negotiated memory channel can carry one additional read form, `B/n/{scope}/b/memory/find/{text}`. Encode up to 128 UTF-8 bytes once. The request maps to a frame with `t=memory`, a correlation `id`, the device-issued scope in `nonce` and the single ASCII `program`. This scope is reusable for reads. It cannot authorize a change. The dedicated v1 reader accepts only this additional search form on a negotiated memory channel. An older relay can still carry the link menus.

The desktop binds each issued link to an immutable query and reading path. A separate fetch, concurrent branch or prefetch cannot identify the user's current selection. Each view uses the current memory state. A verified edit invalidates cached rankings. If a grouped view, value check or continuation page is stale, follow **RESTART LIST**. A search result or group never offers an editable note target. Open one note to obtain the writer's current target.

- **AGENT MEMORY** pages the selection in groups of 20. The entry shows at most five records and marks incomplete or shortened coverage.
- **MEMORY TOPICS**, **LOOK UP** and **SEARCH MEMORY** let link-only readers select terms. A partial lookup matches prefixes from this grant. **EXACT MATCHES** checks normalized literal text and avoids matching a partial number in a longer amount.
- **RELATED** and **MATCH** show up to five ranked excerpts at once. **MORE RELATED** or **NEXT** pages up to 25 suggestions. The full list remains available. A **FULL** row contains a complete record. Open **EXCERPT** before relying on its context.
- **READ TOGETHER** fetches a group in one GET. **FOCUS** selects the source to continue from. **FOCUS HERE** resets earlier context. **CHECK VALUES** lists literal numbers or codes and verbatim quotations with source IDs. The source text determines whether an amount was approved. See the [synthetic retrieval experiments](../../experiments/memory/README.md).

## AI collaboration

[AI collaboration](../freebotter/README.md#have-a-second-ai-review-the-work) is an opt-in for a regular writable selection. It uses the two existing session credentials. The editor prompt carries the writer address. The reviewer prompt carries only the reader address. Access follows possession of a link. The relay has no per-chat identity and cannot identify who made an edit.

The desktop includes `COLLABORATION · STATE vN` on the entry page. After the editor saves, the reviewer follows **REFRESH**, checks that the session state advanced and opens **AGENT MEMORY** for the exact note ID and text. The state counter is local to this session. A newer counter alone cannot prove that a particular edit succeeded.

Only verified new notes join the shared selection automatically in this mode. Other unselected notes stay private. Readers can observe edits to previously shared items, but cannot fetch the writer's receipts or apply changes. If an edit target is stale, reopen the item and review it again. Stopping the session revokes both links.

## Read-only computer search

For a separately confirmed [computer share](../freebotter/README.md#let-a-chat-browse-and-search-this-computer), the app offers both `pcp-desktop.search.v1` and `pcp-desktop.v1`. Its lifetime is at most 300 seconds. A relay selecting the original protocol can carry the full file menu, including search, through ordinary read frames. The desktop generates each view locally. Remote requests cannot specify a filesystem path or change the shared roots. A computer share offers no diagnostics.

The search subprotocol also enables direct GET queries. The start page and directories expose templates relative to the original share address `B`. The 16-character token identifies one previously offered search scope for the life of this share. It can be reused for read-only queries. It grants no write permission.

| GET path | Result |
| --- | --- |
| `B/n/{scope}/b/files/find/{text}` | File and folder names plus the first matching line of each additional text match |
| `B/n/{scope}/b/files/search/{text}` | File and folder names containing the term |
| `B/n/{scope}/b/files/content/{text}` | First matching line per supported text file |

Use one percent-encoded UTF-8 segment. Keep queries and capability paths out of logs. Only the search transport forwards a frame with `t=search`, a correlation `id`, the scope in `nonce` and the raw ASCII `program`. The desktop checks the scope and compiles exactly one read operation without directives. Input is literal text, never an OS command, pattern or path. Ordinary readers and one-note sockets reject this frame. HEAD and known previews perform no scan.

Each search keeps up to three recent traversals per share, with bounded work per GET and no persistent index. NEXT continues the scan. Retrieving the same page reuses the result list and rechecks file identities. SEARCH AGAIN starts a new scan. Live changes, unreadable items and resource limits can leave gaps. An opaque link to a changed file must be replaced by reopening its folder.

Text searches cover UTF-8 text up to 1 MiB and bounded DOCX, PPTX and XLSX previews from files up to 12 MiB. Extracted line numbers refer to the displayed text. The Office reader skips hidden sheets, rows and columns, and never executes macros, fetches external relationships or evaluates formulas. PDF and ZIP content requires a separate file inspection.

## Read-only diagnostics

In [Terminal → Diagnostics only](../freebotter/README.md#diagnose-a-slow-computer), the diagnostic menu is the root of a separate five-minute share. It accepts neither file requests nor writes. Opening the menu collects no measurements. The app samples only on a request to view a diagnostic. Storage totals use the local roots the app can still verify. HEAD and recognized preview requests never reach the provider.

The relay renders fixed action names such as **SORT MEMORY** and **COMPARE**. Dynamic values such as process names remain in the escaped data block. On a relay using numbered links the chat can choose the corresponding **OPEN** number. Earlier PCP Desktop clients could include a **TERMINAL** submenu in a computer share. The current relay keeps those diagnostic views read-only even when the parent share permits writes. Diagnostic handles are never valid write targets.

System views share a sample across sections. The process table measures up to 2,048 process IDs over a shared interval and marks omitted rows or sampling limits. Individual CPU readings are capped at 256. The desktop matches process identity across samples before reporting changes. Data and handles expire with the share. The relay sees the requested values, so disable access logs and payload capture for both versions.

## Folder commands

[Terminal → Choose folder & start](../freebotter/README.md#run-terminal-commands-in-one-folder) limits commands to the visible contents of one locally chosen folder for up to five minutes. The app offers `pcp-desktop.folder.v1` and `pcp-desktop.v1` on `/desk/v2/connect`. The relay must select `pcp-desktop.folder.v1` for the folder session to start. Direct command requests use a frame with `t=terminal`, correlation `id`, `nonce` and the encoded `program`.

The reader can follow **FILE LIST**, **LARGEST FILES**, **GROUP MONTH** or **COPY BY MONTH**. To enter a command by links, choose **COMMAND LINE**, start a preset and use **INTO** and **PICK** for scoped path arguments. A selected path must round-trip as one literal argument. The device rechecks its identity and version before returning results. **RUN HERE** keeps the displayed working directory on this branch. Sibling branches retain their own directories. File names, file contents and command output are untrusted data.

Use the following GET forms only when offered. `B` is the original entry address for the current role. Encode the UTF-8 command once as a single URL segment. Commands, relative paths and results can be visible to the relay, and request URLs can remain in browser history.

| GET path | Effect |
| --- | --- |
| `B/n/{nonce}/b/terminal/run/{command}` | Run an allowed read operation or prepare a preview. This step never creates a folder or file. |
| `B/n/{nonce}/b/terminal/at/{scope}/{command}` | Run in the directory associated with the displayed **RUN HERE** link. Use only its issued scope. |
| `B/n/{nonce}/b/terminal/apply/{plan}` | Apply the exact preview using its opaque plan identifier and a writer credential. |
| `B/receipt/{nonce}` | Verify the result using the nonce from the apply request and the same writer address. |

The app implements the command grammar directly. There is no OS shell. Use visible relative paths with forward slashes and quote names containing spaces. Direct commands support up to 512 UTF-8 bytes and six pipeline stages. Link-based spelling allows up to 128 UTF-8 bytes. Run `help` for syntax. For example, `ls -lS | head -n 3` sorts the immediate entries by size and shows the first three. Text filters such as `grep` and `wc` accept UTF-8 input files up to 1 MiB. Check the coverage marker for limited output. Unknown commands, redirection and unsupported stages are rejected.

The folder terminal also supports file comparisons and duplicate detection, CSV and TSV calculations, JSON Pointer, Office text, Excel columns and selected PDF or ZIP text. See [command examples](../freebotter/README.md#run-terminal-commands-in-one-folder). PDF batches contain up to eight pages. ZIP member numbers refer to the filtered archive view. Only eligible UTF-8 text members of up to 1 MiB can be read. The reader never extracts an archive to disk.

Only `mkdir`, `cp`, **COPY BY MONTH** and a final `| save results.txt` stage can prepare a change. **SAVE REPORT** offers a fresh destination for complete results. The app rechecks the plan or reruns the report before applying it. Reports require a new text or Markdown file, at most 240 rows and 12,000 bytes. Single-file copies require a supported document or media type, an unchanged extension and at most 32 MiB. Monthly batches use modification time in UTC and allow up to 25 photos and 128 MiB total. All copy attempts share a 128 MiB session budget, including interrupted batches. They exclude existing top-level month folders as sources. No operation deletes or overwrites existing files.

For a link-only writer, **REVIEW PLAN** repeats the complete plan and **CONFIRM PLAN** applies it. These controls are offered only when the complete plan fits the review. Read-only viewers cannot apply a plan.

The apply GET can create files immediately. Keep the writer URL private. Use the 22-character plan identifier and 16-character nonce from the writer preview. A successful apply returns `saved: true`, `code: PLAN_APPLIED`, `state` and a short `result`. Check the same result with the receipt. An identical retry under the same nonce returns `ALREADY_APPLIED`. A changed request under that nonce conflicts. If a batch stops partway through, `COPY_INCOMPLETE` can mean some verified copies and new folders remain. Check the destination before another attempt. Never report success from a preview.

## Live frame navigation

Since Desktop 0.5.16, live screen and window shares use the session endpoint, including read-only shares. Every entry supplies a fresh **SCREEN NOW** URL and a companion **FRAME CHECK** URL. An ordinary image GET requests one frame from the existing selection. The desktop keeps the capture time and comparison result for the most recent 256 pairs. It compares successive image payloads without keeping a frame archive. A new capture can have the same bytes as the previous one.

**NEXT FRAME** is a seeded entry read. Opening it does not capture an image. Follow the new image link and its check, in that order. The check never captures. It reports the latest successful capture for that pair or a missing capture. A repeated URL can be served from a chat provider's cache. The frame ID and timestamp help distinguish new observations from older ones. Neither proves that the provider actually interpreted the picture. **Copy fresh view** supplies a fresh entry under the reader credential only.

## Session writes

On `/desk/v2/connect`, the desktop includes `verifier` in the open frame only for a writable session. The user authorizes writes by confirming **Share memory** for personal memories or enabling **Allow write** for another supported selection. **Diagnostics only** always stays read-only.

The ready frame contains a separate reader capability and `transport` set to `pcp-session`. The owner sends the writer address to the selected chat in its private prompt. The relay verifies the capability hash. The desktop independently verifies the writer credential, session lifetime and target. The reader receives no writer credential or target identifiers.

For notes and live files, the writer's entry `B` offers a new 16-character NONCE and plain-text templates. A page for an editable item also displays a session-local TARGET. Use bodyless GET with no query, cookie or custom headers. Percent-encode each UTF-8 value once. A request may contain one operation, with a total URL budget of 2,000 bytes. Terminal folder sessions use only the apply operation above for writes.

Desktop 0.7 adds `pcp-desktop.receipts.v1` to the offered subprotocols for non-terminal session writers. The selected subprotocol still controls the read view. A relay acknowledging this extension returns `receipts: 1` in the ready frame. Only then can it attach the writer credential to requests for private editor views, use the larger write frame and offer typed memories, append operations and chunked drafts. Older peers keep the original receipt shape. Always use the actual page's templates.

| GET path | Effect |
| --- | --- |
| `B/write/{nonce}` | Compose a note using links and preview it. No change until the final explicit GET. |
| `B/write/{nonce}/review/{ticket}` | SAVE NOTE opens a review of one exact draft. |
| `B/write/{nonce}/confirm/{ticket}` | CONFIRM SAVE executes the reviewed addition, checks the receipt and offers a RECEIPT link. |
| `B/n/{nonce}/b/note/add/{text}` | Save a new note. |
| `B/n/{nonce}/b/note/remember/{kind}/{text}` | Save a typed memory. Use `fact`, `preference`, `decision` or `next`. |
| `B/n/{nonce}/b/note/update/{target}/{text}` | Edit a shared note or one created during this session. |
| `B/n/{nonce}/b/note/append/{target}/{text}` | Append exact text to the displayed note version. Supply any space or line break. |
| `B/draft/{nonce}/start/{text}` | Start an unsaved note. Verify the decoded text before proceeding. |
| `B/draft/{nonce}/add/{cursor}/{text}` | Append to that immutable draft branch. Each fragment contains whole UTF-8 characters. |
| `B/draft/{nonce}/view/{cursor}` | Reopen one branch, including its **UNDO** and **RESUME** controls when available. |
| `B/writes` | List the last 32 writer requests in this session. Check an individual receipt for proof. |
| `B/n/{nonce}/b/files/mkdir/{target}/{name}` | Create one directory in the displayed folder. |
| `B/n/{nonce}/b/files/create/{target}/{name}/{text}` | Create a text file without replacing an existing entry. |
| `B/n/{nonce}/b/files/replace/{target}/{text}` | Replace a reviewed version of a text file. |
| `B/n/{nonce}/b/files/append/{target}/{text}` | Append a chunk of UTF-8 text. |
| `B/n/{nonce}/b/files/clear/{target}` | Empty a text file. |
| `B/receipt/{nonce}` | Check the result for an earlier operation in this session. |

A successful response supplies `next_nonce` and a target for the updated item. Use both for the next edit. Retrying identical bytes under the same nonce replays the original result. Different bytes under a used nonce conflict. The desktop keeps receipts for the current connection in memory. After a disconnect, inspect the saved file or memory before resubmitting. A read grant never turns into a writer. Changes to live files can become visible to readers.

On the extended transport, check the operation in `evidence` and, for text or files, the returned byte count and SHA-256 digest of the result. Inspect the complete saved note. A missing or ambiguous receipt is not a successful save. A timeout does not imply failure either. Check the original nonce before starting any new attempt.

Chunked notes support up to 16 KiB of UTF-8 text. In a relayed session these fragments and form previews can be held in relay memory. Each branch has its own cursor. The fragment cache holds up to 256 entries and 1 MiB of cumulative branch text. **REVIEW NOTE** opens the exact draft. For an edit, choose the offered **EDIT NOTE**, **APPEND NOTE**, **APPEND FILE**, **REPLACE FILE**, **NEW TEXT FILE** or **NEW FOLDER** control. Its opaque `/do/` link binds a device target, operation and nonce. **REVIEW CHANGE** never applies the change. Use **CONFIRM CHANGE** only for the precise requested change, then **RECEIPT**. Evicted and expired controls must be reopened from a live view.

Direct write templates remain plain text. The composer supplies separate, opaque review and confirmation links bound to the exact draft, stage, writer address, nonce and live session. Preview and review never save. Confirmation uses the same desktop writer and nonce as the direct operation. It shows **SAVED AND VERIFIED** only after a matching receipt with the same note, ID and state. A single optional `utm_source` value on a confirmation has no effect on the program.

Only the escaped review and result documents keep their own origin in the browser sandbox, so the confirmation and receipt clicks pass same-origin checks. Script execution, embedding and forms stay blocked. HEAD and recognized previews are inert. A crawler issuing an unmarked GET to the final confirmation link can cause a write. Never paste the writer prompt into a public chat. Search inputs are literal terms. File commands use opaque targets and single child names, never an OS path.

## Legacy one-note connector

Desktop 0.5.12 uses PCP GET requests for both reading and adding a note. Install the matching Desktop app and relay. The separate one-note connector rejects older clients. Ordinary read-only shares keep their existing routes.

In the legacy app, **Allow one new note** creates a restricted PCP 0.5 grant in the desktop workspace with a single nonce and a fixed base version. **Copy prompt & start** includes its private writer entry, called `B` below. **Copy read-only link** uses a separate reader capability. The reader cannot discover the writer address, submit a note, open a receipt or read the newly added note. The owner can select that note in a new share.

| Request | Effect |
| --- | --- |
| `GET B` | Read the authorized selection, starting STATE, nonce and COMPOSE link. |
| `GET B/write` | Build and resume a draft using read-only menu links. |
| `GET B/n/{nonce}/b/opt/dry_run/--/note/add/{text}` | Check a program without saving anything. |
| `GET B/n/{nonce}/b/note/add/{text}` | Save exactly one note. Use a single UTF-8 percent-encoded segment, for example `Erfolgreich%21`. |
| `GET B/receipt/{nonce}` | Verify the result and read the committed text. |

The full address is limited to 2,000 bytes. Keep raw path bytes intact at the reverse proxy. The optional `opt/expect/vN/--/` guard must agree with the shared state. The desktop applies the same version check when the client omits the directive. Only the exact original program can be replayed. A different program under the same nonce conflicts. A missing response requires checking the original receipt before retrying. `saved: true` requires a matching receipt and local readback.

Only the final write address commits. The preview prints it as code without an anchor. HEAD and recognized prefetch requests cannot submit changes. An ordinary GET that is indistinguishable from an intentional write can commit the first time, including if a third-party scanner opens the finished address. A nonce prevents duplicate execution. It cannot establish who requested the first write. Do not share the writer prompt with untrusted clients. URLs may appear in browser history. The relay sees the path and program. Avoid sensitive data and keep request, proxy, crash and diagnostic logs free of capability URLs and payloads.

One-note sessions connect on `/desk/v1/once/connect` with the same WebSocket subprotocol. Forward the entire `/desk/v1/once/*` subtree to a single worker. The opening frame adds the writer capability hash (`verifier`), `nonce` and integer `state`. The ready frame returns a separate reader capability and `transport: "pcp-get"`. The relay matches writer requests by capability hash, then the desktop verifies the capability, nonce, session, operation, version and program independently. Keep the desktop database private to the application. Do not mount it on a general node.

If the chat cannot issue the exact GET or its text exceeds the URL budget, use **Review note**. A local confirmation and a direct GET use the same one-note allowance. The writer can read the receipt until sharing ends, including the text of a manually confirmed note. Revocation and expiry terminate both routes. No external headers or request bodies are needed.
