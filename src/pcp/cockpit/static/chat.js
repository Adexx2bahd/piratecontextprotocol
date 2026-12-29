import { nestedDemo } from './session.js'
import { selectFileSnapshot } from './share.js'

const names = { notes: 'Notes', tasks: 'Tasks', memory: 'Memory', board: 'Board posts' }
const kinds = { 'note/add': 'note', 'task/add': 'task', 'mem/set': 'memory' }
const objects = { notes: 'note', tasks: 'task', board: 'dd', memory: 'mem' }

function shareSnapshot(session, snapshot, status) {
  const ws = new WebSocket(session.connection.replace(/^http/, 'ws'), 'pcp-chat.v1')
  ws.onopen = () =>
    ws.send(
      JSON.stringify({
        request_id: session.request_id,
        key: session.pairing.files,
        source: 'files',
      }),
    )
  ws.onmessage = ({ data }) => {
    const frame = JSON.parse(data)
    if (frame.t === 'ready') status.textContent = 'File snapshot active. Keep this page open.'
    else if (frame.t === 'read') ws.send(JSON.stringify({ id: frame.id, ...snapshot }))
    else ws.close()
  }
  ws.onclose = () => {
    status.textContent = 'File snapshot ended. Start a new handoff to share it again.'
  }
  return ws
}

