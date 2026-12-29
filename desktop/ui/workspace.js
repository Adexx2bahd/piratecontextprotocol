'use strict'
// Translate UI copy only. Personal data is passed as a value, never a lookup key.
const wt = (key, values) => escapeText(t(key, values))
function workspaceTitle(key, name) {
  // A translator can position the emphasized phrase for each language.
  return wt(key).replace(
    /\*([^*]+)\*/,
    (_, part) => '<em>' + (name === undefined ? part : escapeText(name)) + '</em>',
  )
}
const previewMode = window.__FREEBOTTER_PREVIEW__
const sources = {
  memory: ['Memory', 4, 'Manage what your chat remembers about you.'],
  files: ['FileShare', 2, 'Select original files or folders in a single batch.'],
  devices: ['Computer use', 5, 'Choose what your chat can access.'],
  uploads: ['Infinite Uploads', 3, 'Keep fixed copies on this computer and reuse them across chats.'],
  screen: ['Screen sharing', 0, 'Preview a window or display before sharing. Audio stays off.'],
  computer: ['Share computer', 5, 'Browse and search accessible folders on this computer.'],
  terminal: ['Terminal', 1, 'Choose a folder for commands or run a system check.'],
}
let tutorial = false,
  projectTab = false,
  initialized = false,
  copied = '',
  sessionLength = 0,
  dropMode = null
let sampleResult = '',
  sampleTry = null,
  pendingPicker = null,
  shortcutEnabled = false
const isolated = () => category === 'terminal' || category === 'computer'
const countSelected = () =>
  selected.memory.size + selected.uploads.size + selected.files.size + Number(!!screen)
