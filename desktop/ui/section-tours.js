'use strict'

// Each step points to an existing control. No picker, preview or share runs during a tour.
function sectionTour(key) {
  const intro = (text) => ['#section-title', tips[key][0], text]
  const share = (text) => ['#footer [data-do=share]', 'Start & copy prompt', text]
  switch (key) {
    case 'projects': {
      const active = !!$('#project-drop')
      const steps = [
        ['#sources [aria-current=page]', tips.projects[0], tips.projects[1]],
        $('#project-select')
          ? [
              '#project-select',
              'Choose a project',
              'Create a project or choose an existing one. Switching clears your selection and turns off write access.',
            ]
          : [
              '#workspace [data-do=new-project]',
              'New project',
              'Give your project a name. You can reopen it in a later chat.',
            ],
        [
          active ? '#project-drop strong' : '#workspace .empty strong',
          'Project files',
          'Drop files into an open project to save local copies. Later changes to the originals won’t update them.',
        ],
      ]
      if (active)
        steps.push(
          share(
            'Check the selected notes and files. Sharing project material also reveals the project name.',
          ),
        )
      return steps
    }
    case 'devices': {
      const examples = {
        terminal: 'Check CPU usage or find the largest files in a folder.',
        screen:
          'Choose the window you need help with. Keep your chat in a separate window so it stays out of view.',
        computer:
          'Your chat can browse accessible folders for five minutes. To limit the selection, use FileShare.',
      }
      return [
        intro(tips.devices[1]),
        ...deviceKeys.map((id) => [`#workspace [data-do=${id}]`, deviceNames[id], examples[id]]),
      ]
    }
    case 'files':
      return [
        intro('Recipients can download the original files, including metadata, up to 12 MiB per file.'),
        [
          '#file-drop strong',
          'Drop files or folders here',
          'Drag several items here or pick them together. Review your selection in grid or list view.',
        ],
        [
          '[data-do=pick-folder]',
          'Folders',
          'A folder may include subfolders. Uncheck private files. Hold Shift while clicking to select a range.',
        ],
        share(
          'Check the total selection, including items from other sections. Start the share and paste the prompt into your chat.',
        ),
      ]
    case 'uploads':
      return [
        intro('Keep fixed copies on this computer and reuse them across chats.'),
        [
          '[data-do=import-files]',
          'Add files',
          'Import files or whole folders. If a project is open, the copies go into that project.',
        ],
        share(
          'Select the copies you need and create a fresh link for each chat. The copies stay in your library after the link expires.',
        ),
      ]
    case 'screen':
      // Replaying the tour must preserve a selection the user has already previewed.
      if (screen)
        return [
          intro(
            screen.live
              ? 'A chat can request new images for up to five minutes.'
              : 'Only this still image is shared.',
          ),
          [
            '[data-do=clear-screen]',
            'Change the source',
            'Remove the current preview to choose a different window or display.',
          ],
          share(
            'Check the preview and any other selected items. Including a screen limits the entire share to five minutes.',
          ),
        ]
      return [
        intro('Preview a window or display before sharing. Audio stays off.'),
        [
          '[data-do=choose-window]',
          'One window',
          'Choose the window you need help with. Keep your chat in a separate window so it stays out of view.',
        ],
        [
          '[data-do=choose-display]',
          'Entire display',
          'Check the preview for notifications and other apps. Anything visible could be shared for up to five minutes.',
        ],
      ]
    case 'computer':
      return [
        intro(
          'Your chat can browse accessible folders for five minutes. To limit the selection, use FileShare.',
        ),
        [
          '#library .badges span:last-child',
          'Search names & text',
          'Ask your chat to find a file by name or look for a phrase in supported documents.',
        ],
        [
          '#allow-write',
          'Allow write',
          'Leave this off for browsing. Turning it on lets the chat change files without asking again.',
        ],
        [
          '[data-do=start-computer]',
          'Review & start',
          'Review the locations in the system dialog. Cancel if you don’t want to share all of them.',
        ],
      ]
    case 'terminal':
      return [
        intro('Choose one of two five-minute sessions. The chat can only run built-in commands.'),
        [
          '[data-do=terminal-folder]',
          'Folder commands',
          'Choose a folder, then ask your chat to find the three largest files in it and its subfolders.',
        ],
        [
          '#allow-write',
          'Allow write',
          'For folder commands, this lets the chat create copies, folders and reports. It cannot delete or overwrite files.',
        ],
        [
          '[data-do=start-terminal]',
          'System diagnostics',
          'Ask your chat to check CPU, memory, storage or process names. Diagnostics are always read only and share no files.',
        ],
      ]
    default:
      return []
  }
}

