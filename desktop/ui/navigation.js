'use strict'
// The sidebar groups existing operations. Selecting a section never requests a grant.
registerStrings({
  Memory: ['Gedächtnis', 'मेमोरी', 'Memori', 'Memória'],
  FileShare: ['FileShare', 'FileShare', 'FileShare', 'FileShare'],
  'Computer use': ['Computerzugriff', 'कंप्यूटर का उपयोग', 'Akses komputer', 'Uso do computador'],
  'Choose what your chat can access.': [
    'Wähle, worauf dein Chat zugreifen darf.',
    'चुनें कि चैट किसका उपयोग कर सके।',
    'Pilih apa yang dapat diakses chat Anda.',
    'Escolha o que o chat pode acessar.',
  ],
  'You choose a tool before sharing. Nothing starts automatically.': [
    'Wähle zuerst ein Werkzeug. Die Freigabe startet erst auf deine Anweisung.',
    'पहले कोई साधन चुनें। शेयर करना अपने आप शुरू नहीं होता।',
    'Pilih alat sebelum berbagi. Tidak ada yang dimulai otomatis.',
    'Escolha uma ferramenta antes de compartilhar. Nada é iniciado automaticamente.',
  ],
  'Keep notes and file copies together in a project.': [
    'Bewahre Notizen und Dateikopien gemeinsam in einem Projekt auf.',
    'प्रोजेक्ट में नोट्स और फ़ाइलों की प्रतियाँ साथ रखें।',
    'Simpan catatan dan salinan file dalam satu proyek.',
    'Mantenha notas e cópias de arquivos juntas em um projeto.',
  ],
  'Created via link': ['Per Link erstellt', 'लिंक से बनाया गया', 'Dibuat melalui tautan', 'Criada por link'],
  'Choose notes or files to share.': [
    'Wähle Notizen oder Dateien aus.',
    'शेयर करने के लिए नोट्स या फ़ाइलें चुनें।',
    'Pilih catatan atau file untuk dibagikan.',
    'Selecione notas ou arquivos para compartilhar.',
  ],
  'Find notes like this one': [
    'Ähnliche Notizen finden',
    'ऐसे ही नोट्स खोजें',
    'Cari catatan serupa',
    'Buscar notas semelhantes',
  ],
})
const deviceKeys = ['terminal', 'screen', 'computer']
const sidebarPages = [
  ['memory', 'Memory', 'memory'],
  ['projects', 'Projects', 'files'],
  ['device-hub', 'Computer use', 'computer'],
  ['files', 'FileShare', 'shareBox'],
]
function sourceNav() {
  const page = currentTourKey()
  const active =
    deviceKeys.includes(page) || page === 'devices' ? 'device-hub' : page === 'uploads' ? 'files' : page
  const counts = {
    memory: data.project ? 0 : selected.memory.size,
    projects: data.project ? selected.memory.size + selected.uploads.size : 0,
    'device-hub': Number(!!screen),
    files: selected.files.size + (data.project ? 0 : selected.uploads.size),
  }
  const rail = $('#sources'),
    top = rail.scrollTop
  const links = sidebarPages
    .map(
      ([id, label, glyph]) =>
        `<button data-do="${id}" title="${wt(label)}" aria-label="${wt(label)}" ${id === active ? 'aria-current="page"' : ''}>${icon(glyph, 19)}<span>${wt(label)}</span>${counts[id] ? `<b>${counts[id]}</b>` : ''}</button>`,
    )
    .join('')
  rail.innerHTML = `<span class="caption">${wt('Workspace')}</span><div class="main-links">${links}</div>
    <div class="aux">${button('quick', 'Quick share', 'bolt')}
    <button data-do="recent">${icon('clock')}${wt('Recent shares')}</button>
    <button data-do="how">${icon('compass')}${wt('How it works')}</button></div>`
  rail.scrollTop = top
}
const deviceNames = { terminal: 'Terminal', screen: 'Screen sharing', computer: 'Access' }
function subNavigation() {
  const pages = deviceKeys.includes(category)
    ? deviceKeys
    : ['files', 'uploads'].includes(category)
      ? ['files', 'uploads']
      : null
  if (!pages) return ''
  return `<div class="segments">${pages.map((key) => `<button type="button" data-do="${key}" aria-pressed="${category === key}">${icon(key)}${wt(deviceNames[key] || (key === 'files' ? 'Files & folders' : 'Infinite Uploads'))}</button>`).join('')}</div>`
}
function devicesPage() {
  return `<div class="tools-list">${deviceKeys
    .map(
      (
        key,
      ) => `<button class="tool-open" data-do="${key}" aria-label="${wt(deviceNames[key])}" aria-describedby="tool-${key}">
   <span class="tool-icon ${key}">${icon(key, 26)}</span>
   <span><b>${wt(deviceNames[key])}</b><small id="tool-${key}">${wt(sources[key][2])}</small></span>${icon('arrow')}</button>`,
    )
    .join('')}</div>`
}
function memorySection() {
  if (!projectTab) return memoryLibrary()
  const project = data.project
  const chooser = `<div class="inline projects">
  ${data.projects.length ? `<select id="project-select" aria-label="${wt('Project')}">${project ? '' : `<option selected disabled value="">${wt('Choose a project…')}</option>`}${data.projects.map((p) => `<option value="${escapeText(p.id)}" ${p.id === project?.id ? 'selected' : ''}>${escapeText(p.name)}</option>`).join('')}</select>` : ''}
  ${project ? smallButton('rename-project', 'Rename project', 'edit') : ''}
  ${button('new-project', 'New project', 'plus')}</div>`
  if (!project)
    return (
      chooser +
      `<div class="project-choices">${data.projects.map((p) => `<button data-do="open-project" data-id="${escapeText(p.id)}"><span class="blue-folder"></span><b>${escapeText(p.name)}</b></button>`).join('')}</div>
    <div class="empty">${!data.projects.length ? '<span class="blue-folder"></span>' : ''}<strong>${wt('One space per project')}</strong><p>${wt('Create a project or choose an existing one. Switching clears your selection and turns off write access.')}</p></div>`
    )
  return (
    chooser +
    `<section class="project-group">
    <div class="drop" id="project-drop" data-project="${escapeText(project.id)}" role="status"><span class="blue-folder"></span><div><strong>${wt('Drop files or folders here')}</strong><p>${wt('Keep local copies in {project}.', { project: project.name })}</p></div></div>
    ${libraryList('uploads', true)}${data.uploads.length ? downloadInfo() : ''}</section>
    <section class="project-group project-notes"><h2>${wt('Notes')}</h2>${memoryLibrary()}</section>`
  )
}
function selectionPane() {
  const stack = []
  function miniature(key, label) {
    if (key === 'files' || key === 'uploads') return fileGlyph('fb-inspect', label)
    if (key === 'screen') return icon('screen', 52)
    return '<span class="mini-note"></span>'
  }
  const line = (key, id, label) =>
    `<div class="pick-line" data-kind="${key}">${key === 'files' || key === 'uploads' ? fileGlyph('fb-inspect', label) : icon(key === 'memory' ? 'note' : key)}<span title="${escapeText(label)}">${escapeText(label)}</span>${smallButton('unpick', 'Remove from selection', 'x', id)}</div>`
  const list = []
  for (const key of Object.keys(selected)) {
    if (!selected[key].size) continue
    for (const item of items(key)) {
      if (!selected[key].has(item.id)) continue
      if (stack.length < 3) stack.push(miniature(key, item.name))
      list.push(line(key, item.id, key === 'memory' ? item.text.slice(0, 200) : item.name))
    }
  }
  if (screen) {
    if (stack.length < 3) stack.push(miniature('screen'))
    list.push(line('screen', '', screen.label))
  }
  return `<aside class="inspector">${list.length ? fileSymbols('fb-inspect') : ''}<h2>${wt('Selection')}</h2>${
    list.length
      ? `<div class="pick-list"><div class="pick-stack" aria-hidden="true">${stack.join('')}</div>${list.join('')}</div>`
      : `<div class="no-picks">${icon('shareBox', 33)}<p>${wt('Choose notes or files to share.')}</p></div>`
  }</aside>`
}

