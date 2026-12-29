// ScreenCaptureKit lives in the foreground Tauri app. Only the local preview command opens the picker.
import AppKit
import CoreImage
import CoreMedia
import CoreVideo
import Darwin
@preconcurrency import ScreenCaptureKit

private enum Source: String { case window, display }

// The owner passes a private socketpair endpoint. Never block AppKit on IPC or grow an
// unbounded response queue if the owner stops reading.
private final class Channel: @unchecked Sendable {
    private let fd: Int32
    private let writer = DispatchQueue(label: "cx.pcp.desktop.capture.send")
    private let capacity = DispatchSemaphore(value: 4)

    init(_ fd: Int32) { self.fd = fd }
    deinit { Darwin.close(fd) }

    private func send(_ bytes: Data) -> Bool {
        bytes.withUnsafeBytes { buffer in
            var offset = 0
            while offset < buffer.count {
                let sent = Darwin.send(fd, buffer.baseAddress!.advanced(by: offset), buffer.count - offset, 0)
                if sent < 0 && errno == EINTR { continue }
                if sent <= 0 { return false }
                offset += sent
            }
            return true
        }
    }

    func reply(_ id: Int32, _ status: String, _ jpeg: Data = Data()) {
        guard capacity.wait(timeout: .now()) == .success else {
            shutdown(fd, SHUT_RDWR)
            return
        }
        writer.async { [self] in
            defer { capacity.signal() }
            let header = Data("\(id) \(status) \(jpeg.count)\n".utf8)
            if !send(header) || !send(jpeg) { shutdown(fd, SHUT_RDWR) }
        }
    }

    func listen(_ command: (Int32, String) -> Void) {
        var flag: Int32 = 1
        guard setsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &flag, socklen_t(MemoryLayout.size(ofValue: flag))) == 0
        else { return }
        defer { shutdown(fd, SHUT_RDWR) }
        var line = [UInt8]()
        var byte: UInt8 = 0
        while true {
            let count = Darwin.read(fd, &byte, 1)
            if count < 0 && errno == EINTR { continue }
            guard count == 1 else { return }
            if byte != 10 {
                guard line.count < 32, (32...126).contains(byte) else { return }
                line.append(byte)
                continue
            }
            let parts = String(decoding: line, as: UTF8.self).split(separator: " ", omittingEmptySubsequences: false)
            guard parts.count == 2, parts[0].allSatisfy({ $0.isNumber }),
                  let id = Int32(parts[0]), id > 0 else { return }
            line.removeAll(keepingCapacity: true)
            if parts[1] == "ping" { reply(id, "ready") }
            else { command(id, String(parts[1])) }
        }
    }
}

@available(macOS 14.0, *)
@MainActor
private final class PickerSession: NSObject, SCContentSharingPickerObserver, @preconcurrency SCStreamOutput, SCStreamDelegate {
    let id: Int32
    private let source: Source
    private let channel: Channel
    private let picker = SCContentSharingPicker.shared
    private var local: LocalSourcePicker?
    private var selectionActive: Bool { local != nil || picker.isActive }
    private var filter: SCContentFilter?
    private var stream: SCStream?
    private var latest: CVPixelBuffer?
    private var ready = false
    private var previewed = false
    private var active = false
    private var ended: String?
    private var pending = true
    private var timeout: Task<Void, Never>?
    private var pendingUntil: ContinuousClock.Instant?
    private var expires = ContinuousClock.now.advanced(by: .seconds(51))
    private var expiryTask: Task<Void, Never>?
    private lazy var context = CIContext(options: [.cacheIntermediates: false])

    init(id: Int32, source: Source, channel: Channel) {
        self.id = id
        self.source = source
        self.channel = channel
    }

    func choose() {
        if LocalSourcePicker.authorized {
            let chooser = LocalSourcePicker()
            local = chooser
            armTimeout(45)
            NSApp.activate()
            chooser.choose(window: source == .window) { [weak self] filter, reason in
                guard let self, self.ended == nil else { return }
                if let filter { self.begin(filter) } else { self.stop(reason) }
            }
            return
        }
        var config = SCContentSharingPickerConfiguration()
        config.allowedPickerModes = source == .window ? [.singleWindow] : [.singleDisplay]
        if source == .window { config.excludedBundleIDs = ["cx.pcp.desktop"] }
        config.allowsChangingSelectedContent = false
        picker.add(self)
        picker.isActive = true
        picker.defaultConfiguration = config
        NSApp.activate()
        picker.present(using: source == .window ? .window : .display)
        armTimeout(45)
    }