// German, Hindi, Indonesian and Brazilian Portuguese. Shared titles live in the main UI dictionaries.
registerStrings({
  'Choose individual project notes and file copies to share. Your personal memories stay private.': [
    'Wähle einzelne Projektnotizen und Dateikopien zum Teilen aus. Deine persönlichen Erinnerungen bleiben privat.',
    'प्रोजेक्ट के वे नोट और फ़ाइलों की कॉपियाँ चुनें जिन्हें आप शेयर करना चाहते हैं। आपकी निजी मेमोरी गोपनीय रहती है।',
    'Pilih catatan proyek dan salinan file yang ingin Anda bagikan. Memori pribadi Anda tetap privat.',
    'Escolha quais notas e cópias de arquivos do projeto compartilhar. Suas memórias pessoais ficam em sigilo.',
  ],
  'Choose a project': ['Projekt auswählen', 'प्रोजेक्ट चुनें', 'Pilih proyek', 'Escolha um projeto'],
  'Check CPU usage or find the largest files in a folder.': [
    'Prüfe die CPU-Last oder finde die größten Dateien in einem Ordner.',
    'सीपीयू का उपयोग जाँचें या फ़ोल्डर की सबसे बड़ी फ़ाइलें ढूँढें।',
    'Cek penggunaan CPU atau cari file terbesar dalam satu folder.',
    'Confira o uso da CPU ou encontre os maiores arquivos de uma pasta.',
  ],
  'Give your project a name. You can reopen it in a later chat.': [
    'Gib deinem Projekt einen Namen. Du kannst es für einen späteren Chat wieder öffnen.',
    'अपने प्रोजेक्ट को नाम दें। आप इसे किसी और चैट के लिए फिर से खोल सकते हैं।',
    'Beri nama proyekmu. Kamu bisa membukanya lagi untuk chat berikutnya.',
    'Dê um nome ao projeto. Você pode reabri-lo para outra conversa.',
  ],
  'Project files': ['Projektdateien', 'प्रोजेक्ट की फ़ाइलें', 'File proyek', 'Arquivos do projeto'],
  'Drop files into an open project to save local copies. Later changes to the originals won’t update them.': [
    'Ziehe Dateien ins geöffnete Projekt, um lokale Kopien zu speichern. Änderungen am Original erreichen die Kopien nicht.',
    'स्थानीय कॉपियाँ सहेजने के लिए फ़ाइलें खुले प्रोजेक्ट में खींचें। बाद में मूल फ़ाइलें बदलने से कॉपियाँ नहीं बदलेंगी।',
    'Seret file ke proyek yang terbuka untuk menyimpan salinan lokal. Perubahan pada file asli tidak mengubah salinan.',
    'Arraste arquivos para o projeto aberto para salvar cópias locais. Alterações nos originais não atualizam as cópias.',
  ],
  'Check the selected notes and files. Sharing project material also reveals the project name.': [
    'Prüfe die ausgewählten Notizen und Dateien. Beim Teilen von Projektinhalten wird auch der Projektname sichtbar.',
    'चुने हुए नोट्स और फ़ाइलें जाँचें। प्रोजेक्ट की सामग्री शेयर करने पर उसका नाम भी दिखेगा।',
    'Periksa catatan dan file yang dipilih. Nama proyek juga terlihat saat kamu membagikan isinya.',
    'Confira as notas e os arquivos selecionados. Ao compartilhar conteúdo do projeto, o nome dele também fica visível.',
  ],
  'Choose folder commands, a screen preview or access to local folders. Opening a tool keeps your computer private.':
    [
      'Wähle Ordnerbefehle, Bildschirmvorschau oder Zugriff auf lokale Ordner. Das Öffnen eines Werkzeugs gibt noch nichts frei.',
      'फ़ोल्डर कमांड, स्क्रीन का पूर्वावलोकन या स्थानीय फ़ोल्डरों तक पहुँच चुनें। किसी टूल को खोलने से कुछ शेयर नहीं होता।',
      'Pilih perintah folder, pratinjau layar, atau akses ke folder lokal. Membuka alat saja tidak membagikan apa pun.',
      'Escolha comandos de pasta, uma prévia da tela ou acesso a pastas locais. Abrir uma ferramenta não compartilha nada.',
    ],
  'Recipients can download the original files, including metadata, up to 12 MiB per file.': [
    'Empfänger können Originaldateien samt Metadaten herunterladen. Pro Datei sind bis zu 12 MiB möglich.',
    'लिंक पाने वाले लोग मेटाडेटा सहित मूल फ़ाइलें डाउनलोड कर सकते हैं। हर फ़ाइल की सीमा 12 MiB है।',
    'Penerima bisa mengunduh file asli beserta metadatanya hingga 12 MiB per file.',
    'Quem recebe o link pode baixar os arquivos originais com os metadados. O limite é de 12 MiB por arquivo.',
  ],
  'Drag several items here or pick them together. Review your selection in grid or list view.': [
    'Ziehe mehrere Elemente hierher oder wähle sie gemeinsam aus. Prüfe deine Auswahl in der Symbol- oder Listenansicht.',
    'कई फ़ाइलें या फ़ोल्डर यहाँ खींचें या एक साथ चुनें। अपना चयन ग्रिड या सूची में जाँचें।',
    'Seret beberapa item ke sini atau pilih sekaligus. Periksa pilihanmu dalam tampilan kisi atau daftar.',
    'Arraste vários itens para cá ou selecione todos de uma vez. Confira sua seleção na grade ou na lista.',
  ],
  'A folder may include subfolders. Uncheck private files. Hold Shift while clicking to select a range.': [
    'Auch Dateien aus Unterordnern können ausgewählt sein. Wähle private Dateien ab. Mit Umschalt und Klick markierst du einen Bereich.',
    'सबफ़ोल्डर भी चुने जा सकते हैं। निजी फ़ाइलों से टिक हटाएँ। कई लगातार फ़ाइलें चुनने के लिए Shift दबाकर क्लिक करें।',
    'File dari subfolder juga bisa ikut terpilih. Hapus centang pada file pribadi. Tahan Shift sambil mengeklik untuk memilih beberapa item berurutan.',
    'A pasta pode incluir subpastas. Desmarque os arquivos privados. Segure Shift ao clicar para selecionar um intervalo.',
  ],
  'Check the total selection, including items from other sections. Start the share and paste the prompt into your chat.':
    [
      'Prüfe die gesamte Auswahl, auch aus anderen Bereichen. Starte die Freigabe und füge den Prompt in deinen Chat ein.',
      'दूसरे सेक्शन से चुनी गई चीज़ों सहित पूरा चयन जाँचें। शेयर करना शुरू करें और प्रॉम्प्ट चैट में पेस्ट करें।',
      'Periksa semua pilihan, termasuk item dari bagian lain. Mulai berbagi lalu tempel prompt ke chat.',
      'Confira toda a seleção, inclusive os itens de outras seções. Inicie o compartilhamento e cole o prompt no chat.',
    ],
  'Import files or whole folders. If a project is open, the copies go into that project.': [
    'Importiere Dateien oder ganze Ordner. Ist ein Projekt geöffnet, landen die Kopien in diesem Projekt.',
    'फ़ाइलें या पूरे फ़ोल्डर जोड़ें। अगर कोई प्रोजेक्ट खुला है, तो कॉपियाँ उसी में सहेजी जाएँगी।',
    'Impor file atau seluruh folder. Jika ada proyek yang terbuka, salinannya disimpan di proyek itu.',
    'Importe arquivos ou pastas inteiras. Se um projeto estiver aberto, as cópias ficarão nesse projeto.',
  ],
  'Select the copies you need and create a fresh link for each chat. The copies stay in your library after the link expires.':
    [
      'Wähle die gewünschten Kopien und erstelle für jeden Chat einen neuen Link. Die Kopien bleiben nach Ablauf in deiner Bibliothek.',
      'ज़रूरी कॉपियाँ चुनें और हर चैट के लिए नया लिंक बनाएँ। लिंक की अवधि खत्म होने पर भी कॉपियाँ लाइब्रेरी में रहती हैं।',
      'Pilih salinan yang dibutuhkan dan buat tautan baru untuk setiap chat. Salinan tetap ada di koleksi setelah tautan kedaluwarsa.',
      'Escolha as cópias e crie um novo link para cada conversa. As cópias continuam na biblioteca quando o link expira.',
    ],
  'Change the source': ['Quelle wechseln', 'स्रोत बदलें', 'Ganti sumber', 'Trocar a fonte'],
  'Remove the current preview to choose a different window or display.': [
    'Entferne die aktuelle Vorschau, um ein anderes Fenster oder einen anderen Bildschirm auszuwählen.',
    'दूसरी विंडो या स्क्रीन चुनने के लिए मौजूदा पूर्वावलोकन हटाएँ।',
    'Hapus pratinjau ini untuk memilih jendela atau layar lain.',
    'Remova a prévia atual para escolher outra janela ou tela.',
  ],
  'Check the preview and any other selected items. Including a screen limits the entire share to five minutes.':
    [
      'Prüfe die Vorschau und alle weiteren ausgewählten Inhalte. Mit Bildschirmfreigabe gilt für die gesamte Auswahl ein Zeitlimit von fünf Minuten.',
      'पूर्वावलोकन और चुनी गई बाकी सामग्री जाँच लें। स्क्रीन शामिल करने पर पूरी शेयरिंग की सीमा पाँच मिनट होती है।',
      'Periksa pratinjau dan item lain yang dipilih. Jika kamu menyertakan layar, seluruh sesi dibatasi hingga lima menit.',
      'Confira a prévia e os demais itens selecionados. Ao incluir uma tela, todo o compartilhamento fica limitado a cinco minutos.',
    ],
  'Choose the window you need help with. Keep your chat in a separate window so it stays out of view.': [
    'Wähle das Fenster, bei dem du Hilfe brauchst. Lass den Chat in einem anderen Fenster, damit er sich nicht selbst sieht.',
    'वह विंडो चुनें जिसमें आपको मदद चाहिए। चैट को दूसरी विंडो में रखें ताकि वह दिखाई न दे।',
    'Pilih jendela yang ingin kamu tunjukkan. Buka chat di jendela terpisah agar isi chat tidak ikut terlihat.',
    'Escolha a janela em que precisa de ajuda. Deixe o chat em outra janela para ele não aparecer na imagem.',
  ],
  'Check the preview for notifications and other apps. Anything visible could be shared for up to five minutes.':
    [
      'Achte in der Vorschau auf Mitteilungen und andere Apps. Alles Sichtbare kann bis zu fünf Minuten lang geteilt werden.',
      'पूर्वावलोकन में सूचनाएँ और दूसरे ऐप जाँचें। जो भी दिखाई देता है वह पाँच मिनट तक शेयर हो सकता है।',
      'Periksa notifikasi dan aplikasi lain di pratinjau. Apa pun yang terlihat bisa ikut dibagikan hingga lima menit.',
      'Procure notificações e outros apps na prévia. Tudo o que estiver visível pode ser compartilhado por até cinco minutos.',
    ],
  'Your chat can browse accessible folders for five minutes. To limit the selection, use FileShare.': [
    'Dein Chat kann fünf Minuten lang zugängliche Ordner durchsuchen. Für eine kleinere Auswahl nutze FileShare.',
    'चैट पाँच मिनट तक उपलब्ध फ़ोल्डर देख सकती है। कम सामग्री शेयर करने के लिए FileShare चुनें।',
    'Chat bisa menjelajahi folder yang bisa diakses selama lima menit. Untuk membatasi pilihan, gunakan FileShare.',
    'O chat pode explorar as pastas acessíveis por cinco minutos. Para limitar a seleção, use FileShare.',
  ],
  'Ask your chat to find a file by name or look for a phrase in supported documents.': [
    'Bitte deinen Chat, eine Datei anhand ihres Namens zu finden oder in unterstützten Dokumenten nach einem Text zu suchen.',
    'चैट से नाम के आधार पर कोई फ़ाइल ढूँढने या समर्थित दस्तावेज़ों में कोई वाक्यांश खोजने के लिए कहें।',
    'Minta chat mencari file berdasarkan nama atau mencari frasa dalam dokumen yang didukung.',
    'Peça ao chat para encontrar um arquivo pelo nome ou procurar uma frase nos documentos compatíveis.',
  ],
  'Leave this off for browsing. Turning it on lets the chat change files without asking again.': [
    'Lass den Schalter zum Durchsuchen aus. Schaltest du ihn ein, kann der Chat Dateien ohne weitere Rückfrage ändern.',
    'सिर्फ़ देखने के लिए इसे बंद रखें। इसे चालू करने पर चैट दोबारा पूछे बिना फ़ाइलें बदल सकती है।',
    'Biarkan nonaktif jika hanya ingin melihat file. Saat aktif, chat bisa mengubah file tanpa meminta izin lagi.',
    'Para só consultar arquivos, deixe esta opção desativada. Se você ativá-la, o chat poderá alterar arquivos sem perguntar de novo.',
  ],
  'Review the locations in the system dialog. Cancel if you don’t want to share all of them.': [
    'Prüfe die Orte im Systemdialog. Brich ab, wenn du nicht alle angezeigten Orte freigeben möchtest.',
    'सिस्टम के डायलॉग में दिखाई गई जगहें जाँचें। अगर सभी जगहें शेयर नहीं करनी हैं, तो रद्द करें।',
    'Periksa lokasi yang ditampilkan di dialog sistem. Batalkan jika kamu tidak ingin membagikan semuanya.',
    'Confira os locais na janela do sistema. Cancele se não quiser compartilhar todos eles.',
  ],
  'Choose one of two five-minute sessions. The chat can only run built-in commands.': [
    'Wähle eine von zwei Sitzungen für jeweils fünf Minuten. Der Chat kann nur integrierte Befehle ausführen.',
    'दोनों सत्र पाँच मिनट के हैं। चैट सिर्फ़ पहले से तय कमांड चला सकती है।',
    'Pilih salah satu dari dua sesi lima menit. Chat hanya bisa menjalankan perintah bawaan.',
    'Escolha uma das duas sessões de cinco minutos. O chat só pode executar comandos integrados.',
  ],
  'Choose a folder, then ask your chat to find the three largest files in it and its subfolders.': [
    'Wähle einen Ordner und bitte deinen Chat, die drei größten Dateien darin und in seinen Unterordnern zu finden.',
    'एक फ़ोल्डर चुनें और चैट से उसमें और उसके सबफ़ोल्डर में मौजूद तीन सबसे बड़ी फ़ाइलें ढूँढने को कहें।',
    'Pilih folder, lalu minta chat mencari tiga file terbesar di dalamnya, termasuk di subfolder.',
    'Escolha uma pasta e peça ao chat para encontrar os três maiores arquivos nela e nas subpastas.',
  ],
  'For folder commands, this lets the chat create copies, folders and reports. It cannot delete or overwrite files.':
    [
      'Mit Schreibzugriff können Ordnerbefehle Kopien, Ordner und Berichte anlegen. Löschen und Überschreiben bleiben gesperrt.',
      'इसे चालू करने पर चैट फ़ोल्डर कमांड से कॉपियाँ, फ़ोल्डर और रिपोर्ट बना सकती है। वह फ़ाइलें मिटा या बदल नहीं सकती।',
      'Untuk perintah folder, opsi ini mengizinkan chat membuat salinan, folder, dan laporan. Chat tidak bisa menghapus atau menimpa file.',
      'Nos comandos de pasta, esta opção permite ao chat criar cópias, pastas e relatórios. Ele não pode apagar nem sobrescrever arquivos.',
    ],
  'Ask your chat to check CPU, memory, storage or process names. Diagnostics are always read only and share no files.':
    [
      'Bitte deinen Chat, CPU, Arbeitsspeicher, Speicherplatz oder Prozessnamen zu prüfen. Die Diagnose ist immer schreibgeschützt und gibt keine Dateien frei.',
      'चैट से सीपीयू, मेमोरी, स्टोरेज या प्रक्रिया के नाम जाँचने को कहें। निदान में सिर्फ़ पढ़ने की अनुमति होती है और कोई फ़ाइल शेयर नहीं होती।',
      'Minta chat memeriksa CPU, memori, penyimpanan, atau nama proses. Diagnostik selalu hanya baca dan tidak membagikan file.',
      'Peça ao chat para verificar CPU, memória, armazenamento ou nomes de processos. O diagnóstico é sempre somente leitura e não compartilha arquivos.',
    ],
})
