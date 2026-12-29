// Browser-only demo for the real Desktop UI. Keep this bridge outside the Tauri bundle.
// The preview host injects previewPolicies and this script before loading app.js.
;(() => {
  'use strict'
  if (window.__TAURI__ || window.__TAURI_INTERNALS__) throw new Error('Desktop preview requires a browser.')
  const { license, en, de, version } = window.previewPolicies
  const [route, language, section] = location.hash.slice(1).split('/')
  const initial = ['workspace', 'live', 'welcome'].includes(route) ? route : 'tour'
  const sampleCode = 'FJ-82C61A04'
  const hosted = 'https://pcp.cx'
  const now = () => new Date().toISOString()
  let relay = hosted
  let accepted = initial !== 'welcome'
  let terms = accepted
  let write = false
  let session = null
  let draft = null
  let files = []
  let sequence = 0
  let target = null
  let pendingDrop = null
  let ended = ''

  const identifier = (length = 24) => (++sequence).toString(16).padStart(length, '0')
  const file = (name, size) => ({ id: identifier(), name, size })
  const memory = (id, text, kind, pinned = false) => ({
    id: String(id),
    text,
    kind,
    pinned,
    revision: 1,
    updated: now(),
    versions: [],
    archived: false,
  })
  const workspace = (name, notes = [], uploads = []) => ({
    project: name ? { id: identifier(32), name } : null,
    last: notes.length,
    notes,
    uploads,
  })
  const personal = workspace(
    '',
    [
      memory(3, 'Write reports in British English.', 'preference', true),
      {
        ...memory(2, 'Start project updates with the outcome and end with the next decision.', 'preference'),
        via_link: true,
      },
      memory(1, 'Keep executive summaries to three bullet points.', 'preference'),
    ],
    [file('Report template.docx', 12692), file('Brand guidelines.pdf', 942300)],
  )
  const fjord = workspace(
    'Project Fjord',
    [
      memory(2, 'Final budget approved at €437. Reference ' + sampleCode + '.', 'decision', true),
      memory(1, 'The original €470 budget proposal was rejected.', 'note'),
      memory(4, 'The workshop train arrives in Bergen at 09:14.', 'fact'),
      memory(3, 'Ask the venue for a workshop room key before Friday.', 'next'),
    ],
    [file('Workshop brief.pdf', 2189610), file('Travel expenses.xlsx', 22418)],
  )
  const projects = [
    fjord,
    workspace('Field guide', [
      memory(2, 'Print the field guide on recycled paper.', 'decision'),
      memory(1, 'Review the trail map with the illustrator.', 'next'),
    ]),
  ]
  let active = initial === 'live' ? fjord : personal
  // The guided view mirrors an empty installation. The separate workspace
  // preview supplies fictional content for trying the selection controls.
  if (initial === 'tour' || initial === 'welcome') {
    personal.notes = []
    personal.last = 0
    personal.uploads = []
    projects.length = 0
  }

  function state(brief) {
    const snapshot = {
      safety_acknowledged: accepted,
      relay,
      relay_terms_accepted: terms,
      relay_terms_version: en.split(/\r?\n/)[2].replace(/^Version /, ''),
      session,
      ended,
      project: active.project,
    }
    if (brief) return snapshot
    const rows = active.notes.filter((r) => !r.archived)
    return {
      ...snapshot,
      projects: projects.map((w) => w.project),
      files,
      uploads: active.uploads,
      memories: rows.map(({ id, text }) => ({ id, text })),
      memory_info: Object.fromEntries(
        rows.map(({ id, text, versions, ...info }) => [id, { ...info, history: versions.length > 0 }]),
      ),
      archived_memories: active.notes.filter((r) => r.archived),
    }
  }

  function start(p) {
    if (!accepted || (relay === hosted && !terms)) throw new Error('Review the terms before sharing.')
    if (p.write && !write) throw new Error('Enable write access first.')
    if (p.personal_memory) {
      if (active !== personal || !p.write || Object.keys(p).length !== 3)
        throw new Error('Invalid memory grant.')
      p = { ...p, collaborate: true, memories: personal.notes.filter((n) => !n.archived).map((n) => n.id) }
    }
    if (p.sample && (p.ttl !== 300 || Object.keys(p).length !== 2)) throw new Error('Invalid sample request.')
    const writable = !!p.write && (!p.terminal || !!p.folder)
    const url = 'https://preview.invalid/sample-' + identifier()
    const scope = p.sample
      ? 'sample'
      : p.personal_memory
        ? 'memory'
        : p.collaborate
          ? 'collaboration'
          : p.folder
            ? 'folder'
            : p.terminal
              ? 'diagnostics'
              : p.computer
                ? 'computer'
                : active.project &&
                    (p.memories?.length || writable || active.uploads.some((u) => p.files?.includes(u.id)))
                  ? 'project'
                  : p.screen && !p.files?.length && !p.memories?.length
                    ? p.screen
                    : p.files?.length && !p.memories?.length && !p.screen
                      ? 'files'
                      : 'selection'
    const task = window.previewPolicies.prompts[scope + (writable ? '-editor' : '')]
    session = {
      url,
      prompt: task + '\n\n' + url + (writable ? '-editor' : ''),
      expires: Math.floor(Date.now() / 1000) + p.ttl,
      reads: 0,
      writes: 0,
      activity: [],
      allow_note: false,
      saved: null,
      unverified: false,
      liveScreen: !!p.screen,
      write: writable,
      computer: !!p.computer,
      terminal: !!p.terminal,
      folder: !!p.folder,
      ...(p.collaborate ? { collaborate: true, sharedNotes: p.memories.length } : {}),
      ...(p.personal_memory ? { personalMemory: true } : {}),
      ...(p.sample ? { sample: true, sample_code: sampleCode } : {}),
    }
    draft = target = pendingDrop = null
    write = false
    ended = ''
    return session
  }

  function simulateRead() {
    if (!session || session.expires <= Date.now() / 1000) return
    session.reads++
    session.activity.unshift('Demo request · Shared selection')
  }
  // Only the offline demo shows a copy preview. The native UI and real
  // capabilities are never involved, and copy_text stays a no-op here.
  function showPreview(text) {
    const card = document.querySelector('#live .prompt-card')
    if (!card || !session || session.sample) return
    const copy = text.trim().split('\n')
    if (!copy.pop().startsWith('https://preview.invalid/')) return
    const box = document.getElementById('studio-prompt') || document.createElement('div')
    box.id = 'studio-prompt'
    box.textContent = copy.join('\n').trim() + '\n\n[Freebotter · ' + t('Simulated') + ']'
    if (!box.isConnected) card.append(box)
  }
  new MutationObserver(() => {
    if (session && !document.getElementById('studio-prompt')) showPreview(session.prompt)
  }).observe(document.getElementById('live'), { childList: true })
  if (initial === 'live') {
    start({ memories: ['2', '1'], ttl: 1800 })
    simulateRead()
  }
  window.__FREEBOTTER_PREVIEW__ = {
    initial,
    language,
    section: ['tour', 'workspace'].includes(initial) ? section : null,
    selected: { memory: initial === 'live' ? ['2', '1'] : [], files: [], uploads: [] },
    simulateRead,
  }

  function stop(reason = '') {
    ended = reason
    session = draft = null
    write = false
    return true
  }

  function plainText(value) {
    if (typeof value !== 'string' || !value.trim()) throw new Error('Enter some text first.')
    if (new TextEncoder().encode(value).length > 16384) throw new Error('Choose a shorter note.')
    return value.trim()
  }
  function addMemory(value, kind = 'note', pinned = false) {
    const row = memory(++active.last, plainText(value), kind, pinned)
    active.notes.unshift(row)
    return row.id
  }
  function reviewNote(text) {
    let note = plainText(text).replace(/^```(?:json)?\s+([\s\S]*?)\s*```$/i, '$1')
    if (/^(?:\{|\[|null$)/.test(note)) {
      try {
        const obj = JSON.parse(note)
        if (Object.keys(obj).length !== 1) throw new Error()
        note = plainText(obj.note)
      } catch {
        throw new Error('Use plain text or one JSON object with a note field.')
      }
    }
    return (draft = { note, review_id: identifier() })
  }
  function related(p) {
    const visible = active.notes.filter((n) => !n.archived)
    const source = p.query || visible.find((n) => n.id === p.anchor)?.text || ''
    const terms = new Set(source.toLowerCase().match(/[\p{L}\p{N}]{3,}/gu) || [])
    for (const word of ['the', 'was', 'for', 'and', 'with']) terms.delete(word)
    return visible
      .filter((n) => n.id !== p.anchor)
      .map((n) => {
        const score = [...terms].filter((term) => n.text.toLowerCase().includes(term)).length
        return { id: n.id, snippet: n.text, reason: 'Sample match', score }
      })
      .filter((row) => row.score)
      .sort((a, b) => b.score - a.score)
  }

  // The fake picker and drop handler accept only keys from this fixed list.
  const batches = {
    files: [
      ['Budget breakdown.xlsx', 24839],
      ['Planning notes.md', 1972],
    ],
    folders: [
      ['Field notes/Map.pdf', 1187630],
      ['Field notes/Agenda.txt', 963],
    ],
    drop: [['Sample handout.pdf', 480172]],
  }
  function pick(batch, library) {
    const items = library ? active.uploads : files
    return batches[batch].flatMap(([name, size]) => {
      const existing = items.find((row) => row.name === name)
      if (existing) return library ? [] : [existing]
      const item = file(name, size)
      items.push(item)
      return [item]
    })
  }
  // Suppress the browser's default navigation. Never inspect a dropped file.
  window.addEventListener('dragover', (e) => e.preventDefault())
  window.addEventListener('drop', (e) => {
    e.preventDefault()
    if (!target || session) return
    const detail = { token: identifier(), count: 1 }
    pendingDrop = detail.token
    window.dispatchEvent(new CustomEvent(target + '-drop', { detail }))
  })

  function screenImage(display) {
    const canvas = document.createElement('canvas')
    canvas.width = 900
    canvas.height = 504
    const c = canvas.getContext('2d')
    c.fillStyle = '#d7e2dc'
    c.fillRect(0, 0, 900, 504)
    if (display) {
      c.fillStyle = '#315446'
      c.fillRect(0, 0, 900, 38)
      c.fillStyle = 'white'
      c.font = '17px Inter, sans-serif'
      c.fillText('Freebotter   ·   Sample desktop', 22, 25)
      c.translate(81, 64)
      c.scale(0.82, 0.82)
    }
    c.fillStyle = '#fbf7f0'
    c.fillRect(0, 0, 900, 504)
    c.fillStyle = '#e8e0d4'
    c.fillRect(0, 0, 900, 40)
    c.fillStyle = '#534e46'
    c.font = '16px Inter, sans-serif'
    c.fillText('Sample window   /   Budget.xlsx', 23, 27)
    c.font = 'bold 43px Georgia, serif'
    c.fillStyle = '#231e18'
    c.fillText('Project Fjord', 57, 117)
    c.fillStyle = '#217059'
    c.fillText('€437', 709, 117)
    const costs = [180, 72, 105, 80]
    for (const [i, name] of ['Travel', 'Materials', 'Venue', 'Catering'].entries()) {
      const y = 188 + 78 * i
      c.font = '22px Inter, sans-serif'
      c.fillStyle = '#484239'
      c.fillText(name, 58, y)
      c.fillText('€' + costs[i], 746, y)
      c.fillStyle = '#eee6d9'
      c.fillRect(240, y - 19, 460, 19)
      c.fillStyle = '#e44722'
      c.fillRect(240, y - 19, (460 * costs[i]) / 180, 19)
    }
    return canvas.toDataURL('image/png')
  }

  function desktop(action, p) {
    if (session && session.expires <= Date.now() / 1000) stop('Demo share expired.')
    if (action === 'state') return state(p.brief)
    if (action === 'stop') return stop()
    if (action === 'acknowledge_safety') return (accepted = p.accepted === true)
    if (session) {
      if (!session.sample && !session.terminal && !(session.computer && !session.write)) {
        if (action === 'review_note') return reviewNote(p.draft)
        if (action === 'save_note' && draft && p.review_id === draft.review_id) {
          session.saved = { id: addMemory(draft.note), note: draft.note }
          draft = null
          if (session.write) session.writes++
          if (session.collaborate) session.sharedNotes++
          return session.saved
        }
      }
      throw new Error('Stop the current share first.')
    }
    const row = active.notes.find((n) => n.id === p.id)
    switch (action) {
      case 'accept_relay_terms':
        return (terms = p.accepted === true)
      case 'set_write_consent':
        return (write = p.allowed === true)
      case 'set_relay': {
        if (p.relay === 'local') return (relay = 'local')
        const address = new URL(p.relay)
        if (
          address.protocol !== 'https:' ||
          address.pathname !== '/' ||
          address.username ||
          address.password ||
          address.search ||
          address.hash
        )
          throw new Error('Enter an HTTPS origin without a path.')
        return (relay = address.origin)
      }
      case 'preview':
        return {
          ttl: p.ttl,
          memories: Object.fromEntries(
            active.notes.filter((r) => p.memories?.includes(r.id)).map(({ id, text }) => [id, text]),
          ),
          entries: [...files, ...active.uploads].filter((r) => p.files?.includes(r.id)),
        }
      case 'start':
        return start(p)
      case 'computer_info':
        return { roots: ['Sample home', 'Demo drive'], excluded: ['System files', 'Credentials'] }
      case 'screens':
        return p.kind === 'display'
          ? [{ id: 'display', kind: 'display', label: 'Sample display', live: true }]
          : [{ id: 'window', kind: 'window', label: 'Budget.xlsx · Project Fjord', live: true }]
      case 'screen_preview':
        return p.id
          ? {
              label: p.id === 'window' ? 'Budget.xlsx' : 'Sample display',
              kind: p.id,
              live: true,
              image: screenImage(p.id === 'display'),
            }
          : true
      case 'create_project':
      case 'rename_project':
      case 'select_project': {
        if (action === 'select_project') {
          const chosen = p.id === null ? personal : projects.find((x) => x.project.id === p.id)
          if (!chosen) throw new Error('Choose an available project.')
          active = chosen
        } else {
          const name = plainText(p.name)
          if (name.length > 80 || /[<>/\\:*?"|]/.test(name)) throw new Error('Enter a valid project name.')
          if (
            projects.some((w) => w.project.name.toLowerCase() === name.toLowerCase() && w.project.id !== p.id)
          )
            throw new Error('Choose a different project name.')
          if (action === 'rename_project') {
            active.project.name = name
            return active.project
          }
          active = workspace(name)
          projects.push(active)
        }
        write = false
        files = []
        return active.project
      }
      case 'select_files':
      case 'add_uploads':
        if (!['files', 'folders'].includes(p.paths?.[0])) throw new Error('Choose a sample item.')
        return pick(p.paths[0], action === 'add_uploads')
      case 'project_drop':
      case 'files_drop':
        if (!pendingDrop || p.token !== pendingDrop || action !== target + '_drop')
          throw new Error('Use the sample drop target.')
        pendingDrop = null
        return pick('drop', target === 'project')
      case 'remove_upload':
        active.uploads = active.uploads.filter((x) => x.id !== p.id)
        break
      case 'forget_files':
        files = files.filter((x) => !p.ids.includes(x.id))
        break
      case 'find_memories':
        return related(p)
      case 'add_memory':
        return addMemory(p.text, p.kind, p.pinned)
      case 'remove_memory':
        active.notes = active.notes.filter((x) => x.id !== p.id)
        break
      case 'memory_history':
        return row.versions
      case 'organize_memory':
        Object.assign(row, { pinned: p.pinned, kind: p.kind, archived: p.archived })
        break
      case 'restore_memory':
      case 'update_memory': {
        const next = plainText(
          action === 'update_memory' ? p.text : row.versions.find((v) => v.revision === p.version)?.text,
        )
        const { revision, text, updated } = row
        if (next !== text) {
          row.versions.unshift({ revision, text, updated })
          row.versions.length = Math.min(8, row.versions.length)
          Object.assign(row, { text: next, revision: revision + 1, updated: now() })
        }
        if (action === 'update_memory') Object.assign(row, { kind: p.kind, pinned: p.pinned })
        break
      }
      default:
        throw new Error('This action is unavailable in the preview.')
    }
    return true
  }

  async function invoke(command, args = {}) {
    switch (command) {
      case 'app_version':
        return version || 'Preview'
      case 'license_text':
        return license
      case 'relay_terms':
        return { en, de }
      case 'project_drop_target':
        target = args.files
          ? 'files'
          : args.projectId && args.projectId === active.project?.id
            ? 'project'
            : null
        pendingDrop = null
        return
      case 'pick_files':
        return ['files']
      case 'pick_folders':
        return ['folders']
      case 'pick_folder':
        return 'Workshop'
      case 'set_quick_shortcut':
        if (args.enabled) throw new Error('Global shortcuts are unavailable in the browser preview.')
        return false
      case 'copy_text':
        if (session && args.text) showPreview(args.text)
        return
      case 'open_github':
      case 'open_policy':
        throw new Error('External links are disabled in this preview.')
      case 'desktop':
        return structuredClone(desktop(args.action, args.payload || {}))
      default:
        throw new Error('This feature requires the desktop app.')
    }
  }
  window.__TAURI__ = { core: { invoke } }
})()
