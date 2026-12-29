'use strict'

registerStrings({
  'Grid view': ['Symbolansicht', 'ग्रिड दृश्य', 'Tampilan kisi', 'Visualização em grade'],
  'List view': ['Listenansicht', 'सूची दृश्य', 'Tampilan daftar', 'Visualização em lista'],
  'File view': ['Dateiansicht', 'फ़ाइल दृश्य', 'Tampilan file', 'Visualização de arquivos'],
})

const browserViews = { files: 'grid', uploads: 'grid', compact: 'list' }
let browserSequence = 0

// One shared set of illustrations per collection, even for thousands of files.
// Each instance owns a namespace so project copies and originals can coexist.
function fileSymbols(ns) {
  return `<svg class="file-symbols" width="0" height="0" aria-hidden="true" focusable="false"><defs>
    <linearGradient id="${ns}-cover" x2="0" y2="100%">
      <stop stop-color="#93e0ff"/><stop offset="1" stop-color="#44adf2"/>
    </linearGradient>
    <linearGradient id="${ns}-paper" x2="20%" y2="100%">
      <stop stop-color="#fff"/><stop offset="1" stop-color="#f6f7fa"/>
    </linearGradient>
    <g id="${ns}-folder">
      <path d="M5 26q0-6 7-6h22q4 0 7 3l5 5h42q7 0 7 7v43q0 7-7 7H12q-7 0-7-7Z" fill="#148bd3" stroke="#1b89ca"/>
      <path d="M6 26q0-5 7-5h21q3 0 6 3H9Z" fill="#58c9ff"/>
      <rect x="8" y="33" width="84" height="39" rx="4" fill="#a2e3ff"/>
      <rect x="9" y="35" width="82" height="39" rx="3" fill="#eefaff"/>
      <rect x="5" y="38" width="90" height="47" rx="6" fill="url(#${ns}-cover)" stroke="#47b1ec"/>
      <path d="M7 41q1-2 5-2h76q4 0 5 2" stroke="#c6f5ff" stroke-width="1.5"/>
      <path d="M10 83h79" stroke="#369ee2" stroke-linecap="round"/>
    </g>
    <g id="${ns}-document">
      <path d="M24 7h39l17 17v64q0 5-5 5H24q-5 0-5-5V12q0-5 5-5Z" fill="url(#${ns}-paper)" stroke="#c1c6ce"/>
      <path d="M63 8v14q0 4 4 4h12" fill="#cdd3db"/>
      <path d="M63 8v12q0 4 4 4h12Z" fill="#e1e6ed" stroke="#bdc4cf" stroke-width=".8"/>
    </g>
    <g id="${ns}-text">
      <path d="M28 21h23" stroke="currentColor" stroke-width="4"/>
      <path d="M28 32h42m-42 6h42m-42 6h29m-29 11h42m-42 6h37m-37 18h42m-42 6h37" stroke="#bdc4ce" stroke-width="2"/>
    </g>
    <g id="${ns}-sheet">
      <rect x="27" y="19" width="26" height="4" rx="1" fill="currentColor"/>
      <rect x="27" y="30" width="45" height="6" fill="currentColor"/>
      <path d="M27 44h45m-45 11h45" stroke="#d7f0e2" stroke-width="6"/>
      <path d="M27 36h45v22H27ZM27 41h45m-45 6h45m-45 5h45M40 36v22m15-22v22" stroke="#a2b9ae"/>
      <path d="M49 73h5v12h-5Zm8-6h5v18h-5Zm8-4h5v22h-5Z" fill="currentColor"/>
    </g>
    <g id="${ns}-image">
      <rect x="26" y="31" width="47" height="34" rx="2" fill="#a6d9fc"/>
      <circle cx="60" cy="40" r="5" fill="#ffefbd"/>
      <path d="m26 55 15-15 17 18 15-12v19H26Z" fill="#6390c4"/>
      <path d="m26 61 12-10 15 7 7-7 13 8v6H26Z" fill="#41796d"/>
    </g>
    <g id="${ns}-slides">
      <rect x="26" y="31" width="47" height="32" rx="2" fill="currentColor"/>
      <path d="M42 38a9 9 0 1 0 9 9h-9Z" fill="#fff"/><path d="M44 36v9h9a9 9 0 0 0-9-9" fill="#ffe1a3"/>
      <path d="M56 42h12m-12 5h12m-12 5h9" stroke="#fff4e3" stroke-width="2"/>
    </g>
    <g id="${ns}-archive">
      <path d="M49 9v43" stroke="#d1d2d6" stroke-width="11"/>
      <path d="M46 9v42m6-39v39" stroke="#838997" stroke-width="6" stroke-dasharray="3"/>
      <rect x="42" y="48" width="14" height="13" rx="4" fill="#5c636f"/>
      <rect x="46" y="53" width="6" height="11" rx="3" fill="none" stroke="#b4bbc6" stroke-width="3"/>
    </g>
    <g id="${ns}-code" stroke="currentColor" stroke-width="3.5" stroke-linecap="round" stroke-linejoin="round">
      <path d="m38 37-9 9 9 9m23-18 9 9-9 9M54 33l-9 26"/>
    </g>
    <g id="${ns}-play">
      <circle cx="49" cy="46" r="16" fill="currentColor"/>
      <path d="m45 38 13 8-13 8Z" fill="#fff"/>
    </g>
  </defs></svg>`
}

