# Share selected text files with an agent

[Open PCP Link](https://pcp.cx/share) in a browser, or choose **Applications → Share files** in the PCP dashboard. Your device connects out to the relay. You can leave your router as it is.

1. Click **Choose folder** or **Choose files**. For a first test, create a file called `sample.txt` with a few lines of invented data. Folder contents start unchecked.
2. Select the files. If you want the agent to browse them, check **Share folder structure** after choosing a folder. Click **Review selection**. Check the names and the full text for anything private. Only the reviewed selection can be shared. Later edits need a new link.
3. Pick a lifetime and click **Create link**. **Copy for chat** copies the link and a request to summarize the files. Paste it into a chat with web access. Keep the original tab open while the agent reads.
4. Click **Stop sharing** to end access. Leaving the page or losing the connection also ends the share. The relay enforces a ten-minute maximum even if your browser goes to sleep.

The browser accepts up to 12 UTF-8 files within 32 KiB including names and formatting. Supported extensions are `.txt`, `.md`, `.csv`, `.tsv`, `.json`, `.rst`, `.yaml`, `.yml`, `.toml`, `.py`, `.js` and `.ts`. The picker skips hidden entries and lists up to 500 eligible files.

## Read a folder snapshot

The default view shows the complete selection with distinct base names. **Share folder structure** includes the selected folders below the root. Two files such as `Finanzen/README.md` and `Protokolle/README.md` can coexist. The root name, unchecked siblings and empty folders are omitted. Changing a check mark invalidates the preview.

The explorer serves one directory or text excerpt per page. Match numbered **DIR** and **FILE** controls to the names above them. **UP** opens the parent and **ROOT** opens the shared root. **NEXT** and **PREV** navigate up to eight entries or 100 lines per page. Text pages also break after 4,096 characters. A long line keeps its number and shows a continuation offset. Cite the snapshot ID, observation time, relative name and line numbers. **REFRESH** reads the same frozen selection. No request opens a path on the sender's device.

If a reader cannot follow the controls, use **Copy reviewed text**. The clipboard then contains the selected names, captured time and numbered text without an access link. You can use this before creating any link.

To try the synthetic Fjord example, run `.venv/bin/python -m pytest -q tests/test_explorer.py`. The test follows offered links to compare the proposal in `Protokolle/Planung.md` with the decision in `Protokolle/Freigabe.md` and checks the four items in `Finanzen/Budget.csv`. It also exercises duplicate base names, paging, hostile text, expiry and revocation.

## Who can read the files?

Anyone with the URL can read and save the snapshot while it is active. The relay at pcp.cx sees the entire selection on each data request, including relative names if enabled. Only the requested view goes to the reader. The relay keeps active connections in memory and has no file archive. The browser, chat provider or recipient may keep copies, even after you stop sharing. Use non-sensitive material you have permission to share. Leave out passwords, personal information and private keys.

A reader can request the snapshot again or open HELP. It cannot browse outside the selection, edit files or run commands. The reader needs permission to open the URL. If a chat cannot fetch it, check the page is still open and the countdown is running.

## Terminal

With PCP server 0.5.5 or later installed, run `pcp link share sample.txt --ttl 300`. Check the preview and confirm with `y`. Press Ctrl+C to stop early.

## Run a relay

For a local test, start `pcp link relay --origin http://127.0.0.1:8790` and run `pcp link share sample.txt --relay http://127.0.0.1:8790` in another terminal. Only local clients can open that link.

For a public relay, use a dedicated HTTPS origin and a single relay process. Set `PCP_LINK_ORIGIN` on the dashboard server to the relay origin. Browser connections must come from that same origin or a loopback dashboard. The terminal client also accepts `--relay`. The optional `link` profile in the Caddy Compose example shows an isolated container. Set the hostname in the Compose file and enable the commented proxy block before starting it with `docker compose --profile link up -d`. Allow WebSocket upgrades and exclude private URLs from logs.

Both experimental file profiles use the WebSocket endpoint `/link/files/v1` and read-only PCP 0.4 entry URLs. The terminal and flat browser mode use `pcp-files.v1`. The optional explorer selects `pcp-files.v2` and requires an updated relay. Its snapshot payload contains ordered `{path, text}` objects. Only server-issued IDs and page numbers appear in child URLs. A changed snapshot terminates the share. These profiles implement a limited subset of the [PCP Link design](https://pcp.cx/try/link.html) with a separate browser handshake. You can also share [MCP tool results](mcp.md). Live tool execution remains a proposal.
