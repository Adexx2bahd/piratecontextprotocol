//! Native labels. The webview owns the preference; the desktop process keeps only
//! a snapshot so that the buttons and the access warning always use one language.
use std::sync::Mutex;

pub struct Labels {
    pub code: &'static str,
    pub show: &'static str,
    pub quick_files: &'static str,
    pub quick_folders: &'static str,
    pub stop: &'static str,
    pub quit: &'static str,
    pub pick_files: &'static str,
    pub pick_folders: &'static str,
    pub computer: &'static str,
    read_summary: &'static str,
    write_summary: &'static str,
    pub read: &'static str,
    pub write: &'static str,
    pub cancel: &'static str,
}

impl Labels {
    pub fn computer_message(&self, locations: &str, write: bool) -> String {
        let template = if write {
            self.write_summary
        } else {
            self.read_summary
        };
        // Location names come from the owner. Never translate them.
        template.replace("{locations}", locations)
    }
}

pub const EN: Labels = Labels {
    code: "en",
    show: "Show Freebotter",
    quick_files: "Quick Share Files…",
    quick_folders: "Quick Share Folders…",
    stop: "Stop Sharing",
    quit: "Quit Freebotter",
    pick_files: "Select files to share",
    pick_folders: "Select folders to share",
    computer: "Share this computer?",
    read_summary: "Files in {locations} · Read only · 5 minutes",
    write_summary: "Files in {locations} · Read and write · 5 minutes",
    read: "Share read-only",
    write: "Share with write access",
    cancel: "Cancel",
};

const DE: Labels = Labels {
    code: "de",
    show: "Freebotter anzeigen",
    quick_files: "Dateien schnell freigeben…",
    quick_folders: "Ordner schnell freigeben…",
    stop: "Freigabe beenden",
    quit: "Freebotter beenden",
    pick_files: "Dateien zum Freigeben auswählen",
    pick_folders: "Ordner zum Freigeben auswählen",
    computer: "Diesen Computer freigeben?",
    read_summary: "Dateien in {locations} · Nur lesen · 5 Minuten",
    write_summary: "Dateien in {locations} · Lesen und schreiben · 5 Minuten",
    read: "Nur zum Lesen freigeben",
    write: "Mit Schreibzugriff freigeben",
    cancel: "Abbrechen",
};

const HI: Labels = Labels {
    code: "hi",
    show: "Freebotter दिखाएँ",
    quick_files: "फ़ाइलें तुरंत साझा करें…",
    quick_folders: "फ़ोल्डर तुरंत साझा करें…",
    stop: "साझा करना बंद करें",
    quit: "Freebotter बंद करें",
    pick_files: "साझा करने के लिए फ़ाइलें चुनें",
    pick_folders: "साझा करने के लिए फ़ोल्डर चुनें",
    computer: "यह कंप्यूटर साझा करें?",
    read_summary: "{locations} में फ़ाइलें · सिर्फ़ पढ़ने की अनुमति · 5 मिनट",
    write_summary: "{locations} में फ़ाइलें · पढ़ने और लिखने की अनुमति · 5 मिनट",
    read: "सिर्फ़ पढ़ने के लिए साझा करें",
    write: "लिखने की अनुमति के साथ साझा करें",
    cancel: "रद्द करें",
};

const ID: Labels = Labels {
    code: "id",
    show: "Tampilkan Freebotter",
    quick_files: "Bagikan file dengan cepat…",
    quick_folders: "Bagikan folder dengan cepat…",
    stop: "Berhenti berbagi",
    quit: "Keluar dari Freebotter",
    pick_files: "Pilih file untuk dibagikan",
    pick_folders: "Pilih folder untuk dibagikan",
    computer: "Bagikan komputer ini?",
    read_summary: "File di {locations} · Hanya baca · 5 menit",
    write_summary: "File di {locations} · Baca dan tulis · 5 menit",
    read: "Bagikan hanya untuk dibaca",
    write: "Bagikan dengan akses tulis",
    cancel: "Batal",
};

const PT_BR: Labels = Labels {
    code: "pt-BR",
    show: "Mostrar Freebotter",
    quick_files: "Compartilhar arquivos rapidamente…",
    quick_folders: "Compartilhar pastas rapidamente…",
    stop: "Parar de compartilhar",
    quit: "Sair do Freebotter",
    pick_files: "Selecionar arquivos para compartilhar",
    pick_folders: "Selecionar pastas para compartilhar",
    computer: "Compartilhar este computador?",
    read_summary: "Arquivos em {locations} · Somente leitura · 5 minutos",
    write_summary: "Arquivos em {locations} · Leitura e escrita · 5 minutos",
    read: "Compartilhar somente para leitura",
    write: "Compartilhar com permissão de escrita",
    cancel: "Cancelar",
};