function fileFormat(ext) {
  if (/^(CSV|TSV|XLSX?|ODS|NUMBERS)$/.test(ext)) return ['sheet', '#168560']
  if (/^(PPTX?|ODP|KEY)$/.test(ext)) return ['slides', '#e57026']
  if (/^(JPE?G|PNG|HEIC|GIF|AVIF|WEBP|BMP|TIFF?|SVG)$/.test(ext)) return ['image', '#486bbd']
  if (/^(ZIP|RAR|7Z|GZ|TAR|XZ|BZ2)$/.test(ext)) return ['archive', '#956a43']
  if (/^(JSON|HTML?|CSS|PY|[JT]SX?|YAML|YML|SH|RS|XML|SQL)$/.test(ext)) return ['code', '#775bca']
  if (/^(MP[34]|MOV|M4[AV]|WEBM|AVI|WAV|OGG|FLAC)$/.test(ext)) return ['play', '#7852bd']
  if (/^(DOCX?|PAGES|ODT|RTF)$/.test(ext)) return ['text', '#2273cb']
  return ['text', ext === 'PDF' ? '#dc4641' : '#69798e']
}

// Only local metadata is available. These are type icons, never previews.
function fileGlyph(ns, name) {
  const ext = name.match(/\.([a-z0-9]{1,7})$/i)?.[1].toUpperCase()
  const [type, color] = fileFormat(ext)
  const nested = name.includes('/')
  const badge =
    ext && ext.length <= 5
      ? `<rect x="10" y="67" width="37" height="16" rx="3" fill="${color}"/>
    <text x="28.5" y="78.6" font-family="Inter,sans-serif" font-weight="700" font-size="${ext.length < 5 ? 10 : 8}" text-anchor="middle" fill="white">${ext}</text>`
      : ''
  return `<svg class="file-glyph" viewBox="0 0 100 100" fill="none" aria-hidden="true" focusable="false">
    ${nested ? `<use href="#${ns}-folder"/>` : ''}
    <g color="${color}"${nested ? ' transform="translate(48 38) scale(.61)"' : ''}>
      <use href="#${ns}-document"/><use href="#${ns}-${type}"/>${badge}
    </g>
  </svg>`
}