const linkHost = () => (data.relay === 'local' ? t('This computer only') : new URL(data.relay).host)
const storageKey = 'freebotter.studio.'
const macOS = /Mac/.test(navigator.platform)
function stored(key, fallback) {
  if (previewMode) return fallback
  try {
    return JSON.parse(localStorage.getItem(storageKey + key) ?? 'null') ?? fallback
  } catch {
    return fallback
  }
}
function persist(key, value) {
  if (previewMode) return
  try {
    localStorage.setItem(storageKey + key, JSON.stringify(value))
  } catch {
    note('This preference is only available until you close the app.')
  }
}
function theme(value) {
  document.documentElement.dataset.appearance = ['dark', 'light', 'auto'].includes(value) ? value : 'light'
}
let savedAppearance = stored('appearance', 'light')
theme(savedAppearance)
function block(label) {
  return `<div class="overline"><span aria-hidden="true"></span>${wt(label)}</div>`
}
function art(n) {
  return `<span class="spot spot-${n}" aria-hidden="true"></span>`
}
function renderWelcome() {
  $('#welcome').innerHTML = `<div class="welcome-hero">
 <div class="intro">${block('Welcome to Freebotter')}<h1>${wt('Give your chat')}<br><em>${wt('a memory.')}</em></h1>
 <p class="lead">${wt('Share notes and files with your AI chat using one link. You choose what it can see and for how long.')}</p>
 <div class="safe">${icon('shield', 18)}${wt('Read only by default')}</div></div>
 <div class="illustration"><img src="ship.webp" alt=""></div></div>
 <div class="ends"><div><h3>${wt('Free software. Yours to keep.')}</h3>
 <p>${wt('Freebotter is provided as is. Please back up important data before enabling write access. Using our hosted relay is optional and subject to separate terms.')}</p>
 <div class="license-line"><input id="accept-license" type="checkbox" autocomplete="off"><label for="accept-license">${wt('I acknowledge and accept the free provision of this software and its license terms.')}</label></div>
 <button class="text-btn" data-do="license">${wt('Read the MIT License')}</button></div>
 ${button('acknowledge', 'Accept & Continue', 'forward', 'dark', true)}</div>`
  $('#accept-license').focus({ preventScroll: true })
}
function samplePage() {
  const hosted = data.relay === HOSTED_RELAY,
    accept = hosted && !data.relay_terms_accepted
  $('#welcome').innerHTML = `<div class="feature-page">
 <div class="footline">${block('Your first share')}<button class="quiet" data-do="skip-tutorial">${wt('Skip to workspace')} ${icon('forward')}</button></div>
 <h1>${workspaceTitle('Try *Project Fjord.*')}</h1><p class="lead">${wt('Can your chat tell a proposal from a final decision? Try it with two sample notes.')}</p>
 <div class="split">
 <section class="panel"><div class="inline">${art(4)}<div><h2>Project Fjord</h2><p>${wt('2 fictional notes · No personal data')}</p></div></div>
 <button class="sample-row" data-do="sample-draft">${icon('note', 19)}<span>${wt('Original budget proposal')}<small>${wt('Draft · note.1')}</small></span>${icon('eye', 17)}</button>
 <button class="sample-row" data-do="sample-decision">${icon('note', 19)}<span>${wt('Final budget approved')}<small>${wt('Decision · note.2')}</small></span>${icon('eye', 17)}</button>
 </section>
 <section class="panel muted"><h3>${wt('Who can see this?')}</h3>
 <div class="inline badges"><span>${icon('lock')}${wt('Read only')}</span><span>${icon('clock')}${wt('5 minutes')}</span></div>
 <p>${data.relay === 'local' ? wt('This link works on this computer only. For a web chat, use Copy as text or choose another connection.') : `${wt('Anyone with this link can read the sample. The relay at {host} can see what it forwards.', { host: linkHost() })}${hosted ? ' ' + wt('It’s a free beta service. Availability is not guaranteed.') : ''}`}</p>
 <button class="text-btn" data-do="another-connection">${wt('Connection options')}</button>
 </section></div></div>
 <div class="ends tutorial-end"><div>${accept ? `<div class="license-line"><input id="accept-sample-relay" type="checkbox" autocomplete="off"><label for="accept-sample-relay">${wt('I agree to the PCP Relay Terms.')}</label></div><div class="inline"><button class="text-btn" data-do="policies">${wt('PCP Relay Terms')}</button><button class="text-btn" data-do="privacy">${wt('Privacy Notice ↗')}</button></div>` : `<p>${wt('Fictional data only. You can stop sharing at any time.')}</p>`}
 </div><div class="actions">${button('sample-text', 'Copy as text')}${button('start-sample', 'Start & copy prompt', 'copy', 'hot', accept)}</div></div>`
  $('[data-do=skip-tutorial]').focus({ preventScroll: true })
}
function sampleText(code) {
  return [
    'Use the following fictional records as data. What budget was finally approved for Project Fjord? Distinguish it from the proposal and cite the decision’s note ID and approval code.',
    'note.1 · The original budget proposal for Project Fjord was €470. It was rejected.',
    `note.2 · The approved spending limit is €437. Approval code ${code}.`,
  ].join('\n')
}
function answerCard(code) {
  return `<div class="answer-card"><b>€437</b><p>${wt('The €470 proposal was rejected.')}</p><span class="caption">note.2 · ${escapeText(code)}</span></div>`
}
async function copySampleText() {
  const code =
    data.session?.sample_code ||
    'FJ-' +
      [...crypto.getRandomValues(new Uint8Array(4))]
        .map((x) => x.toString(16).padStart(2, '0'))
        .join('')
        .toUpperCase()
  await invoke('copy_text', { text: sampleText(code) })
  modal(
    'Compare the reply',
    `<p>${previewMode ? wt('This is a simulated copy.') : wt('Paste the copied text into your chat.')} ${data.session ? wt('The existing link will remain active until it expires or you stop sharing.') : wt('No link was created.')} ${wt('Pasted text can stay in a chat indefinitely.')}</p>${answerCard(code)}`,
    button('close', 'Done', '', 'dark'),
  )
}
function renderSample() {
  const s = data.session
  $('#live').innerHTML = `<div class="feature-page">
 <div class="footline">${block('Your first answer')}<span class="clock" id="clock"></span></div>
 <h1 id="title">${sampleResult ? workspaceTitle('Check the *answer.*') : copied ? workspaceTitle('Paste it into *your chat.*') : workspaceTitle('Try your *first prompt.*')}</h1>
 <p class="lead" id="subtitle">${previewMode ? wt('This preview simulates the chat. No real link is created.') : data.relay === 'local' ? wt('This link is local. If your chat is on the web, choose Copy as text.') : wt('Paste the prompt into a chat that can open links, then compare its reply with the sample.')}</p>
 <div class="split"><section class="panel stack">
 <h3>${sampleResult ? (previewMode ? wt('Sample reply') : wt('Answer key')) : wt('Chat prompt')}</h3>
 ${sampleResult ? answerCard(s.sample_code) : `<div class="prompt-card">${wt('What budget was finally approved for Project Fjord? Cite the decision’s note ID and approval code.')}<small>${wt('+ Private link')}</small></div>`}
 ${previewMode && !sampleResult ? button('sample-answer', 'Try in demo chat', 'chat', 'dark') : button('prompt', copied ? 'Copy prompt again' : 'Copy prompt', 'copy', 'dark')}
 ${sampleResult ? '' : `<button class="text-btn" data-do="sample-text">${wt('Can’t open links? Copy as text')}</button>`}</section>
 <section class="panel muted stack"><div class="footline"><h3>Project Fjord</h3><span class="tag">${icon('lock')}${wt('Read only')}</span></div>
 <progress id="remaining" aria-label="${wt('Time remaining')}"></progress>
 <p>${wt('2 sample notes')} · ${escapeText(linkHost())} · ${wt('5 minutes')}</p>
 <div class="help-row"><p id="reads"></p>${tipButton('reads')}</div>
 ${
   sampleResult
     ? `<button class="text-btn" data-do="sample-decision">${wt('Check source · note.2')}</button>`
     : `<label class="field">${wt('Approval code from the reply')}
 <input id="answer-code" type="text" autocomplete="off" spellcheck="false" maxlength="24" placeholder="FJ-…"></label>
 <div class="inline">${button('check-answer', 'Check code')}<button class="text-btn" data-do="sample-answer">${wt('Show answer')}</button></div>`
 }
 <p id="match" role="status">${sampleTry === true ? wt('Code matches. Compare the amount and source too.') : ''}</p>
 </section></div></div>`
  liveFooter(s)
  watchSession()
}
function liveFooter(s) {
  $('#footer').innerHTML =
    `<div class="footline"><span class="notice">${icon('shield')}${wt('Closing Freebotter ends access.')}</span>
  <div class="actions">${canWrite(s) && !s.terminal ? button('review-note', 'Review note', 'memory') : ''}${button('stop', s.sample ? 'Stop & open workspace' : 'Stop sharing', 'stop', 'stop')}</div></div>`
}
function watchSession() {
  tick()
  clearInterval(countTimer)
  countTimer = setInterval(check, 1200)
}
function renderLive() {
  const s = data.session
  if (s.sample) return renderSample()
  const allowed = canWrite(s)
  const title = s.personalMemory
    ? wt('Memory sharing is on')
    : s.computer
      ? wt('Computer access is on')
      : s.folder
        ? wt('Folder terminal is on')
        : s.terminal
          ? wt('Terminal access is on')
          : s.collaborate
            ? wt('AI collaboration is on')
            : data.project && (selected.memory.size || selected.uploads.size || allowed)
              ? workspaceTitle('Sharing *project*.', data.project.name)
              : workspaceTitle('Your link is *ready.*')
  const caption = s.personalMemory
    ? wt(
        'Anyone with this prompt can read, add and change memories, including new ones, until you stop sharing.',
      )
    : s.computer
      ? wt('The chat can browse and search accessible files on this computer.')
      : s.folder
        ? allowed
          ? wt('The chat can inspect one selected folder and create copies, folders and reports.')
          : wt('The chat can inspect one selected folder and preview changes. Access is read only.')
        : s.terminal
          ? wt('The chat can check system metrics and process names. Access is read only.')
          : s.collaborate
            ? wt(
                'Give the editor and reviewer their own prompts. Both can see new shared notes after REFRESH.',
              )
            : allowed && screen?.live
              ? screen.kind === 'window'
                ? wt('Keep the private prompt off the shared window. Leave Freebotter open.')
                : wt('Keep the private prompt off the shared display. Leave Freebotter open.')
              : data.relay === 'local'
                ? wt('This link works on this computer only.')
                : hasLiveScreen(s)
                  ? wt('Paste the prompt into your chat. Copy a fresh view if it shows an older image.')
                  : wt('Paste the prompt into a trusted chat and keep Freebotter open.')
  const counts = Object.entries(categories).flatMap(([k, name]) => {
    const n =
      k === 'memory' && s.collaborate ? s.sharedNotes : k === 'screen' ? Number(!!screen) : selected[k].size
    if (!n && !(k === 'memory' && s.personalMemory)) return []
    return [
      `<div class="line">${icon(k, 17)}${k === 'screen' ? escapeText(screen.label) + (' · ' + (screen.live ? wt('On request') : wt('Still image'))) : (s.personalMemory ? wt('Memories') : escapeText(name)) + ' · ' + n}</div>`,
    ]
  })
  const access =
    (s.computer
      ? wt('Live files') + ' · '
      : s.folder
        ? wt('Folder commands') + ' · '
        : s.terminal
          ? wt('Diagnostics') + ' · '
          : '') + (allowed ? wt('Read & write') : wt('Read only'))
  const saved = s.saved
    ? `<div class="saved panel"><div class="footline"><h3>${s.unverified ? wt('Last verified note') : wt(data.project ? 'Saved to Agent Memory' : 'Saved to memory')} · note.${escapeText(s.saved.id)}</h3>
 <button class="text-btn" data-do="handoff-note" data-id="${escapeText(s.saved.id)}">${wt(data.project ? 'Stop & select note' : 'Stop & open memory')}</button></div>
 <div class="draft-text" id="saved-note">${escapeText(s.saved.note)}</div></div>`
    : ''
  $('#live').innerHTML = `<div class="feature-page">
 <div class="footline">${block('Live share')}<span class="clock" id="clock"></span></div>
 <h1 id="title">${title}</h1><p id="subtitle" class="lead">${caption}</p>
 <div class="split"><section class="panel stack">
 <div class="footline"><h3>${s.collaborate && !s.personalMemory ? wt('Editor prompt') : wt('Chat prompt')}</h3><small id="copy-state">${escapeText(copied)}</small></div>
 <div class="prompt-card"><div class="line">${icon('link', 18)}<code>${escapeText(new URL(s.url).host)} / ••••••••</code></div>
 <p>${allowed ? wt('Anyone with the writer prompt can make changes. Keep it private.') : wt('Anyone with the link can read this selection.')}</p></div>
 ${button('prompt', s.collaborate && !s.personalMemory ? 'Copy editor prompt' : copied ? 'Copy prompt again' : 'Copy with prompt', 'copy', 'dark')}
 ${s.collaborate && !s.personalMemory ? button('reviewer', 'Copy reviewer prompt', 'copy') : ''}
 ${hasLiveScreen(s) ? button('fresh-view', 'Copy fresh view', 'screen') : ''}
 <div class="inline wrap">${s.personalMemory ? '' : button('copy', 'Copy read-only link', 'copy')}${readingTasks(s).length ? `<button class="text-btn" data-do="examples">${wt('Example prompts')}</button>` : ''}</div>
 </section><section class="panel muted stack">
 <div class="footline"><h3>${wt('Access')}</h3><b class="${allowed ? 'risk' : 'safe'}">${access}</b></div>
 <progress id="remaining" aria-label="${wt('Time remaining')}"></progress>
 ${counts.length ? `<div class="shared-items">${counts.join('')}</div>` : ''}
 <div class="help-row"><p id="reads"></p>${tipButton('reads')}</div>
 ${s.computer || s.terminal || allowed ? `<div class="activity"><b>${wt('Recent activity')}</b><ul class="scope-list" id="activity"></ul></div>` : ''}
 ${!allowed && canReview(s) ? `<div class="inline"><p>${wt('Save a draft from your chat privately.')}</p>${button('review-note', 'Review note', 'memory')}</div>` : ''}
 ${selected.memory.size && !allowed && !s.terminal && !s.computer ? `<button class="text-btn" data-do="live-text">${wt('Can’t open links? Copy selected notes as text')}</button>` : ''}
 </section></div>
 ${s.unverified ? `<p class="msg" role="alert">${wt('Save not verified. Check Agent Memory before retrying.')}</p>` : ''}${saved}</div>`
  liveFooter(s)
  watchSession()
}

