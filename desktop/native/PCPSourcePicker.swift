// A native, local-only chooser for people who have already granted the
// application Screen Recording permission. No source list crosses the bridge.
import AppKit
import CoreGraphics
@preconcurrency import ScreenCaptureKit

@available(macOS 14.0, *)
@MainActor
final class LocalSourcePicker {
    private var alert: NSAlert?
    private var task: Task<Void, Never>?
    private var dismissed = false

    static var authorized: Bool { CGPreflightScreenCaptureAccess() }

    // Follow macOS, like the system picker. Only display labels are localized.
    private func labels(_ window: Bool) -> (String, String, String, String) {
        switch Locale.preferredLanguages.first?.prefix(2) {
        case "de": return (window ? "Fenster auswählen" : "Bildschirm auswählen", "Vorschau", "Abbrechen", "Bildschirm")
        case "pt": return (window ? "Escolha uma janela" : "Escolha uma tela", "Prévia", "Cancelar", "Tela")
        case "id": return (window ? "Pilih jendela" : "Pilih layar", "Pratinjau", "Batal", "Layar")
        case "hi": return (window ? "विंडो चुनें" : "स्क्रीन चुनें", "पूर्वावलोकन", "रद्द करें", "स्क्रीन")
        default: return (window ? "Choose a window" : "Choose a display", "Preview", "Cancel", "Display")
        }
    }

    func choose(window: Bool, completion: @escaping (SCContentFilter?, String) -> Void) {
        task = Task { [weak self] in
            guard let self, !dismissed else { return }
            do {
                let sources = try await SCShareableContent.excludingDesktopWindows(true, onScreenWindowsOnly: true)
                guard !Task.isCancelled, !dismissed else { return }
                // Identify objects by index in this snapshot. Never resolve a
                // stale selection by title or silently switch to another source.
                let windows = sources.windows.filter {
                    $0.isOnScreen && $0.windowLayer == 0 && $0.frame.width > 1 && $0.frame.height > 1 &&
                    $0.owningApplication != nil &&
                    $0.owningApplication?.processID != ProcessInfo.processInfo.processIdentifier &&
                    $0.owningApplication?.bundleIdentifier != Bundle.main.bundleIdentifier
                }
                let displays = sources.displays
                let (title, preview, cancel, display) = labels(window)
                let names: [String]
                if window {
                    names = windows.enumerated().map { index, item in
                        let fields = [item.owningApplication?.applicationName, item.title].compactMap { $0 }
                        let name = fields.filter { !$0.isEmpty }.joined(separator: " — ")
                        return "\(index + 1). " + String(name.prefix(130))
                    }
                } else {
                    names = displays.enumerated().map { index, item in
                        let name = NSScreen.screens.first {
                            ($0.deviceDescription[NSDeviceDescriptionKey("NSScreenNumber")] as? NSNumber)?.uint32Value == item.displayID
                        }?.localizedName ?? display
                        return "\(index + 1). \(name) · \(item.width) × \(item.height)"
                    }
                }
                guard !names.isEmpty, let host = NSApp.keyWindow ?? NSApp.mainWindow, host.attachedSheet == nil
                    else { completion(nil, "unavailable"); return }
                let panel = NSAlert()
                panel.messageText = title
                let menu = NSPopUpButton(frame: NSRect(x: 0, y: 0, width: 364, height: 28))
                menu.addItems(withTitles: names)
                menu.setAccessibilityLabel(title)
                panel.accessoryView = menu
                panel.addButton(withTitle: preview)
                panel.addButton(withTitle: cancel)
                alert = panel
                panel.beginSheetModal(for: host) { [weak self] action in
                    guard let self, !self.dismissed else { return }
                    self.alert = nil
                    let index = menu.indexOfSelectedItem
                    guard action == .alertFirstButtonReturn, names.indices.contains(index)
                        else { completion(nil, "cancelled"); return }
                    guard Self.authorized else { completion(nil, "accesslist"); return }
                    let filter = window
                        ? SCContentFilter(desktopIndependentWindow: windows[index])
                        : SCContentFilter(display: displays[index], excludingWindows: [])
                    completion(filter, "")
                }
            } catch {
                guard !Task.isCancelled, !dismissed else { return }
                let issue = error as NSError
                completion(nil, issue.domain == SCStreamErrorDomain && issue.code == -3801 ? "accesslist" : "failed")
            }
        }
    }

    func close() {
        dismissed = true
        task?.cancel()
        task = nil
        if let sheet = alert?.window, let host = sheet.sheetParent {
            host.endSheet(sheet, returnCode: .cancel)
        }
        alert = nil
    }
}
