'use strict'
// Only application-owned strings are keys. Data is interpolated after the lookup.
const translations = new Map()
const languages = {
  en: 'English',
  de: 'Deutsch',
  hi: 'हिन्दी',
  id: 'Bahasa Indonesia',
  'pt-BR': 'Português (Brasil)',
}
const localeKeys = Object.keys(languages)
function registerStrings(strings) {
  for (const [key, variants] of Object.entries(strings)) translations.set(key, variants)
}
let systemLanguage = 'en'
let languageChoice = 'auto'
function languageFor(value) {
  const base = String(value || '')
    .trim()
    .toLowerCase()
    .split(/[-_.:@]/)[0]
  if (base === 'in') return 'id'
  if (base === 'pt') return 'pt-BR'
  return localeKeys.includes(base) ? base : 'en'
}
function uiLocale() {
  return languageChoice === 'auto' ? systemLanguage : languageChoice
}
const dateFormats = new Map()
function localDate(value, withTime = false) {
  const date = new Date(value)
  if (!Number.isFinite(date.getTime())) return value
  const key = uiLocale() + withTime
  if (!dateFormats.has(key))
    dateFormats.set(
      key,
      new Intl.DateTimeFormat(uiLocale(), {
        dateStyle: 'medium',
        ...(withTime ? { timeStyle: 'short' } : {}),
      }),
    )
  return dateFormats.get(key).format(date)
}
function t(key, values) {
  const localized = translations.get(key)?.[localeKeys.indexOf(uiLocale()) - 1] ?? key
  if (!values) return localized
  return localized.replace(/\{(\w+)\}/g, (token, k) => (Object.hasOwn(values, k) ? String(values[k]) : token))
}
function uiError(message) {
  return t(message)
}
registerStrings({
  Language: ['Sprache', 'भाषा', 'Bahasa', 'Idioma'],
  'Automatic ({language})': [
    'Automatisch ({language})',
    'स्वचालित ({language})',
    'Otomatis ({language})',
    'Automático ({language})',
  ],
  'Desktop preview': ['Desktop-Vorschau', 'डेस्कटॉप पूर्वावलोकन', 'Pratinjau desktop', 'Prévia do aplicativo'],
  'Simulated · Nothing shared': [
    'Demo · Keine Freigabe',
    'डेमो · कुछ साझा नहीं किया',
    'Simulasi · Tidak dibagikan',
    'Simulação · Nada compartilhado',
  ],
  Workspace: ['Arbeitsbereich', 'कार्यस्थान', 'Ruang kerja', 'Área de trabalho'],
  'Live share': ['Aktive Freigabe', 'लाइव शेयर', 'Berbagi aktif', 'Compartilhamento ativo'],
  Tour: ['Rundgang', 'परिचय', 'Tur', 'Tour'],
  'Preview steps': [
    'Ansichten der Vorschau',
    'पूर्वावलोकन के चरण',
    'Tampilan pratinjau',
    'Telas de demonstração',
  ],
  'Content to share': [
    'Inhalte zum Teilen',
    'साझा करने की सामग्री',
    'Konten untuk dibagikan',
    'Conteúdo para compartilhar',
  ],
  'Starting…': ['Startet…', 'शुरू हो रहा है…', 'Memulai…', 'Iniciando…'],
  'Preparing…': ['Wird vorbereitet…', 'तैयारी हो रही है…', 'Menyiapkan…', 'Preparando…'],
  'About Freebotter beta': [
    'Über die Freebotter-Beta',
    'Freebotter बीटा के बारे में',
    'Tentang Freebotter beta',
    'Sobre o Freebotter beta',
  ],
})
function languageOptions() {
  return ['auto', ...localeKeys]
    .map((code) => {
      const name =
        code === 'auto'
          ? t('Automatic ({language})', { language: languages[systemLanguage] })
          : languages[code]
      return `<option value="${code}" lang="${code === 'auto' ? uiLocale() : code}" ${code === languageChoice ? 'selected' : ''}>${escapeText(name)}</option>`
    })
    .join('')
}
function languageMenu(extra = '') {
  return `<label class="locale-picker">${icon('globe', 16)}<span>${uiLocale().toUpperCase()}</span><select data-locale ${extra} aria-label="${escapeText(t('Language'))}">${languageOptions()}</select></label>`
}
function applyLanguage() {
  document.documentElement.lang = uiLocale()
  for (const el of document.querySelectorAll('[data-text]')) el.textContent = t(el.dataset.text)
  for (const el of document.querySelectorAll('[data-label]')) {
    const label = t(el.dataset.label)
    el.setAttribute('aria-label', label)
    if (el.hasAttribute('title')) el.title = label
  }
  $('#language-slot').innerHTML = languageMenu('id="language"')
}
async function setLanguage(next, save) {
  const valid = localeKeys.includes(next) ? next : 'auto'
  const effective = valid === 'auto' ? systemLanguage : valid
  if (!previewMode) await invoke('set_ui_language', { language: effective })
  languageChoice = valid
  if (save) persist('language', valid)
  applyLanguage()
}
async function initLanguage() {
  let detected = navigator.language
  if (!previewMode) {
    try {
      detected = (await invoke('system_locale')) || detected
    } catch {
      /* The browser language is available on older shells. */
    }
  }
  systemLanguage = languageFor(detected)
  languageChoice = previewMode?.language || stored('language', 'auto')
  if (!localeKeys.includes(languageChoice)) languageChoice = 'auto'
  // The UI can run without tray support.
  try {
    await setLanguage(languageChoice, false)
  } catch {
    applyLanguage()
  }
}
document.addEventListener('change', (e) => {
  if (!e.target.matches('[data-locale]')) return
  const picker = e.target
  if (working) {
    picker.value = languageChoice
    return
  }
  run(async () => {
    const wasChecked = $('#accept-license')?.checked
    const code = $('#answer-code')?.value
    try {
      await setLanguage(picker.value, true)
    } catch (e) {
      picker.value = languageChoice
      throw e
    }
    if (!data) return
    copied = ''
    $('#toast').hidden = true
    render()
    if (wasChecked && $('#accept-license')) {
      $('#accept-license').checked = true
      $('[data-do=acknowledge]').disabled = false
    }
    if (code && $('#answer-code')) $('#answer-code').value = code
    if (coachOpen()) refreshCoach()
    else $('#language').focus({ preventScroll: true })
  })
})