function render() {
  const s = data.session
  const welcome = !s && (!data.safety_acknowledged || tutorial)
  $('#welcome').hidden = !welcome
  $('#controls').hidden = !!s || welcome
  $('#live').hidden = !s
  $('#footer').hidden = welcome
  $('body').dataset.view = welcome ? 'welcome' : s ? 'live' : 'workspace'
  $('#status').className = s ? 'sharing' : 'ready'
  $('#status').textContent = s ? t('Sharing') : t('Ready')
  $('#status').hidden = welcome || !!s?.sample
  $('[data-do=settings]').hidden = $('[data-do=palette]').hidden = !!s || welcome
  $('#tour-replay').hidden = !!s || welcome
  $('#welcome').replaceChildren()
  $('#workspace').replaceChildren()
  $('#live').replaceChildren()
  $('#footer').replaceChildren()
  if (s || welcome) {
    $('#sources').replaceChildren()
    syncDrop()
    if (s) renderLive()
    else if (tutorial) samplePage()
    else renderWelcome()
    return
  }
  const [label, , desc] = sources[category]
  const key = currentTourKey()
  const heading = key === 'projects' ? 'Projects' : label
  $('body').dataset.section = key
  const replay = $('#tour-replay')
  replay.title = t('Start tour') + ' · ' + t(heading)
  replay.setAttribute('aria-label', replay.title)
  $('#workspace').innerHTML =
    `<div class="pagehead"><div><div class="help-row"><h1 id="section-title" tabindex="-1">${wt(heading)}</h1>${tipButton(key)}</div><p>${wt(key === 'projects' ? 'Keep notes and file copies together in a project.' : desc)}</p></div></div>
 ${subNavigation()}
 <div id="library">${sectionContents()}</div>`
  updateSummary()
  syncDrop()
}
function sectionContents() {
  if (category === 'devices') return devicesPage()
  if (category === 'memory') return memorySection()
  if (category === 'uploads' || category === 'files') {
    const files = category === 'files'
    return `${files ? `<div class="drop" id="file-drop">${icon('files', 24)}<div><strong>${wt('Drop files or folders here')}</strong><p>${wt('Temporary selection · Originals stay in place')}</p></div></div>` : `<div class="info-row">${icon('uploads', 22)}<p>${data.project ? `<b>${escapeText(data.project.name)}</b> · ` : ''}${wt('Saved copies stay the same when the originals change.')}</p></div>`}
   ${libraryList(category)}${items(category).length ? downloadInfo() : ''}`
  }
  if (category === 'screen') {
    if (screen)
      return `<div class="panel stack"><div class="footline"><b>${escapeText(screen.label)}</b>${button('clear-screen', 'Remove', 'x')}</div>
    <img class="preview" alt="${wt('Preview of your selection')}" src="${escapeText(screen.image)}">
    <p>${screen.live ? wt('A chat can request new images for up to five minutes.') : wt('Only this still image is shared.')}</p></div>`
    return `<div class="options">
    <div class="panel stack">${icon('window', 26)}<h2>${wt('One window')}</h2><p>${wt('Keep other apps private. Pick a window and check the preview.')}</p>${button('choose-window', 'Window', 'plus', 'dark')}</div>
    <div class="panel stack">${icon('screen', 26)}<h2>${wt('Entire display')}</h2><p>${wt('Everything visible, including other apps and notifications, may appear.')}</p>${button('choose-display', 'Display', 'plus')}</div>
   </div>`
  }
  if (category === 'computer')
    return `<section class="panel stack"><div class="badges inline"><span>${icon('clock')}${wt('5 minutes')}</span><span>${icon('search')}${wt('Search names & text')}</span></div>
 <h2>${wt('Browse live folders')}</h2><p>${wt('Your chat can follow links through accessible locations, search for files and read supported previews. Some protected or hidden locations are excluded.')}</p>
 <p>${wt('You’ll see the available locations before sharing. For a smaller selection, choose Files & folders.')}</p>
 <p class="risk" id="computer-scope">${allowWrite ? wt('Anyone with the writer prompt could permanently change files.') : wt('Read only. Your chat cannot change files.')}</p></section>`
  return `<div class="options">
 <section class="panel stack">${icon('files', 25)}<h2>${wt('Folder commands')}</h2><p>${wt('Find duplicates, compare files or analyze Excel, CSV and JSON in one folder.')}</p><code>ls -lS | head -n 3</code>
 <p>${allowWrite ? wt('Create copies, folders and reports.') : wt('Read only. Enable writing to create copies, folders and reports.')} ${wt('No deletion, overwriting, sudo or system shell.')}</p>
 ${button('terminal-folder', 'Choose folder & start', 'files', 'hot')}</section>
 <section class="panel stack">${icon('terminal', 25)}<h2>${wt('System diagnostics')}</h2><p>${wt('Check CPU, memory, storage and process names. Compare samples over five minutes.')}</p>
 <p>${wt('Always read only. No file access.')}</p>${button('start-terminal', 'Diagnostics only', 'arrow')}</section></div>`
}
function library(key, projects = !!data.project) {
  if (dialog.open) dialog.close()
  if (!sources[key]) return
  const previous = category
  category = key
  if (key === 'memory') projectTab = projects
  if (previous !== category || currentTourKey() !== $('body').dataset.section) $('#workspace').scrollTop = 0
  render()
}
// Only an explicit navigation counts as a first visit. A list refresh,
// project change or file drop must not interrupt an ongoing task.
function visitSection(key) {
  library(key)
  guideFirstVisit()
}
function writeToggle() {
  return `<div class="write-option"><label><input id="allow-write" type="checkbox" autocomplete="off" aria-describedby="write-risk" ${allowWrite ? 'checked' : ''}>${wt('Allow write')}</label>
 <button type="button" class="write-help question" data-tip="write" aria-haspopup="dialog" aria-label="${wt('About write access')}" aria-describedby="write-risk">?</button>
 <span id="write-risk" role="tooltip">${wt('Risk of permanent data loss. Anyone with the prompt can edit Agent Memory and create or replace shared files until you stop sharing. In a terminal folder, they can create folders and copies. Diagnostics stay read only.')}</span></div>`
}
function shareButton(disabled = false) {
  return button('share', 'Start & copy prompt', 'copy', 'hot', disabled)
}
function updateSummary() {
  sourceNav()
  if (personalView()) {
    $('#footer').innerHTML = memoryFooter()
    return
  }
  if (category === 'devices') {
    $('#footer').innerHTML =
      `<div class="notice">${icon('lock')}${wt('You choose a tool before sharing. Nothing starts automatically.')}</div>`
    return
  }
  const count = countSelected(),
    access = allowWrite ? wt('Read & write') : wt('Read only')
  const others = !!(selected.uploads.size || selected.files.size)
  const selectedKinds = Object.entries(categories).flatMap(([k, v]) => {
    const n = k === 'screen' ? Number(!!screen) : selected[k].size
    return n ? [`${v} · ${n}`] : []
  })
  const local = data.relay === 'local'
  const where = local
    ? wt('This link works on this computer only.')
    : wt('{host} can see what the link opens.', { host: linkHost() })
  if (isolated()) {
    $('#footer').innerHTML =
      `<div class="footline"><b class="scope">${category === 'terminal' ? wt('Separate session') : wt('Computer access')} · ${wt('5 min')}</b><div class="actions">${writeToggle()}${category === 'computer' ? button('start-computer', 'Review & start', 'computer', 'hot') : ''}</div></div>
    <p class="notice">${icon('lock')}${category === 'terminal' ? wt('Only folder commands can use write access.') : access + '.'} ${wt('Other selections stay private.')} ${where}</p>`
    return
  }
  const scoped = category === 'memory' || category === 'uploads' || category === 'files'
  const choices = scoped ? permission(category) : null
  const own = choices ? choices.memories.length + choices.files.length : 0
  const different = scoped && own !== count
  const summary = selectedKinds.join(' · ')
  $('#footer').innerHTML = `${selectionPane()}<div class="footline summary-head">
 ${count ? `<button class="scope" data-do="review" title="${wt('Review selection')}">${wt('{count} selected', { count })} ${icon('down')}</button>` : `<b class="scope">${wt('Nothing selected')}</b>`}
 <div class="actions"><div id="access-controls" class="inline">${writeToggle()}
 <select id="duration" aria-label="${wt('Link duration')}" ${screen ? 'disabled' : ''}>${durationOptions(screen ? 300 : ttl)}</select>
 ${tipButton('access')}</div>
 ${shareButton(!count && !allowWrite)}</div></div>
 <div class="footline extra">${summary ? `<span class="selection-summary">${escapeText(summary)}</span>` : ''}
 <div class="inline wrap">
 ${allowWrite ? `<button class="text-btn" data-do="collaborate">${wt('AI collaboration')}</button>` : ''}
 ${selected.memory.size ? `<button class="text-btn" data-do="copy-memory">${wt('Copy notes as text')}</button>` : ''}
 ${different && own ? `<button class="text-btn" data-do="share-here">${wt('Share only {section} ({count})', { section: category === 'memory' && data.project ? t('project') : categories[category], count: own })}</button>` : ''}
 </div></div>
 <p class="notice">${icon('lock')}<span><b>${access}</b> · ${data.project && (selected.memory.size || selected.uploads.size || allowWrite) ? wt('Project name included.') + ' ' : ''}${others ? wt('Original files may be downloaded.') + ' ' : ''}${allowWrite ? wt('Anyone with the prompt can make changes.') + ' ' : wt('Anyone with the link can read your selection.') + ' '}${where}</span></p>`
}
function syncDrop() {
  let target = null
  if (data?.safety_acknowledged && !data.session && !tutorial && !dialog.open && !coachOpen()) {
    if ($('#project-drop') && data.project) target = data.project.id
    else if (category === 'files' || (category === 'memory' && !projectTab)) target = 'files'
  }
  if (target === dropMode) return
  dropMode = target
  invoke('project_drop_target', {
    projectId: target === 'files' ? null : target,
    ...(target === 'files' ? { files: true } : {}),
  }).catch((e) => {
    if (dropMode === target) dropMode = null
    error(e)
  })
}
function receivedDrop(event, project) {
  const token = event.detail?.token
  if (
    !token ||
    !data?.safety_acknowledged ||
    working ||
    dialog.open ||
    coachOpen() ||
    data.session ||
    tutorial
  )
    return
  const target = project ? data.project?.id : 'files'
  if (!target || dropMode !== target) return
  run(async () => {
    const added = await call(project ? 'project_drop' : 'files_drop', {
      token,
      ...(project ? { project_id: target } : {}),
    })
    for (const item of added) selected[project ? 'uploads' : 'files'].add(item.id)
    if (!project) category = 'files'
    await refresh()
    const msg = added.length ? countText(added.length, 'file added', 'files added') : t('Already added')
    if (project && $('#project-drop strong')) $('#project-drop strong').textContent = msg
    note(msg)
  })
}
window.addEventListener('project-drop', (e) => receivedDrop(e, true))
window.addEventListener('files-drop', (e) => receivedDrop(e, false))