registerStrings({
  'Share memory': ['Gedächtnis teilen', 'मेमोरी शेयर करें', 'Bagikan memori', 'Compartilhar memória'],
  'Share all memories?': [
    'Gesamtes Gedächtnis teilen?',
    'सारी मेमोरी शेयर करें?',
    'Bagikan seluruh memori?',
    'Compartilhar toda a memória?',
  ],
  'New memory': ['Neue Erinnerung', 'नई मेमोरी', 'Memori baru', 'Nova memória'],
  'Your first memory': [
    'Deine erste Erinnerung',
    'आपकी पहली मेमोरी',
    'Memori pertama Anda',
    'Sua primeira memória',
  ],
  'Edit memory': ['Erinnerung bearbeiten', 'मेमोरी बदलें', 'Edit memori', 'Editar memória'],
  'Delete memory?': ['Erinnerung löschen?', 'मेमोरी हटाएँ?', 'Hapus memori?', 'Excluir memória?'],
  'Search memories': ['Erinnerungen durchsuchen', 'मेमोरी खोजें', 'Cari memori', 'Buscar memórias'],
  Memories: ['Erinnerungen', 'यादें', 'Memori', 'Memórias'],
  'All memories': ['Alle Erinnerungen', 'सभी यादें', 'Semua memori', 'Todas as memórias'],
  'Related memories': ['Ähnliche Erinnerungen', 'संबंधित यादें', 'Memori terkait', 'Memórias relacionadas'],
  'Pin memory': ['Erinnerung anheften', 'मेमोरी पिन करें', 'Sematkan memori', 'Fixar memória'],
  'Unpin memory': ['Erinnerung lösen', 'मेमोरी अनपिन करें', 'Lepas sematan', 'Desafixar memória'],
  'Archive memory': ['Erinnerung archivieren', 'मेमोरी संग्रहित करें', 'Arsipkan memori', 'Arquivar memória'],
  'Archived memories': [
    'Archivierte Erinnerungen',
    'संग्रहित यादें',
    'Memori yang diarsipkan',
    'Memórias arquivadas',
  ],
  'Find similar memories': [
    'Ähnliche Erinnerungen finden',
    'मिलती-जुलती यादें खोजें',
    'Cari memori serupa',
    'Buscar memórias semelhantes',
  ],
  'Manage what your chat remembers about you.': [
    'Verwalte, was sich dein Chat über dich merkt.',
    'तय करें कि चैट आपके बारे में क्या याद रखे।',
    'Kelola apa yang diingat chat tentang Anda.',
    'Gerencie o que o chat lembra sobre você.',
  ],
  'All active memories': [
    'Alle aktiven Erinnerungen',
    'सभी सक्रिय यादें',
    'Semua memori aktif',
    'Todas as memórias ativas',
  ],
  'Archives, projects, files and screens stay private.': [
    'Archiv, Projekte, Dateien und Bildschirme bleiben privat.',
    'संग्रह, प्रोजेक्ट, फ़ाइलें और स्क्रीन निजी रहेंगी।',
    'Arsip, proyek, file, dan layar tetap privat.',
    'Memórias arquivadas, projetos, arquivos e telas continuam privados.',
  ],
  'Filters only change this view.': [
    'Filter ändern nur diese Ansicht.',
    'फ़िल्टर सिर्फ़ इस स्क्रीन पर लागू होते हैं।',
    'Filter hanya mengubah tampilan ini.',
    'Os filtros só mudam esta visualização.',
  ],
  'Anyone with this prompt can read, add and change memories, including new ones, until you stop sharing.': [
    'Wer diesen Prompt hat, kann bis zum Ende der Freigabe alle Erinnerungen lesen, ergänzen und ändern. Das gilt auch für neue Erinnerungen.',
    'इस प्रॉम्प्ट से कोई भी शेयर करना बंद होने तक नई और पुरानी यादें पढ़, जोड़ और बदल सकता है।',
    'Siapa pun dengan prompt ini dapat membaca, menambah, dan mengubah semua memori, termasuk yang baru, hingga berbagi berakhir.',
    'Qualquer pessoa com este prompt pode ler, adicionar e alterar memórias, inclusive novas, até o fim do compartilhamento.',
  ],
  'Archive memories to exclude them from future shares.': [
    'Archiviere Erinnerungen, um sie von künftigen Freigaben auszuschließen.',
    'आगे शेयर करने से रोकने के लिए यादें संग्रहित करें।',
    'Arsipkan memori agar tidak ikut dibagikan lagi.',
    'Arquive memórias para excluí-las dos próximos compartilhamentos.',
  ],
  'Memory sharing is on': [
    'Dein Gedächtnis ist freigegeben',
    'मेमोरी शेयर हो रही है',
    'Memori sedang dibagikan',
    'Compartilhamento de memória ativo',
  ],
  'Stop & open memory': [
    'Beenden und Gedächtnis öffnen',
    'बंद करके मेमोरी खोलें',
    'Hentikan dan buka memori',
    'Parar e abrir memória',
  ],
  'Memory updated.': [
    'Gedächtnis aktualisiert.',
    'मेमोरी अपडेट हुई।',
    'Memori diperbarui.',
    'Memória atualizada.',
  ],
  'Saved to memory': ['Im Gedächtnis gespeichert', 'मेमोरी में सहेजा', 'Disimpan ke memori', 'Salvo na memória'],
  'Remove this memory and its previous versions from this device?': [
    'Diese Erinnerung und ihre früheren Versionen von diesem Gerät entfernen?',
    'इस डिवाइस से यह मेमोरी और इसके पुराने संस्करण हटाएँ?',
    'Hapus memori ini dan versi sebelumnya dari perangkat ini?',
    'Remover esta memória e suas versões anteriores deste dispositivo?',
  ],
  'Saved locally. Restore a memory to include it in future shares.': [
    'Lokal gespeichert. Stelle eine Erinnerung wieder her, um sie wieder zu teilen.',
    'यहाँ सेव है। आगे शेयर करने के लिए मेमोरी वापस लाएँ।',
    'Disimpan secara lokal. Pulihkan memori agar ikut dibagikan lagi.',
    'Salvas localmente. Restaure uma memória para compartilhá-la novamente.',
  ],
  'Nothing found. Try a different topic or clear the filter.': [
    'Keine Treffer. Versuche ein anderes Thema oder entferne den Filter.',
    'कुछ नहीं मिला। विषय बदलें या फ़िल्टर हटाएँ।',
    'Tidak ada hasil. Coba topik lain atau hapus filter.',
    'Nenhum resultado. Tente outro tema ou remova o filtro.',
  ],
})
const personalView = () => category === 'memory' && !projectTab && !data.project
function memoryScope() {
  return `<div class="memory-scope-all">
 <div class="brain-orb">${icon('memory', 36)}</div>
 <div><h2>${wt('All active memories')} · ${data.memories.length}</h2>
 <p>${wt('Filters only change this view.')} ${wt('Archives, projects, files and screens stay private.')}</p></div></div>`
}
function memoryFooter() {
  const where =
    data.relay === 'local'
      ? wt('This link works on this computer only.')
      : wt('{host} can see what the link opens.', { host: linkHost() })
  return `<aside class="inspector memory-only"><h2>${wt('Memory')}</h2>${memoryScope()}</aside>
 <div class="memory-summary"><div class="scope">${icon('memory', 18)}${wt('All active memories')} · ${data.memories.length}</div>
 <div id="access-controls" class="inline"><b>${wt('Read & write')}</b><select id="duration" aria-label="${wt('Link duration')}">${durationOptions(ttl)}</select>${tipButton('access')}</div>
 ${button('share-memory', 'Share memory', 'shareBox', 'hot')}</div>
 <p class="notice">${icon('lock')}<span>${wt('Write access can cause permanent changes or data loss.')} ${where}</span></p>`
}
function confirmMemory() {
  if (!personalView() || dialog.open) return
  modal(
    'Share all memories?',
    `${memoryScope()}
 <p><b>${wt('Read & write')} · ${wt('{n} min', { n: ttl / 60 })}</b></p>
 <p>${wt('Anyone with this prompt can read, add and change memories, including new ones, until you stop sharing.')}</p>
 <div class="memory-risk"><b>${wt('Changes can cause permanent data loss.')}</b><p>${wt('Changes take effect without another confirmation. Back up important data first. Stopping the share won’t undo changes.')}</p>
 <p>${wt('A chat can mistake a stored instruction for your request. Freebotter cannot tell who asked for a change.')}</p></div>`,
    button('close', 'Cancel') + button('confirm-memory', 'Start & copy prompt', 'copy', 'hot'),
  )
  dialog.querySelector('.dlgfoot [data-do=close]').focus()
}

