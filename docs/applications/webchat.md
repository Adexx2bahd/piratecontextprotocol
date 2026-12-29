# Give a webchat project context

A webchat that can fetch ordinary links can read an authorized project. The person using the cockpit reviews the chat's proposed text and decides whether to save it. A later chat can start from a new link to the same project. No chatbot account, API key, browser extension or MCP client is required by PCP. What the chat can retrieve depends on its web access.

## First handoff

1. Open a persistent workspace in the [cockpit](../deployment/owner.md). Select **Links & Access → Free webchat**. The regular **For chat** dialog also offers this option. It always starts a separate read-only handoff.
2. Enter a recipient label and choose records. The default is **Selected records only** for one hour. **Entire workspace** allows later reads of other records, including records added during the grant. The label helps identify a link and does not authenticate the recipient.
3. Choose **New note** and **Review selection**. Check the names, values, destination, scope and expiry. **Copy for chat** creates a fresh link and copies a prompt with the current minimum STATE. Anyone with the link can read the authorized data until access ends. Recipients and their providers can retain copies.
4. Paste into the chat. Ask it to follow the offered links and cite source IDs, STATE and any missing evidence. A cloud chat needs an accessible HTTPS node. Local addresses work for a browser on the same machine.
5. For a synthetic test, tell the chat “470 euros was a proposal. We approved a maximum of 437 euros. Draft a note about the final decision.” Expect one JSON object. Paste it under **Review a draft** and choose **Preview draft**. Check the amount, project and state yourself. Correct the JSON and preview again if needed.
6. Only **Save note** authorizes a write. Wait for **Saved and verified** and the record ID. If the connection drops, use **Check status** with the same request ID. Retry the same reviewed request only when offered. For a conflict, start a fresh handoff.
7. Choose **Share this record with a new chat**. The saved record is selected for your review. Add any other context and explicitly copy a fresh prompt. A previous selection of record IDs remains unchanged. **Stop sharing** revokes the handoff. Older links can also be revoked under **Grants**.

The project can outlive a link. The disposable demo and public temporary workspaces are unsuitable for next-day continuity. A signed-in nested demo uses context copy only.

## When the chat cannot navigate

Use **Supply a missing page** to copy just the requested list page and the draft instructions. **Next page** follows the server cursor. If a reader sees only operation labels, avoid constructing addresses from them. For a chat with no web access, choose **Copy context only** before starting. This copies the authorized workspace evidence, version and draft format without a PCP access address. Optional sources stay out of that transfer. Use **Copy reviewed text** in the [file picker](sharing.md) for a separate text excerpt.

The start prompt asks the chat to refresh once if the state is too old, restart paging once when versions change and report gaps or uncertainty if that fails. The server checks the returned version against the handoff and the current workspace at commit time. A returned version cannot prove that the chat read or understood every record.

## Draft contract

This is a cockpit transfer format. Use the actual request ID from the prompt and the version that was read.

```json
{"v":1,"request_id":"example","base_state":"v12","note":"Approved budget up to 437 euros."}
```

Return `null` for no final decision. The request ID confers no permissions. The owner chooses one operation per handoff.

| Choice | Required text field | Destination |
| --- | --- | --- |
| New note | `note` | One new note |
| New task | `task` | One new task title |
| Update selected memory | `memory` | A new revision of the existing key selected by the owner |

The server accepts exactly the four fields shown, with the appropriate text field. Empty, duplicate or extra fields, invalid types, unsupported versions and oversized text fail validation. The default limit is 1,024 UTF-8 bytes. Text stays data throughout. Never paste passwords or access links into drafts.

## Optional sources and writing

Select these before reviewing the handoff. The combined profile exposes selected data in HTML or Markdown. The original workspace grant remains read-only. Source versions are independent.

| Source | Lifetime and behavior |
| --- | --- |
| [English writing menu](writing.md) | Note drafts only. Undo and resume within the handoff while the workspace version stays current. The final JSON goes through the same review. |
| Reviewed files | A five-minute frozen selection from this tab. The node sees the full snapshot on each file request. The reader receives only the requested section. Closing the tab, navigating away or stopping file sharing ends this source. |
| Optional Mac client | A separate five-minute pairing with local approval requires an experimental client distributed separately from Freebotter. Live folder, accessible window text, optional window image and a controlled Playground are experimental. Pair before giving the prompt to a chat. |
| Application | Up to eight active read-only grants in this workspace. The node renders the grant's configured landing fields only. An [Anything](anything.md) endpoint can change on each read. A captured [MCP result](mcp.md) is frozen. Revoking the application grant or disabling the application removes access. |

Stopping one source leaves the others available. Revoking the handoff stops all routes through it. Separately issued application links retain their own expiry and revocation. A new handoff creates independent rights. Check the old grant if the previous chat should lose access.

## Operator details

Use one server process for active sockets. Configure `PCP_PUBLIC_ORIGIN` for that server. In addition to the configured Basic mounts, forward `/pcp/chat/v1/*` unchanged and allow WebSocket upgrades on `/pcp/chat/v1/connect` with subprotocol `pcp-chat.v1`. The combined file and device sources connect directly to this node. Keep raw paths, credentials, frames, prompts and POST bodies out of logs. The standalone PCP Link relay has its own setup.

The public HTTP routes under `/pcp/chat/v1/` use bodyless GET. HEAD and recognized preview requests never execute commands. POST returns 405, including on the former `/pcp/chat/v1/act` endpoint. The optional Playground executor requires a separate private address. The webchat read link alone cannot dispatch a device action.

The cockpit uses POST for `chat/start`, `chat/context`, `chat/preview`, `chat/confirm` and `chat/status` under its private API. Local calls require the cockpit header. Web administration requires the owner session, origin and CSRF checks.

SQLite adds handoff, optional source and action records on startup. A review holds its text until replaced, cleared with `null`, committed or cleaned up on a subsequent handoff after expiry. Successful writes consume an internal grant limited to the single chosen operation. One request permanently binds the program digest, grant and nonce before execution. Confirmation reuses the NBL compiler, version guard, transaction and receipt. Verification compares the committed record to the bound program. The owner can inspect a result even after the read grant has ended. Protect the database and backups as private workspace data.

## Reproduce the checks

- Run `.venv/bin/python -m pytest -q tests/test_webchat.py tests/test_chat_store.py tests/test_chat_profile.py` for link navigation, version changes, authorization, retries and simulated devices.
- For an optional browser check, install Playwright in the development environment, run `.venv/bin/python -m playwright install chromium` and then `.venv/bin/python experiments/webchat/browser.py`. Set `PCP_CHROMIUM` to an existing Chrome executable to use it instead. The script starts temporary loopback nodes, exercises both cockpit modes and uses independent browser contexts.
- See the [writing comparison](../../experiments/writing/README.md) for the link-based input experiment. Record future provider tests by date, guest or signed-in mode, confirmed destinations and exact outcomes. Keep test data synthetic.