    private var expired: Bool {
        let now = ContinuousClock.now
        return expires <= now || (pendingUntil.map { $0 <= now } ?? false)
    }

    // Avoid timer coalescing for an unattended local capture. Commands and
    // frames still check both deadlines if the main actor runs late.
    private func stopAt(_ deadline: ContinuousClock.Instant) -> Task<Void, Never> {
        Task { [weak self] in
            do {
                try await Task.sleep(until: deadline, tolerance: .zero, clock: .continuous)
            } catch { return }
            guard !Task.isCancelled, let self, self.expired else { return }
            self.stop("timeout")
        }
    }

    private func armTimeout(_ seconds: Int) {
        timeout?.cancel()
        let deadline = ContinuousClock.now.advanced(by: .seconds(seconds))
        pendingUntil = deadline
        timeout = stopAt(deadline)
    }

    private func retainFor(_ seconds: Int) {
        expiryTask?.cancel()
        expires = ContinuousClock.now.advanced(by: .seconds(seconds))
        expiryTask = stopAt(expires)
    }

    func request(_ verb: String) {
        if expired { stop("timeout") }
        if let ended { channel.reply(id, ended); return }
        guard previewed, !pending, selectionActive else { channel.reply(id, "unavailable"); return }
        if verb == "start" {
            if !active { active = true; retainFor(300) }
            channel.reply(id, "ready")
        } else if verb == "frame" && active {
            // Wait for ScreenCaptureKit to confirm a new image or unchanged content.
            pending = true
            armTimeout(5)
        } else {
            channel.reply(id, "failed")
        }
    }

    func stop(_ status: String) {
        guard ended == nil else { return }
        ended = status
        expiryTask?.cancel()
        expiryTask = nil
        timeout?.cancel()
        timeout = nil
        pendingUntil = nil
        latest = nil
        filter = nil
        if let local {
            local.close()
            self.local = nil
        } else {
            picker.remove(self)
            picker.isActive = false
        }
        if let stream {
            self.stream = nil
            stream.stopCapture { _ in try? stream.removeStreamOutput(self, type: .screen) }
        }
        if pending { pending = false; channel.reply(id, status) }
    }

    private func failure(_ error: Error, _ stage: String) {
        let issue = error as NSError
        guard issue.domain == SCStreamErrorDomain else { stop("failed"); return }
        switch issue.code {
        case -3801: stop(stage)
        case -3803: stop("entitlement")
        case -3817: stop("cancelled")
        case -3813, -3814, -3815, -3821: stop("unavailable")
        default: stop("failed")
        }
    }