fn system_tag(value: Option<String>) -> String {
    // sys-locale provides language preferences, not the region used for dates.
    // On Linux the source may be an arbitrary environment variable.
    value
        .filter(|s| {
            let mut parts = s.split('-');
            let lang = parts.next().unwrap_or_default();
            (2..=3).contains(&lang.len())
                && lang.bytes().all(|b| b.is_ascii_alphabetic())
                && s.len() <= 64
                && parts.all(|part| {
                    (1..=8).contains(&part.len()) && part.bytes().all(|b| b.is_ascii_alphanumeric())
                })
        })
        .unwrap_or_else(|| "en".into())
}

pub fn system_locale() -> String {
    system_tag(sys_locale::get_locale())
}

fn supported(code: &str) -> Option<&'static Labels> {
    match code {
        "de" => Some(&DE),
        "hi" => Some(&HI),
        "id" => Some(&ID),
        "pt-BR" => Some(&PT_BR),
        "en" => Some(&EN),
        _ => None,
    }
}

fn initial_labels(tag: &str) -> &'static Labels {
    let language = tag
        .split('-')
        .next()
        .unwrap_or_default()
        .to_ascii_lowercase();
    match language.as_str() {
        "in" => &ID,
        "pt" => &PT_BR,
        code => supported(code).unwrap_or(&EN),
    }
}

pub struct UiLanguage(Mutex<&'static Labels>);

impl Default for UiLanguage {
    fn default() -> Self {
        Self(Mutex::new(initial_labels(&system_locale())))
    }
}

impl UiLanguage {
    pub fn get(&self) -> &'static Labels {
        *self.0.lock().unwrap_or_else(|e| e.into_inner())
    }

    pub fn set(&self, code: &str) -> Result<&'static Labels, &'static str> {
        let labels = supported(code).ok_or("Unsupported interface language.")?;
        *self.0.lock().unwrap_or_else(|e| e.into_inner()) = labels;
        Ok(labels)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn primary_language_is_independent_of_region() {
        for (locale, expected) in [
            ("de-AT", "de"),
            ("DE-ch", "de"),
            ("hi-Deva-IN", "hi"),
            ("en-IN", "en"),
            ("id-ID", "id"),
            ("in-ID", "id"),
            ("pt", "pt-BR"),
            ("pt-BR", "pt-BR"),
            ("PT-pt", "pt-BR"),
            ("pt-AO", "pt-BR"),
            ("en-BR", "en"),
            ("ta-IN", "en"),
            ("it", "en"),
            ("C", "en"),
        ] {
            assert_eq!(initial_labels(locale).code, expected);
        }
        assert_eq!(system_tag(None), "en");
        for malformed in ["", "C", "POSIX", "de-", "de\n", "en/X", "id\0-ID"] {
            assert_eq!(system_tag(Some(malformed.into())), "en");
        }
        for locale in ["hi-Deva-IN", "de-CH", "id-ID", "pt-BR", "pt-PT", "ja-JP"] {
            assert_eq!(system_tag(Some(locale.into())), locale);
        }
    }

    #[test]
    fn only_known_languages_can_relabel_native_controls() {
        let state = UiLanguage::default();
        let location = "My Home – विशाखापट्टनम / 戸";
        for code in ["de", "hi", "id", "pt-BR", "en"] {
            let labels = state.set(code).unwrap();
            assert_eq!(state.get().code, code);
            assert_ne!(labels.quick_files, labels.quick_folders);
            assert_ne!(labels.read, labels.write);
            assert_ne!(labels.cancel, labels.write);
            assert_ne!(labels.cancel, labels.read);
            let read = labels.computer_message(location, false);
            let write = labels.computer_message(location, true);
            assert_ne!(read, write);
            for text in [read, write] {
                assert!(text.contains(location) && text.contains('5'));
            }
            for invalid in [
                "", "en-GB", "in", "auto", "hi\0", "fr", "pt", "pt-PT", "pt-br",
            ] {
                assert!(state.set(invalid).is_err());
                assert_eq!(state.get().code, code);
            }
        }
    }
}