registerStrings({
  'A chat can mistake a stored instruction for your request. Freebotter cannot tell who asked for a change.':
    [
      'Ein Chat kann gespeicherte Anweisungen mit deinem Auftrag verwechseln. Freebotter kann nicht erkennen, wer eine Änderung veranlasst hat.',
      'कोई चैट सेव किए निर्देश को आपका अनुरोध समझ सकती है। Freebotter यह नहीं जान सकता कि बदलाव किसने माँगा।',
      'Chat dapat mengira arahan tersimpan sebagai permintaan Anda. Freebotter tidak dapat mengenali siapa yang meminta perubahan.',
      'O chat pode confundir instruções salvas com seu pedido. O Freebotter não identifica quem solicitou a mudança.',
    ],
  'Share memory gives your chat read and write access to all active memories. Search and filters do not limit access. Use Projects for individual notes.':
    [
      'Mit „Gedächtnis teilen“ kann dein Chat alle aktiven Erinnerungen lesen und ändern. Suche und Filter begrenzen den Zugriff nicht. Nutze Projekte für einzelne Notizen.',
      'मेमोरी शेयर करने पर चैट सभी सक्रिय यादें पढ़ और बदल सकती है। खोज और फ़िल्टर से पहुँच सीमित नहीं होती। अलग नोट के लिए प्रोजेक्ट चुनें।',
      'Bagikan memori memberi chat akses baca dan tulis ke semua memori aktif. Pencarian dan filter tidak membatasi akses. Gunakan Proyek untuk catatan tertentu.',
      'Compartilhar memória permite ao chat ler e alterar todas as memórias ativas. A busca e os filtros não limitam o acesso. Use Projetos para notas individuais.',
    ],
})