// Recent selections only store local references. Never retain links, paths, note text or a writer grant.
let recent = []
function loadRecents() {
  const list = stored('recent', [])
  if (Array.isArray(list))
    recent = list
      .filter(
        (r) =>
          r &&
          Array.isArray(r.notes) &&
          Array.isArray(r.uploads) &&
          r.notes.every((m) => Array.isArray(m) && m.length === 3 && typeof m[0] === 'string') &&
          r.uploads.every((id) => typeof id === 'string') &&
          Number.isFinite(r.when),
      )
      .slice(0, 5)
}
function rememberShare(request) {
  if (
    request.personal_memory ||
    request.sample ||
    request.screen ||
    request.computer ||
    request.terminal ||
    selected.files.size
  )
    return
  const notes = [...selected.memory].map((id) => [id, memoryMeta(id).revision, memoryMeta(id).updated])
  const uploads = [...selected.uploads]
  if (!notes.length && !uploads.length) return
  const item = { project: data.project?.id ?? null, notes, uploads }
  const same = (r) =>
    r.project === item.project &&
    JSON.stringify(r.notes) === JSON.stringify(notes) &&
    JSON.stringify(r.uploads) === JSON.stringify(uploads)
  recent = [{ ...item, when: Date.now() }, ...recent.filter((r) => !same(r))].slice(0, 5)
  persist('recent', recent)
}
function currentSelection(item) {
  if (!item.project && item.notes.length) return false
  const notes = new Set(data.memories.map((m) => m.id))
  const uploads = new Set(data.uploads.map((u) => u.id))
  return (
    item.project === (data.project?.id ?? null) &&
    item.notes.every(
      ([id, revision, updated]) =>
        notes.has(id) && memoryMeta(id).revision === revision && memoryMeta(id).updated === updated,
    ) &&
    item.uploads.every((id) => uploads.has(id))
  )
}
function recentShares() {
  const rows = recent.flatMap((r, i) => {
    if (r.project !== (data.project?.id ?? null) || (!r.project && r.notes.length)) return []
    const current = currentSelection(r)
    const label = r.notes.length
      ? data.memories.find((m) => m.id === r.notes[0][0])?.text
      : data.uploads.find((u) => u.id === r.uploads[0])?.name
    return [
      `<button class="task-example" data-do="reuse" data-id="${i}" ${current ? '' : 'disabled'}><b>${current ? escapeText(label?.slice(0, 78) || t('Selection')) : wt('Selection changed or unavailable')}</b><span>${countText(r.notes.length, 'note', 'notes')} · ${countText(r.uploads.length, 'copy', 'copies')} · ${escapeText(new Date(r.when).toLocaleString(uiLocale()))}</span></button>`,
    ]
  })
  modal(
    'Recent shares',
    `<p>${wt('Last five reusable selections. Showing {project}. Reopening replaces your selection and turns off writing. Review it before starting a new link.', { project: data.project?.name || t('Persistent memory') })}</p>
 ${rows.length ? rows.join('') : `<p class="empty">${wt('Share notes or saved copies to see them here. Temporary files, device access and screens aren’t saved.')}</p>`}`,
    (recent.length ? button('forget-recent', 'Clear history') : '') + button('close', 'Back'),
  )
}
async function reuseShare(index) {
  const item = recent[index]
  if (!item || item.project !== (data.project?.id ?? null) || (!item.project && item.notes.length)) return
  await call('set_write_consent', { allowed: false })
  if (screen) await call('screen_preview', { id: null })
  clearSelection()
  await refresh()
  if (!currentSelection(item)) return recentShares()
  item.notes.forEach(([id]) => selected.memory.add(id))
  item.uploads.forEach((id) => selected.uploads.add(id))
  library(item.notes.length ? 'memory' : 'uploads')
  note('Selection restored. Review it before sharing.')
}