function fileBrowser(key, compact = false) {
  if (key === 'memory') return memoryLibrary()
  const rows = items(key)
  const copies = key === 'uploads'
  const mode = compact ? 'compact' : key
  const view = browserViews[mode]
  const ns = 'fb-file-' + ++browserSequence
  const add =
    button(copies ? 'import-files' : 'pick-files', copies ? 'Add files' : 'Files', 'plus') +
    button(copies ? 'import-folder' : 'pick-folder', 'Folders', 'files')
  const toggle = rows.length
    ? `<button data-do="toggle-all" data-kind="${key}" class="text-btn">${formText(selected[key].size === rows.length ? 'Clear selection' : 'Select all')}</button>`
    : ''
  function viewButton(choice, label, art) {
    return `<button type="button" aria-label="${formText(label)}" title="${formText(label)}" data-file-view="${choice}" aria-pressed="${choice === view}"><svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.35" aria-hidden="true">${art}</svg></button>`
  }
  const controls = `<div class="file-views" role="group" aria-label="${formText('File view')}">
    ${viewButton('grid', 'Grid view', '<rect x="1.5" y="1.5" width="5" height="5" rx="1.1"/><rect x="9.5" y="1.5" width="5" height="5" rx="1.1"/><rect x="1.5" y="9.5" width="5" height="5" rx="1.1"/><rect x="9.5" y="9.5" width="5" height="5" rx="1.1"/>')}
    ${viewButton('list', 'List view', '<path d="M5 3h9M5 8h9M5 13h9M1.5 3h.5m-.5 5h.5m-.5 5h.5" stroke-linecap="round"/>')}
    </div>`
  const cards = rows
    .map((item) => {
      const name = escapeText(item.name)
      const warning = item.size > 12582912 ? ` · ${formText('Over 12 MiB, download unavailable')}` : ''
      return `<div class="line file-entry" data-kind="${key}">
      <label class="choice" title="${name}"><input type="checkbox" data-kind="${key}" data-item="${escapeText(item.id)}" ${selected[key].has(item.id) ? 'checked' : ''}>
      ${fileGlyph(ns, item.name)}<b dir="auto">${name.replaceAll('/', '/<wbr>')}</b><small>${size(item.size)}${warning}</small></label>
      ${smallButton('remove', copies ? 'Delete' : 'Remove from selection', copies ? 'remove' : 'x', item.id)}</div>`
    })
    .join('')
  return `<section class="file-browser" data-view="${view}" data-browser="${mode}">
    <div class="footline"><div class="inline">${add}</div><div class="inline">${toggle}${controls}</div></div>
    ${cards ? `${fileSymbols(ns)}<div class="list">${cards}</div>` : compact ? '' : `<div class="empty">${icon(key, 28)}<strong>${formText('Nothing here yet')}</strong></div>`}
    </section>`
}

const fileAnchors = new WeakMap()
document.addEventListener('click', (event) => {
  const panel = event.target.closest('.file-browser')
  if (!panel || working || data.session || dialog.open || coachOpen()) return
  const mode = event.target.closest('button[data-file-view]')
  if (mode) {
    panel.dataset.view = browserViews[panel.dataset.browser] = mode.dataset.fileView
    for (const option of panel.querySelectorAll('button[data-file-view]'))
      option.setAttribute('aria-pressed', String(option === mode))
    return
  }
  const target = event.target
  if (!target.matches('input[type=checkbox][data-item]')) return
  const anchor = fileAnchors.get(panel)
  fileAnchors.set(panel, target)
  if (!event.shiftKey || !anchor || !panel.contains(anchor)) return
  const boxes = Array.from(panel.querySelectorAll('input[type=checkbox][data-item]'))
  const from = boxes.indexOf(anchor)
  const to = boxes.indexOf(target)
  const set = selected[target.dataset.kind]
  // Use the anchor's state for the whole interval. The target's regular
  // change event updates the summary once, regardless of the interval size.
  for (let i = Math.min(from, to); i <= Math.max(from, to); i++) {
    const box = boxes[i]
    box.checked = anchor.checked
    if (box.checked) set.add(box.dataset.item)
    else set.delete(box.dataset.item)
  }
})