    private func accepts(_ choice: SCContentFilter) -> Bool {
        guard choice.style == (source == .window ? .window : .display),
              choice.contentRect.width.isFinite, choice.contentRect.width > 0,
              choice.contentRect.height.isFinite, choice.contentRect.height > 0 else { return false }
        if #available(macOS 15.2, *) {
            if source == .window {
                return choice.includedWindows.count == 1
                    && choice.includedWindows[0].owningApplication?.bundleIdentifier != "cx.pcp.desktop"
            }
            return choice.includedDisplays.count == 1
        }
        return true
    }

    private func begin(_ choice: SCContentFilter) {
        guard ended == nil else { return }
        guard !expired else { stop("timeout"); return }
        guard filter == nil, accepts(choice) else { stop("changed"); return }
        filter = choice
        let config = SCStreamConfiguration()
        let rect = choice.contentRect
        let scale = min(2, min(1800 / rect.width, 1200 / rect.height))
        config.width = max(1, Int(rect.width * scale))
        config.height = max(1, Int(rect.height * scale))
        config.minimumFrameInterval = CMTime(value: 1, timescale: 4)
        config.queueDepth = 3
        config.pixelFormat = kCVPixelFormatType_32BGRA
        config.capturesAudio = false
        if #available(macOS 15.0, *) { config.captureMicrophone = false }
        config.showsCursor = false
        config.ignoreShadowsSingleWindow = true
        if #available(macOS 14.2, *) { config.includeChildWindows = false }
        let selected = SCStream(filter: choice, configuration: config, delegate: self)
        stream = selected
        armTimeout(5)
        do {
            try selected.addStreamOutput(self, type: .screen, sampleHandlerQueue: .main)
            selected.startCapture { [weak self] error in
                DispatchQueue.main.async {
                    guard let self, self.ended == nil else { return }
                    if let error { self.failure(error, self.local == nil ? "accessstart" : "accessdirect"); return }
                    self.ready = true
                    self.deliver()
                }
            }
        } catch { failure(error, "accessoutput") }
    }

    // The sample queue is the main queue. Read synchronously without queuing a backlog of IOSurfaces.
    func stream(_ sender: SCStream, didOutputSampleBuffer sample: CMSampleBuffer,
                of type: SCStreamOutputType) {
        guard type == .screen, stream === sender, ended == nil else { return }
        guard !expired else { stop("timeout"); return }
        guard sample.isValid,
              let info = CMSampleBufferGetSampleAttachmentsArray(sample, createIfNecessary: false)
                as? [[SCStreamFrameInfo: Any]],
              let value = info.first?[.status] as? Int,
              let status = SCFrameStatus(rawValue: value) else { latest = nil; return }
        switch status {
        case .complete, .started:
            guard CMSampleBufferDataIsReady(sample), let buffer = sample.imageBuffer else { latest = nil; return }
            latest = buffer
        case .idle: break // ScreenCaptureKit explicitly reported no change.
        case .blank, .suspended, .stopped: stop("unavailable"); return
        @unknown default: latest = nil; return
        }
        deliver()
    }

    private func deliver() {
        guard pending, ready, let latest else { return }
        guard !expired else { stop("timeout"); return }
        guard selectionActive, let filter, accepts(filter) else { stop("changed"); return }
        let image = CIImage(cvPixelBuffer: latest)
        guard let cgImage = context.createCGImage(image, from: image.extent),
              let jpeg = NSBitmapImageRep(cgImage: cgImage).representation(
                using: .jpeg, properties: [.compressionFactor: 0.84]
              ), jpeg.count <= 8 * 1024 * 1024 else { stop("failed"); return }
        // A synchronous encode can straddle expiry while callbacks are paused.
        guard !expired else { stop("timeout"); return }
        pending = false
        timeout?.cancel()
        timeout = nil
        pendingUntil = nil
        if !previewed { previewed = true; retainFor(60) }
        channel.reply(id, "ok", jpeg)
    }

    nonisolated func stream(_ stream: SCStream, didStopWithError error: Error) {
        DispatchQueue.main.async { self.failure(error, "accessstream") }
    }

    nonisolated func contentSharingPicker(_ picker: SCContentSharingPicker,
                                         didUpdateWith filter: SCContentFilter, for stream: SCStream?) {
        let isNewSelection = stream == nil
        DispatchQueue.main.async {
            guard isNewSelection else { self.stop("changed"); return }
            self.begin(filter)
        }
    }

    nonisolated func contentSharingPicker(_ picker: SCContentSharingPicker, didCancelFor stream: SCStream?) {
        DispatchQueue.main.async { self.stop("cancelled") }
    }

    nonisolated func contentSharingPickerStartDidFailWithError(_ error: Error) {
        DispatchQueue.main.async { self.failure(error, "accesspicker") }
    }
}

@available(macOS 14.0, *)
private final class Controller: @unchecked Sendable {
    @MainActor private var session: PickerSession?

    @MainActor func command(_ id: Int32, _ verb: String, _ channel: Channel) {
        if let source = Source(rawValue: verb) {
            session?.stop("changed")
            let next = PickerSession(id: id, source: source, channel: channel)
            session = next
            next.choose()
        } else if verb == "close" {
            if session?.id == id { close() }
        } else if let session, session.id == id {
            session.request(verb)
        } else {
            channel.reply(id, "unavailable")
        }
    }

    @MainActor func close() {
        session?.stop("cancelled")
        session = nil
    }
}

@_cdecl("fb_capture_bridge")
public func fb_capture_bridge(_ fd: Int32) {
    guard fd >= 0 else { return }
    DispatchQueue.global(qos: .userInitiated).async {
        let channel = Channel(fd)
        if #available(macOS 14.0, *) {
            let controller = Controller()
            channel.listen { id, verb in
                DispatchQueue.main.sync { controller.command(id, verb, channel) }
            }
            DispatchQueue.main.async { controller.close() }
        } else {
            channel.listen { id, verb in
                if verb != "close" { channel.reply(id, "unsupported") }
            }
        }
    }
}