export function chat(ctx) {
  const { current, view, state, api, esc, copy, failure, remember, refresh } = ctx
  const root = document.createElement('div')
  root.className = 'webchat builder grid'
  view.replaceChildren(root)
  const find = (s) => root.querySelector(s)
  const checked = (s) => [...root.querySelectorAll(s + ':checked')].map((e) => e.value)
  const wid = current.id
  const saved = 'pcp.handoff.' + (state.demo ? 'demo.' : '') + wid
  let snapshot, dispose, socket, previous
  const close = () => {
    dispose?.()
    socket?.close()
    socket = null
  }
  window.addEventListener('pagehide', close, { once: true })

  async function setup(select) {
    close()
    previous = null
    root.replaceChildren()
    snapshot = null
    const { records } = await api('links/catalog', { wid })
    if (!root.isConnected) return
    const apps = state.grants.filter((g) => g.application && !g.write && g.status === 'Active')
    root.innerHTML = `<article class="panel">
      <div class="head"><h2>Share project context</h2><span class="badge">Read only</span></div>
      <div class="flow builder-editor" id="chat-options">
        <div class="builder-pair"><label>Recipient label<input id="recipient" value="Assistant" maxlength="64"></label>
          <label>Expires<select id="expiry"><option value="3600">In 1 hour</option><option value="86400">In 24 hours</option><option value="604800">In 7 days</option></select></label></div>
        <label>Access<select id="scope"><option value="selected">Selected records only</option><option value="read">Entire workspace</option></select></label>
        <div id="chat-records">${
          Object.entries(records)
            .map(([name, rows]) =>
              rows.length
                ? `<details class="block" ${name === 'notes' || name === select?.collection ? 'open' : ''}>
            <summary>${names[name]} · ${rows.length}</summary><div class="pick">${rows
              .map(
                (r) =>
                  `<label><input type="checkbox" name="${name}" value="${esc(r.id)}" ${select?.collection === name && select.id === r.id ? 'checked' : ''}>
              <code>${objects[name]}.${esc(r.id)}</code><span>${esc(r.text)}</span></label>`,
              )
              .join('')}</div></details>`
                : '',
            )
            .join('') ||
          '<p class="sub">No records yet. Choose the entire workspace to start an empty project.</p>'
        }</div>
        <p id="all-warning" class="local-note" hidden>All existing and future records are readable until access ends. The first page is a sample.</p>
        <label>Ask for one draft<select id="operation"><option value="note/add">New note</option><option value="task/add">New task</option><option value="mem/set">Update selected memory</option></select></label>
        <p class="sub" hidden id="mem-help">Select exactly one existing memory above as the destination.</p>
        <div ${state.demo ? 'hidden' : ''} id="sources"><details><summary>Optional sources and writing</summary>
          <div class="flow bar">
          <label><input name="feature" type="checkbox" value="writing">Experimental English writing menu</label>
          <label><input name="feature" type="checkbox" value="files">Reviewed file snapshot · 5 minutes</label>
          <label><input name="feature" type="checkbox" value="mac">Pair a Mac · 5 minutes</label>
          <div id="mac-options" class="flow" hidden><label><input name="feature" type="checkbox" value="screen">Allow one selected window image</label>
          <label><input name="feature" type="checkbox" value="actions">Allow a separate action client for approved demo controls</label></div>
          ${apps.map((g) => `<label><input name="app" type="checkbox" value="${g.id}">${esc(g.application)} · ${esc(g.label)} #${g.id} · ${esc((g.fields || []).join(', '))} · ${g.expires ? 'expires ' + esc(new Date(g.expires * 1000).toLocaleString()) : 'until revoked'}</label>`).join('')}
          <p class="sub">The node can see selected data. Anyone with the link can read active sources. Review each application grant before including it.</p></div></details></div>
        <div id="chat-files" hidden></div>
        <p class="sub">The recipient label is for your records. Anyone holding the link can read the shared data and retain copies.</p>
        <div class="tools"><button id="review-source" class="btn hot">Review selection</button></div>
      </div>
      <div class="flow builder-editor" id="handoff" hidden></div>
    </article>
    <article class="panel"><div class="head"><h2>Review a draft</h2><span id="chat-state" class="badge">${esc(current.name)}</span></div>
      <div class="flow builder-editor">
        <label>Request ID<input id="request-id" spellcheck="false" value="${esc(sessionStorage.getItem(saved))}"></label>
        <label>Paste the chat’s JSON reply<textarea id="draft" rows="6" spellcheck="false" placeholder="One draft or null"></textarea></label>
        <div class="tools"><button class="btn" id="inspect">Preview draft</button><button class="btn" id="proof">Check status</button></div>
        <div id="proof-body" class="flow" aria-live="polite"></div>
      </div>
    </article>`
    const option = (s) => find('#' + s).value
    const preview = find('#handoff')
    const options = find('#chat-options')
    const mac = find('input[name=feature][value=mac]'),
      files = find('input[name=feature][value=files]')
    function config() {
      const selected = option('scope') === 'selected'
      const sections = selected
        ? Object.keys(names)
            .map((name) => ({ name, mode: 'pick', ids: checked('[name=' + name + ']') }))
            .filter((s) => s.ids.length)
        : [
            { name: 'notes', count: 5 },
            { name: 'tasks', mode: 'open', count: 5 },
          ]
      const operation = option('operation')
      const memory = sections.find((s) => s.name === 'memory')
      if (operation === 'mem/set' && memory?.ids.length !== 1)
        throw Error('Pick exactly one memory to update.')
      if (!sections.length) throw Error('Select at least one record.')
      const draft = {
        access: option('scope'),
        label: option('recipient').trim(),
        ttl: Number(option('expiry')),
        layout: { sections, priority: ['REFRESH', 'NOTES', 'TASKS'] },
      }
      if (files.checked && !snapshot) throw Error('Review your files first.')
      return {
        draft: JSON.stringify(draft),
        operation,
        memory_key: operation === 'mem/set' ? memory.ids[0] : '',
        features: checked('[name=feature]').join(','),
        apps: checked('[name=app]').join(','),
      }
    }
    options.onchange = (e) => {
      if (option('operation') === 'mem/set') find('#scope').value = 'selected'
      find('#scope').disabled = option('operation') === 'mem/set'
      find('#chat-records').hidden = option('scope') === 'read'
      find('#all-warning').hidden = !find('#chat-records').hidden
      find('#mem-help').hidden = option('operation') !== 'mem/set'
      const writing = find('input[name=feature][value=writing]')
      writing.disabled = option('operation') !== 'note/add'
      if (writing.disabled) writing.checked = false
      find('#mac-options').hidden = !mac.checked
      if (!mac.checked) for (const box of root.querySelectorAll('#mac-options input')) box.checked = false
      if (e.target === files) {
        dispose?.()
        snapshot = null
        find('#chat-files').hidden = !files.checked
        if (files.checked)
          dispose = selectFileSnapshot(find('#chat-files'), (s) => {
            snapshot = s
          })
      }
    }

    const run = (button, work) => {
      button.onclick = async () => {
        button.disabled = true
        try {
          await work()
        } catch (e) {
          failure(e)
        } finally {
          button.disabled = false
        }
      }
    }
    run(find('#review-source'), async () => {
      const args = config()
      options.inert = true
      const reviewed = snapshot
      let data
      try {
        data = await api('links/preview', { wid, draft: args.draft, reader: true })
      } finally {
        options.inert = false
      }
      if (!options.isConnected) return
      if (reviewed !== snapshot) throw Error('File selection changed. Review it again.')
      const { label, ttl, access } = JSON.parse(args.draft)
      options.hidden = true
      preview.hidden = false
      const extra = [...root.querySelectorAll('#sources input:checked')].map((x) =>
        x.parentElement.textContent.trim(),
      )
      preview.innerHTML = `<p>${esc(label)} · ${access === 'selected' ? 'Selected records only' : 'Entire workspace, including future records'} · ${ttl / 3600} h</p>
        <p class="stamp">STATE v${data.version} · ${esc(data.coverage)} · ${esc(args.operation + ' ' + args.memory_key)}</p>
        <pre>${esc(data.rows.join('\n'))}</pre>
        <p class="sub">${esc(extra.join(' · '))}</p>
        <div class="tools"><button id="online" class="btn hot" ${nestedDemo ? 'hidden' : ''}>Copy for chat</button><button id="offline" class="btn">Copy context only</button><button id="edit" class="btn">Edit</button></div>
        <p class="sub">Context only includes workspace data and the draft format. ${nestedDemo ? 'The signed-in demo supports context copy only.' : 'A cloud chat needs a reachable HTTPS node to use a link.'}</p>`
      find('#edit').onclick = () => {
        options.hidden = false
        preview.hidden = true
      }
      for (const [id, mode] of [
        ['online', 'url'],
        ['offline', 'copy'],
      ]) {
        run(find('#' + id), async () => {
          const controls = [...preview.querySelectorAll('button')]
          controls.forEach((b) => (b.disabled = true))
          try {
            const result = await api('chat/start', {
              wid,
              ...args,
              mode,
              reviewed_state: 'v' + data.version,
              ...(mode === 'copy' ? { features: '', apps: '' } : {}),
            })
            sessionStorage.setItem(saved, result.request_id)
            remember({ prefix: result.cap.slice(0, 8) }, result.cap)
            if (!root.isConnected) return
            find('#request-id').value = result.request_id
            find('#draft').value = ''
            invalidate()
            refresh(wid, true).catch(failure)
            await handoff(result, reviewed)
          } finally {
            controls.forEach((b) => (b.disabled = false))
          }
        })
      }
    })
    async function handoff(s, reviewed) {
      const message = s.message || s.offline + '\n\n' + s.context
      preview.innerHTML = `<div class="stamp">${esc(s.base_state)} · #${s.grant_id} · expires ${esc(new Date(s.expires * 1000).toLocaleString())}</div>
        <label>${s.url ? 'Start prompt and link' : 'Context only'}<textarea readonly rows="6" id="transfer"></textarea></label>
        <div class="tools"><button class="btn" id="again">Copy again</button>${s.url ? `<a class="quiet" href="${esc(s.url)}" rel="noreferrer" target="_blank">Open ↗</a>` : ''}</div>
        <p id="file-status" class="sub"></p>
        ${s.pairing?.files ? '<button class="btn" id="stop-files">Stop sharing files only</button>' : ''}
        ${
          s.pairing?.mac
            ? `<details><summary>Connect your Mac</summary><p class="sub">Use in the local client only. Never send these keys to the chat.</p>
          <label>Pairing data<textarea readonly id="pairing"></textarea></label>
          ${s.pairing.executor ? '<label>Private executor address<input id="executor" readonly autocomplete="off" spellcheck="false"></label>' : ''}</details>`
            : ''
        }
        <details><summary>Supply a missing page</summary><div class="flow bar">
          <select id="collection" aria-label="Page">${['entry', 'notes', 'tasks', 'board'].map((n) => `<option>${n}</option>`).join('')}</select>
          <div class="tools"><button class="btn" id="page">Read page</button><button class="btn" id="more" hidden>Next page</button></div>
          <pre id="evidence"></pre><button id="copy-page" class="btn">Copy with draft format</button></div></details>
        <div class="tools"><button class="btn danger" id="stop">Stop sharing</button><button class="btn" id="restart">New handoff</button></div>`
      if (s.pairing?.mac) {
        find('#pairing').value = JSON.stringify({
          connection: s.connection,
          request_id: s.request_id,
          key: s.pairing.mac,
        })
        if (s.pairing.executor) {
          attachExecutor(find('#executor'), s, run)
        }
      }
      find('#transfer').value = message
      find('#evidence').textContent = s.context
      let before,
        pageId = 0
      function clearPage() {
        pageId++
        find('#more').hidden = true
        find('#copy-page').disabled = true
        find('#evidence').textContent = ''
      }
      async function load(next) {
        clearPage()
        const id = pageId
        const part = await api('chat/context', {
          wid,
          cap: s.cap,
          request_id: s.request_id,
          collection: option('collection'),
          before: next ? before : '',
        })
        if (!preview.isConnected || id !== pageId) return
        find('#copy-page').disabled = false
        find('#evidence').textContent = part.context
        before = part.before
        find('#more').hidden = !before
      }
      find('#collection').onchange = clearPage
      run(find('#page'), () => load(false))
      run(find('#more'), () => load(true))
      run(find('#copy-page'), () => copy(s.offline + '\n\n' + find('#evidence').textContent))
      run(find('#again'), () => copy(message))
      run(find('#stop'), async () => {
        await api('revoke', { wid, grant: s.grant_id })
        close()
        refresh(wid, true).catch(failure)
        preview.replaceChildren('Access revoked. Copies may remain with the recipient.')
        const restart = document.createElement('button')
        restart.className = 'btn'
        restart.textContent = 'New handoff'
        restart.onclick = () => setup().catch(failure)
        preview.append(restart)
      })
      run(find('#restart'), () => setup())
      if (s.pairing?.files) {
        try {
          socket = shareSnapshot(s, reviewed, find('#file-status'))
          find('#stop-files').onclick = () => {
            socket?.close()
            find('#stop-files').hidden = true
          }
        } catch {
          find('#file-status').textContent = 'File connection failed. The workspace link remains active.'
        }
      }
      try {
        await copy(message)
      } catch {
        find('#transfer').select()
        failure(Error('Copy the selected text manually.'))
      }
    }

    const proof = find('#proof-body')
    function invalidate() {
      previous = null
      proof.replaceChildren()
    }
    find('#request-id').oninput = find('#draft').oninput = invalidate
    async function resolve(action, params = {}) {
      const request_id = option('request-id').trim()
      const draft = option('draft')
      const turn = (previous = {})
      proof.replaceChildren()
      const r = await api('chat/' + action, { wid, request_id, ...params })
      if (
        previous !== turn ||
        !root.isConnected ||
        draft !== option('draft') ||
        request_id !== option('request-id').trim()
      )
        return
      const kind = kinds[r.operation] || (r.task != null ? 'task' : r.memory != null ? 'memory' : 'note')
      const target = kind === 'memory' ? 'mem.' + r.memory_key : kind
      if (r.status === 'verified') {
        refresh(wid, true).catch(failure)
        const id = r.note_id || r.task_id || r.memory_key
        proof.innerHTML = `<strong>Saved and verified · ${esc(r.state)}</strong><p>${esc(current.name)} · ${esc(kind === 'memory' ? target : kind + '.' + id)}</p>
          <pre>${esc(r[kind])}</pre><button class="btn hot" id="new-chat">Share this record with a new chat</button>
          <p class="sub">Review the new selection before copying. Existing links keep their original scope.</p>`
        run(find('#new-chat'), () =>
          setup({ collection: kind === 'memory' ? kind : kind + 's', id: String(id) }),
        )
      } else if (r.review_id) {
        proof.innerHTML = `<strong>${esc(current.name)} · ${esc(target)} · ${esc(r.base_state)}</strong>
          <p class="sub">Check the exact text and all numbers. Edit the JSON above to correct it, then preview again.</p>
          <pre>${esc(r[kind])}</pre><button class="btn hot" id="save">${r.status === 'unverified' ? 'Not verified · Retry same request' : 'Save ' + kind}</button>`
        run(find('#save'), async () => {
          try {
            await resolve('confirm', { review_id: r.review_id })
          } catch (e) {
            proof.textContent = 'Not verified. Check status before retrying.'
            throw e
          }
        })
      } else
        proof.textContent =
          {
            empty: 'No final decision. Nothing to save.',
            pending: 'Waiting for a draft.',
            expired: 'Access ended. Start a new handoff.',
            conflict: 'Workspace changed. Start a new handoff.',
            unverified: 'Not verified. Inspect the receipt in Activity.',
          }[r.status] || 'Not verified.'
    }
    run(find('#inspect'), () => resolve('preview', { draft: option('draft') }))
    run(find('#proof'), () => resolve('status'))
  }
  setup().catch(failure)
  return () => {
    close()
    window.removeEventListener('pagehide', close)
  }
}

// Only the owner sees the executor base. Keep action URLs out of DOM, history and storage.
function attachExecutor(address, session, run) {
  const panel = document.createElement('div')
  panel.className = 'flow bar'
  address.closest('details').append(panel)
  const base = new URL('./act/' + session.request_id + '/' + session.pairing.executor, session.connection)
  address.value = base.href
  if (base.origin !== location.origin) {
    panel.textContent = 'Open the admin cockpit on the node to dispatch Playground actions from a browser.'
    return
  }
  panel.innerHTML = `<h3>PCP Playground</h3>
    <p class="sub">Read the Playground in the Mac view first. Only controls approved on the Mac will work. Up to ten actions per session.</p>
    <p class="sub">Action URLs can contain the text and run when opened. Keep them private.</p>
    <label>Observed Playground STATE<input name="state" autocomplete="off" spellcheck="false"></label>
    <label>Action<select name="target"><option value="sample_title">Set title</option>
      <option value="sample_message">Set message</option><option value="sample_preview">Click Preview</option>
      <option value="clear_title">Clear title</option><option value="clear_message">Clear message</option></select></label>
    <label>Exact text<textarea name="text" maxlength="1024"></textarea></label>
    <div class="tools"><button type="button" class="btn" id="apply-action">Apply on Mac</button>
    <button type="button" class="btn" id="check-action" hidden>Check receipt</button></div>
    <p id="action-result" class="sub" role="status"></p>`
  const field = (name) => panel.querySelector('[name="' + name + '"]')
  const result = panel.querySelector('#action-result')
  const receipt = panel.querySelector('#check-action')
  const attempts = new Map()
  const valid = (state) => typeof state === 'string' && /^[a-zA-Z0-9_-]{1,64}$/.test(state)
  let current
  panel.oninput = () => {
    current = null
    receipt.hidden = true
    result.textContent = ''
    field('text').parentElement.hidden = !['sample_title', 'sample_message'].includes(field('target').value)
  }

  function program() {
    const target = field('target').value
    const state = field('state').value.trim()
    if (!valid(state)) throw Error('Enter the observed Playground STATE.')
    if (target === 'sample_preview') return 'preview/' + state + '/sample_preview'
    if (target === 'clear_title' || target === 'clear_message')
      return 'clear/' + state + '/' + target.replace('clear_', 'sample_')
    if (!['sample_title', 'sample_message'].includes(target)) throw Error('Choose a Playground control.')
    const text = field('text').value
    if (!text) throw Error('Enter text or choose a Clear action.')
    if (['.', '..', '--'].includes(text)) throw Error('Choose text other than a reserved path segment.')
    if (new TextEncoder().encode(text).length > 1024) throw Error('Use up to 1,024 UTF-8 bytes.')
    const encoded = encodeURIComponent(text).replace(
      /[!'()*]/g,
      (c) => '%' + c.charCodeAt(0).toString(16).toUpperCase(),
    )
    return 'text/' + state + '/' + target + '/' + encoded
  }

  async function send(path, checking) {
    panel.inert = true
    result.textContent = checking ? 'Checking the receipt…' : 'Waiting for the Mac…'
    try {
      const response = await fetch(base.href + path, {
        method: 'GET',
        mode: 'same-origin',
        credentials: 'omit',
        cache: 'no-store',
        referrerPolicy: 'no-referrer',
        redirect: 'error',
      })
      if (!response.ok) {
        result.textContent =
          response.status === 414
            ? 'Action URL too long. Use shorter text.'
            : checking
              ? 'No receipt available. Inspect the Playground before retrying.'
              : 'Action unavailable. Check the receipt and refresh the Playground.'
        return
      }
      const answer = await response.json()
      result.textContent =
        answer.status === 'verified' && valid(answer.state)
          ? (checking ? 'Receipt verified' : 'Verified on device') + ' · STATE ' + answer.state
          : answer.status === 'denied'
            ? 'Action denied. Refresh the Playground and check access.'
            : 'Not verified. Inspect the Playground before doing anything else.'
    } catch {
      result.textContent = 'Not verified. Check the receipt and inspect the Playground before retrying.'
    } finally {
      panel.inert = false
    }
  }

  run(panel.querySelector('#apply-action'), async () => {
    const action = program()
    // A changed target, text or observed state starts another action. An identical retry reuses every byte.
    if (!attempts.has(action)) {
      const nonce = btoa(String.fromCharCode(...crypto.getRandomValues(new Uint8Array(12))))
        .replaceAll('+', '-')
        .replaceAll('/', '_')
      attempts.set(action, nonce)
    }
    current = attempts.get(action)
    receipt.hidden = false
    await send('/n/' + current + '/b/playground/' + action, false)
  })
  run(receipt, async () => {
    if (current) await send('/receipt/' + current, true)
  })
}