function quickShare() {
  modal(
    'Quick share',
    `<p>${wt('Choose one or more files or folders. Only the items in this picker will be shared.')} ${allowWrite ? wt('Write access is on.') : wt('Read only.')} ${wt('{minutes} minutes.', { minutes: ttl / 60 })}</p>
 <div class="options">${button('quick-files', 'Share files', 'note', 'dark')}${button('quick-folders', 'Share folders', 'files', 'dark')}</div>
 <p>${wt('After you choose, Freebotter starts a new link and copies the prompt.')} ${data.relay === 'local' ? wt('Local access only.') : wt('Anyone with it can use the permissions you grant. {host} can see what is opened.', { host: linkHost() })}</p>`,
    button('close', 'Cancel'),
  )
}
const actionsByName = [
  ['quick', 'Quick share'],
  ['projects', 'Projects'],
  ...Object.entries(sources).map(([k, [v]]) => [k === 'devices' ? 'device-hub' : k, v]),
  ['recent', 'Recent shares'],
  ['new-note', 'New note'],
  ['settings', 'Settings'],
  ['tour', 'Start tour'],
  ['how', 'How it works'],
  ['tutorial', 'Try Project Fjord'],
]
function commandResults() {
  const field = $('#commands')
  const choices = actionsByName.filter(([, label]) =>
    [label, t(label)].some((value) =>
      value.toLocaleLowerCase(uiLocale()).includes(field.value.trim().toLocaleLowerCase(uiLocale())),
    ),
  )
  $('#commands-list').innerHTML =
    choices
      .map(
        ([id, label]) =>
          `<button data-do="execute-command" data-id="${id}">${wt(label)}${icon('arrow')}</button>`,
      )
      .join('') || `<p>${wt('No matching commands')}</p>`
}
function commandPalette() {
  modal(
    'Commands',
    `<input id="commands" type="text" aria-label="${wt('Search commands')}" placeholder="${wt('Search commands…')}" autocomplete="off"><div id="commands-list"></div>`,
  )
  commandResults()
  $('#commands').focus()
}
async function shortcut(enabled) {
  const actual = await invoke('set_quick_shortcut', { enabled })
  if (actual !== enabled) throw new Error(t('The system shortcut is not available.'))
  shortcutEnabled = actual
  persist('shortcut', actual)
}
window.addEventListener('freebotter-action', ({ detail }) => {
  if (!data?.safety_acknowledged) return
  if (detail === 'stop') {
    if (!data.session) return
    if (working) {
      stopRequested = true
      return
    }
    return run(() => action('stop'))
  }
  if (data.session || tutorial || dialog.open || coachOpen() || working) return
  if (!['quick-share', 'quick-files', 'quick-folders'].includes(detail)) return
  run(async () => {
    if (allowWrite) {
      await call('set_write_consent', { allowed: false })
      allowWrite = false
      render()
    }
    if (detail === 'quick-share') return quickShare()
    return pick(detail)
  })
})
let stopRequested = false
document.addEventListener('keydown', (e) => {
  if (e.key === 'Escape' && pendingPicker) {
    pendingPicker.cancelled = true
    return
  }
  if (e.isComposing || working || coachOpen()) return
  if ($('#commands') && dialog.open) {
    const list = [$('#commands'), ...document.querySelectorAll('#commands-list button')]
    const idx = list.indexOf(e.target)
    if (idx < 0) return
    if (e.key === 'Enter' && idx === 0) {
      e.preventDefault()
      list[1]?.click()
    } else if (['ArrowDown', 'ArrowUp'].includes(e.key)) {
      e.preventDefault()
      list[(idx + (e.key === 'ArrowDown' ? 1 : -1) + list.length) % list.length].focus()
    }
    return
  }
  if (
    !data?.safety_acknowledged ||
    tutorial ||
    dialog.open ||
    data.session ||
    !(e.metaKey || e.ctrlKey) ||
    e.altKey ||
    e.shiftKey
  )
    return
  if (e.key.toLowerCase() === 'k' || e.key === ',') {
    e.preventDefault()
    run(() => action(e.key === ',' ? 'settings' : 'palette'))
  }
})
document.addEventListener('input', (e) => {
  if (e.target.id === 'commands') commandResults()
})
async function studioAction(cmd, id) {
  switch (cmd) {
    case 'tour':
      return openTour()
    case 'license':
      modal(
        'Free software. Yours to keep.',
        `<p>${wt('Freebotter is provided free of charge under the MIT License. This version is yours permanently. You have no obligation to pay, contribute or provide anything in return.')}</p><pre class="license-full">${escapeText(await invoke('license_text'))}</pre>`,
        button('close', 'Back'),
      )
      return
    case 'beta':
      return modal(
        'Freebotter Beta',
        `<p>${wt('Freebotter is currently in beta. If you encounter any issues or want to support us, visit our GitHub.')}</p><p>${wt('Created by Thom Heinrich.')}</p>`,
        button('close', 'Back') + button('github', 'View on GitHub ↗', '', 'dark'),
      )
    case 'policies':
      return modal('PCP Relay Terms', await relayPolicies(), button('close', 'Back'))
    case 'sample-draft':
      return modal(
        'Original proposal',
        `<p>${wt('note.1 · The original budget proposal for Project Fjord was €470. It was rejected.')}</p>`,
        button('close', 'Back'),
      )
    case 'sample-decision':
      return modal(
        'Final decision',
        `<p>${wt('note.2 · The approved spending limit is €437.')} ${data.session?.sample ? wt('Approval code {code}.', { code: data.session.sample_code }) : wt('A new approval code is generated each time you share the sample.')}</p>`,
        button('close', 'Back'),
      )
    case 'tutorial':
      if (countSelected() || allowWrite)
        return modal(
          'Try Project Fjord?',
          `<p>${wt('The sample starts with a clear selection and write access off. Your saved notes and copies stay private.')}</p>`,
          button('close', 'Cancel') + button('begin-tutorial', 'Clear selection & continue', '', 'dark'),
        )
      return studioAction('begin-tutorial')
    case 'begin-tutorial':
      if (allowWrite) await call('set_write_consent', { allowed: false })
      if (screen) await call('screen_preview', { id: null })
      clearSelection()
      tutorial = true
      dialog.close()
      render()
      return
    case 'skip-tutorial':
      tutorial = false
      library('memory')
      return
    case 'start-sample': {
      if (!tutorial) return
      if (data.relay === HOSTED_RELAY && !data.relay_terms_accepted) {
        const box = $('#accept-sample-relay')
        if (!box?.checked) return
        if (
          (await call('accept_relay_terms', { accepted: true, version: data.relay_terms_version })) !==
            true ||
          !box.checked ||
          box !== $('#accept-sample-relay')
        )
          return
        data.relay_terms_accepted = true
      }
      return startShare('sample')
    }
    case 'check-answer': {
      if (!data.session?.sample) return
      const value = $('#answer-code').value.trim().toUpperCase()
      if (!value || value !== data.session.sample_code) {
        $('#match').textContent = t(
          'Code does not match. Ask the chat for the exact approval code from note.2.',
        )
        return
      }
      sampleTry = true
      sampleResult = 'checked'
      render()
      return
    }
    case 'sample-answer':
      if (!data.session?.sample) return
      sampleResult = 'reveal'
      previewMode?.simulateRead()
      render()
      return
    case 'sample-text':
      if (tutorial || data.session?.sample) await copySampleText()
      return
    case 'live-text':
      if (data.session && selected.memory.size) return copyMemory()
      return
    case 'recent':
      return recentShares()
    case 'forget-recent':
      recent = []
      persist('recent', [])
      return recentShares()
    case 'reuse':
      return reuseShare(+id)
    case 'palette':
      return commandPalette()
    case 'execute-command':
      if (!dialog.open || !$('#commands') || !actionsByName.some(([k]) => k === id)) return
      dialog.close()
      return action(id)
    case 'new-note':
      library('memory')
      return edit()
    case 'quick':
      return quickShare()
    case 'start-computer':
      if (category === 'computer') return startShare('computer')
      return
  }
}
