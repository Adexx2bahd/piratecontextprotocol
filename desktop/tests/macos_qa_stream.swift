// Test fixture appended to PCPWindow.swift by macos_qa_stream.sh. Local names below
// replace the picker, stream and NSApp at compile time. No production test hooks.
import ImageIO

private func check(_ success: Bool, _ why: String = "Unexpected capture state", line: Int = #line) {
    if !success {
        fputs("FAIL at line \(line): \(why)\n", stderr)
        Darwin.exit(1)
    }
}

private struct InertApplication { func activate() {} }
private let NSApp = InertApplication()

// This extension lives in the same temporary compilation unit as the unmodified
// production source. Nothing in the application exposes or changes its clock.
private extension PickerSession {
    var testDeadline: ContinuousClock.Instant { expires }
    func expireForTest() { expires = ContinuousClock.now.advanced(by: .milliseconds(-1)) }
    func expirePendingForTest() { pendingUntil = ContinuousClock.now.advanced(by: .milliseconds(-1)) }
}

// Keep the real encoder. One-shot expiry between encoding and return tests the
// last possible deadline check before a preview can be extended or a JPEG sent.
@MainActor private final class NSBitmapImageRep {
    static var afterEncoding: (@MainActor () -> Void)?
    private let image: AppKit.NSBitmapImageRep
    init(cgImage: CGImage) { image = AppKit.NSBitmapImageRep(cgImage: cgImage) }
    func representation(using type: AppKit.NSBitmapImageRep.FileType,
                        properties: [AppKit.NSBitmapImageRep.PropertyKey: Any]) -> Data? {
        let data = image.representation(using: type, properties: properties)
        let callback = Self.afterEncoding
        Self.afterEncoding = nil
        callback?()
        return data
    }
}

private enum Mode { case singleWindow, singleDisplay }
private enum Style { case window, display }
private protocol SCContentSharingPickerObserver {}
private protocol SCStreamDelegate {}
private protocol SCStreamOutput {
    func stream(_ sender: SCStream, didOutputSampleBuffer sample: CMSampleBuffer, of type: SCStreamOutputType)
}

private struct SCContentSharingPickerConfiguration {
    var allowedPickerModes: Set<Mode> = []
    var excludedBundleIDs: [String] = []
    var allowsChangingSelectedContent = true
}

private final class SCContentSharingPicker {
    static let shared = SCContentSharingPicker()
    var isActive = false
    var removedAt: ContinuousClock.Instant?
    var defaultConfiguration = SCContentSharingPickerConfiguration()
    weak var observer: PickerSession?
    var style: Style?
    func add(_ observer: PickerSession) {
        check(self.observer == nil)
        removedAt = nil
        self.observer = observer
    }
    func remove(_ observer: PickerSession) {
        check(self.observer === observer)
        removedAt = .now
        self.observer = nil
    }
    func present(using style: Style) { self.style = style }
    func setConfiguration(_ config: SCContentSharingPickerConfiguration, for stream: SCStream) {
        check(!config.allowsChangingSelectedContent)
    }
}

private struct Owner { var bundleIdentifier = "test.synthetic" }
private struct Window { var owningApplication: Owner? = Owner() }
private final class SCContentFilter: @unchecked Sendable {
    let style: Style
    var contentRect = CGRect(x: 0, y: 0, width: 3840, height: 2160)
    var includedWindows = [Window()]
    var includedDisplays = [1]
    init(_ style: Style) { self.style = style }
}

private final class SCStreamConfiguration {
    var width = 0, height = 0, queueDepth = 0
    var minimumFrameInterval = CMTime.zero
    var pixelFormat: OSType = 0
    var capturesAudio = true, captureMicrophone = true, showsCursor = true
    var ignoreShadowsSingleWindow = false, includeChildWindows = true
}

@MainActor
private final class LocalSourcePicker {
    static var authorized = false
    static weak var current: LocalSourcePicker?
    var window = false
    var closed = false
    var finish: ((SCContentFilter?, String) -> Void)?
    func choose(window: Bool, completion: @escaping (SCContentFilter?, String) -> Void) {
        Self.current = self
        self.window = window
        finish = completion
    }
    func close() { closed = true }
}

private final class SCStream {
    static weak var current: SCStream?
    let filter: SCContentFilter
    weak var delegate: PickerSession?
    var complete: ((Error?) -> Void)?
    var removedAt: ContinuousClock.Instant?
    var stoppedAt: ContinuousClock.Instant?
    var removed: Bool { removedAt != nil }
    var stopped: Bool { stoppedAt != nil }
    init(filter: SCContentFilter, configuration: SCStreamConfiguration, delegate: PickerSession) {
        check(configuration.width == 1800 && configuration.height <= 1200)
        check(configuration.pixelFormat == kCVPixelFormatType_32BGRA)
        check(!configuration.showsCursor && !configuration.capturesAudio)
        check(configuration.queueDepth == 3 && configuration.minimumFrameInterval == CMTime(value: 1, timescale: 4))
        if #available(macOS 14.2, *) { check(!configuration.includeChildWindows) }
        if #available(macOS 15, *) { check(!configuration.captureMicrophone) }
        self.filter = filter
        self.delegate = delegate
        Self.current = self
    }
    func addStreamOutput(_ output: PickerSession, type: SCStreamOutputType, sampleHandlerQueue: DispatchQueue) throws {
        check(output === delegate && type == .screen)
    }
    func startCapture(_ callback: @escaping (Error?) -> Void) { complete = callback }
    func stopCapture(_ callback: (Error?) -> Void) {
        check(!stopped)
        stoppedAt = .now
        callback(nil)
    }
    func removeStreamOutput(_ output: PickerSession, type: SCStreamOutputType) throws {
        check(stopped && !removed && type == .screen)
        removedAt = .now
    }
}

// Use real CoreMedia attachments, CoreVideo buffers and the SDK's SCFrameStatus values.
// Arbitrary placeholder pixels on an idle sample must not replace the last complete frame.
private func sample(_ status: SCFrameStatus?, gray: UInt32 = 255) -> CMSampleBuffer {
    var image: CVPixelBuffer?
    check(CVPixelBufferCreate(nil, 32, 24, kCVPixelFormatType_32BGRA, nil, &image) == kCVReturnSuccess)
    let buffer = image!
    check(CVPixelBufferLockBaseAddress(buffer, []) == kCVReturnSuccess)
    let bytes = CVPixelBufferGetBytesPerRow(buffer) * CVPixelBufferGetHeight(buffer)
    let pixels = CVPixelBufferGetBaseAddress(buffer)!.bindMemory(to: UInt32.self, capacity: bytes / 4)
    for i in 0..<(bytes / 4) { pixels[i] = 0xff000000 | gray * 0x010101 }
    check(CVPixelBufferUnlockBaseAddress(buffer, []) == kCVReturnSuccess)
    var description: CMVideoFormatDescription?
    check(CMVideoFormatDescriptionCreateForImageBuffer(allocator: nil, imageBuffer: buffer,
        formatDescriptionOut: &description) == noErr)
    var timing = CMSampleTimingInfo(duration: CMTime(value: 1, timescale: 4),
        presentationTimeStamp: .zero, decodeTimeStamp: .invalid)
    var result: CMSampleBuffer?
    check(CMSampleBufferCreateReadyWithImageBuffer(allocator: nil, imageBuffer: buffer,
        formatDescription: description!, sampleTiming: &timing, sampleBufferOut: &result) == noErr)
    if let status {
        let attachments = CMSampleBufferGetSampleAttachmentsArray(result!, createIfNecessary: true)!
        let first = unsafeBitCast(CFArrayGetValueAtIndex(attachments, 0), to: NSMutableDictionary.self)
        first[SCStreamFrameInfo.status.rawValue] = NSNumber(value: status.rawValue)
    }
    return result!
}

@MainActor private func flush() async {
    await withCheckedContinuation { continuation in
        DispatchQueue.main.async { continuation.resume() }
    }
}

// Exercise the C entry point used by Tauri with a real, anonymous socket pair.
@MainActor private func checkWire() async {
    var sockets: [Int32] = [-1, -1]
    check(socketpair(AF_UNIX, SOCK_STREAM, 0, &sockets) == 0)
    let client = sockets[0]
    defer { Darwin.close(client) }
    fb_capture_bridge(sockets[1])
    func write(_ text: String) {
        let bytes = Data(text.utf8)
        check(bytes.withUnsafeBytes { Darwin.write(client, $0.baseAddress, $0.count) } == bytes.count)
    }
    func until(_ condition: () -> Bool) async {
        for _ in 0..<300 {
            if condition() { return }
            try! await Task.sleep(nanoseconds: 10_000_000)
        }
        check(false, "Bridge did not reach expected state")
    }
    write("1 pi")
    write("ng\n2 frame\n3 window\n")
    let picker = SCContentSharingPicker.shared
    await until { picker.isActive && picker.observer?.id == 3 }
    picker.observer!.contentSharingPicker(picker, didCancelFor: nil)
    let expected = Data("1 ready 0\n2 unavailable 0\n3 cancelled 0\n".utf8)
    var output = Data()
    await until {
        var buffer = [UInt8](repeating: 0, count: 100)
        let n = Darwin.recv(client, &buffer, 100, MSG_DONTWAIT)
        if n > 0 { output.append(contentsOf: buffer.prefix(n)) }
        return output.count >= expected.count
    }
    check(output == expected)
    write("3 close\n4 display\n")
    await until { picker.isActive && picker.observer?.id == 4 }
    check(shutdown(client, SHUT_WR) == 0)
    await until { !picker.isActive && picker.observer == nil }
}

@MainActor private final class Test {
    let controller = Controller()
    let picker = SCContentSharingPicker.shared
    let channel: Channel
    let client: Int32
    var id: Int32 = 0
    var session: PickerSession { picker.observer! }

    init() {
        var sockets: [Int32] = [-1, -1]
        check(socketpair(AF_UNIX, SOCK_STREAM, 0, &sockets) == 0)
        client = sockets[0]
        channel = Channel(sockets[1])
        var timeout = timeval(tv_sec: 3, tv_usec: 0)
        check(setsockopt(client, SOL_SOCKET, SO_RCVTIMEO, &timeout,
                               socklen_t(MemoryLayout.size(ofValue: timeout))) == 0)
    }

    deinit { Darwin.close(client) }

    @discardableResult
    func expect(_ status: String, key: Int32? = nil, gray: UInt32? = nil) -> Data {
        var received = Data()
        var byte: UInt8 = 0
        while true {
            check(received.count < 64 && Darwin.read(client, &byte, 1) == 1, "Missing response for \(status)")
            if byte == 10 { break }
            received.append(byte)
        }
        let fields = String(decoding: received, as: UTF8.self).split(separator: " ").map(String.init)
        check(fields.count == 3 && fields[0] == String(key ?? id) && fields[1] == status,
                     "Expected \(status), received \(fields)")
        let n = Int(fields[2])!
        guard let gray else { check(n == 0); return Data() }
        check((5...8192).contains(n))
        var bytes = Data(count: n)
        let count = bytes.withUnsafeMutableBytes { Darwin.recv(client, $0.baseAddress, n, MSG_WAITALL) }
        check(count == n && bytes.starts(with: [0xff, 0xd8, 0xff]))
        let source = CGImageSourceCreateWithData(bytes as CFData, nil)!
        let image = CGImageSourceCreateImageAtIndex(source, 0, nil)!
        check(image.width == 32 && image.height == 24)
        let ctx = CGContext(data: nil, width: 1, height: 1, bitsPerComponent: 8, bytesPerRow: 4,
                            space: CGColorSpaceCreateDeviceRGB(), bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue)!
        ctx.draw(image, in: CGRect(x: 0, y: 0, width: 1, height: 1))
        let actual = ctx.data!.load(as: UInt8.self)
        check(abs(Int(actual) - Int(gray)) < 8, "Unexpected gray \(actual), expected \(gray)")
        return bytes
    }

    func silent() {
        var fd = pollfd(fd: client, events: Int16(POLLIN), revents: 0)
        check(poll(&fd, 1, 25) == 0, "Unexpected response or stale image")
    }

    func send(_ verb: String) { controller.command(id, verb, channel) }

    func choose(_ kind: Style = .window) {
        id += 1
        send(kind == .window ? "window" : "display")
        check(picker.isActive && picker.style == kind)
        let config = picker.defaultConfiguration
        check(config.allowedPickerModes == (kind == .window ? [.singleWindow] : [.singleDisplay]))
        check(!config.allowsChangingSelectedContent)
        if kind == .window { check(config.excludedBundleIDs == ["cx.pcp.desktop"]) }
    }

    func begin(_ kind: Style = .window) async -> SCStream {
        choose(kind)
        session.contentSharingPicker(picker, didUpdateWith: SCContentFilter(kind), for: nil)
        await flush()
        return SCStream.current!
    }

    func preview(_ kind: Style = .window) async -> SCStream {
        let stream = await begin(kind)
        stream.complete!(nil)
        await flush()
        session.stream(stream, didOutputSampleBuffer: sample(.idle), of: .screen)
        silent()
        session.stream(stream, didOutputSampleBuffer: sample(.started, gray: 20), of: .screen)
        expect("ok", gray: 20)
        return stream
    }

    func activate() {
        send("start")
        expect("ready")
    }

    func frames() async {
        let stream = await begin()
        session.stream(stream, didOutputSampleBuffer: sample(.complete, gray: 32), of: .screen)
        silent()
        stream.complete!(nil)
        await flush()
        let preview = expect("ok", gray: 32)
        send("frame")
        expect("failed")
        activate()
        send("frame")
        silent()
        session.stream(stream, didOutputSampleBuffer: sample(.idle), of: .screen)
        let unchanged = expect("ok", gray: 32)
        check(unchanged == preview)
        session.stream(stream, didOutputSampleBuffer: sample(.complete, gray: 160), of: .screen)
        silent()
        send("frame")
        session.stream(stream, didOutputSampleBuffer: sample(.idle), of: .screen)
        expect("ok", gray: 160)
        send("frame")
        session.stream(stream, didOutputSampleBuffer: sample(.complete), of: .audio)
        session.stream(stream, didOutputSampleBuffer: sample(nil), of: .screen)
        session.stream(stream, didOutputSampleBuffer: sample(.idle), of: .screen)
        silent()
        session.stream(stream, didOutputSampleBuffer: sample(.complete, gray: 85), of: .screen)
        expect("ok", gray: 85)
        let invalid = sample(.complete)
        check(CMSampleBufferInvalidate(invalid) == noErr)
        send("frame")
        session.stream(stream, didOutputSampleBuffer: invalid, of: .screen)
        session.stream(stream, didOutputSampleBuffer: sample(.idle), of: .screen)
        silent()
        session.stream(stream, didOutputSampleBuffer: sample(.complete, gray: 139), of: .screen)
        expect("ok", gray: 139)
        send("close")
        check(stream.stopped && stream.removed && picker.observer == nil && !picker.isActive)
        silent()
        send("frame")
        expect("unavailable")
    }

    func revocation() async {
        for status in [SCFrameStatus.blank, .suspended, .stopped] {
            let stream = await preview(.display)
            let previous = session
            activate()
            send("frame")
            session.stream(stream, didOutputSampleBuffer: sample(status), of: .screen)
            expect("unavailable")
            check(stream.stopped && stream.removed && !picker.isActive)
            previous.stream(stream, didOutputSampleBuffer: sample(.complete), of: .screen)
            silent()
        }
        let stream = await preview()
        activate()
        send("frame")
        session.contentSharingPicker(picker, didUpdateWith: SCContentFilter(.window), for: stream)
        await flush()
        expect("changed")
        check(stream.stopped)
        if #available(macOS 15.2, *) {
            // Even an idle refresh must recheck the selected filter before emitting cached pixels.
            let vanished = await preview()
            activate()
            send("frame")
            vanished.filter.includedWindows.removeAll()
            session.stream(vanished, didOutputSampleBuffer: sample(.idle), of: .screen)
            expect("changed")
            check(vanished.stopped && vanished.removed)
        }
        choose()
        session.contentSharingPicker(picker, didCancelFor: nil)
        await flush()
        expect("cancelled")
        let unready = await begin()
        let previous = session
        let old = id
        choose(.display)
        expect("changed", key: old)
        unready.complete!(nil)
        previous.stream(unready, didOutputSampleBuffer: sample(.complete), of: .screen)
        controller.command(old, "close", channel)
        await flush()
        check(picker.isActive && session.id == id)
        silent()
        send("close")
        expect("cancelled")
    }

    func alreadyAuthorized() async {
        LocalSourcePicker.authorized = true
        defer { LocalSourcePicker.authorized = false }
        for kind in [Style.window, Style.display] {
            id += 1
            send(kind == .window ? "window" : "display")
            let chooser = LocalSourcePicker.current!
            check(!picker.isActive && picker.observer == nil && chooser.window == (kind == .window))
            let choice = SCContentFilter(kind)
            chooser.finish!(choice, "")
            let stream = SCStream.current!
            check(stream.filter === choice)
            stream.complete!(nil)
            await flush()
            stream.delegate!.stream(stream, didOutputSampleBuffer: sample(.complete, gray: 78), of: .screen)
            expect("ok", gray: 78)
            activate()
            send("frame")
            stream.delegate!.stream(stream, didOutputSampleBuffer: sample(.complete, gray: 95), of: .screen)
            expect("ok", gray: 95)
            send("close")
            check(chooser.closed && stream.stopped && stream.removed && !picker.isActive)
        }
        id += 1
        send("window")
        let cancelled = LocalSourcePicker.current!
        cancelled.finish!(nil, "cancelled")
        expect("cancelled")
        cancelled.finish!(SCContentFilter(.window), "")
        silent()
        check(cancelled.closed && !picker.isActive)
        id += 1
        send("window")
        LocalSourcePicker.current!.finish!(SCContentFilter(.display), "")
        expect("changed")
        id += 1
        send("window")
        LocalSourcePicker.current!.finish!(SCContentFilter(.window), "")
        SCStream.current!.complete!(NSError(domain: SCStreamErrorDomain, code: -3801))
        await flush()
        expect("accessdirect")
        check(!picker.isActive)
    }

    func errors() async {
        for (code, expected) in [(-3801, "accessstart"), (-3803, "entitlement"), (-3817, "cancelled"),
                                 (-3813, "unavailable"), (-3814, "unavailable"), (-3815, "unavailable"),
                                 (-3821, "unavailable"), (-3802, "failed")] {
            let stream = await begin()
            stream.complete!(NSError(domain: SCStreamErrorDomain, code: code))
            await flush()
            expect(expected)
            check(stream.stopped && stream.removed)
        }
        let interrupted = await preview()
        activate()
        send("frame")
        session.stream(interrupted, didStopWithError: NSError(domain: SCStreamErrorDomain, code: -3821))
        await flush()
        expect("unavailable")
        check(interrupted.stopped && interrupted.removed)
        choose()
        session.contentSharingPickerStartDidFailWithError(NSError(domain: "SyntheticError", code: -3801))
        await flush()
        expect("failed")
        let wrong = SCContentFilter(.display)
        let empty = SCContentFilter(.window)
        empty.contentRect = .zero
        var rejected = [wrong, empty]
        if #available(macOS 15.2, *) {
            let multiple = SCContentFilter(.window)
            multiple.includedWindows.append(Window())
            let own = SCContentFilter(.window)
            own.includedWindows[0].owningApplication = Owner(bundleIdentifier: "cx.pcp.desktop")
            rejected += [multiple, own]
        }
        for bad in rejected {
            choose()
            session.contentSharingPicker(picker, didUpdateWith: bad, for: nil)
            await flush()
            expect("changed")
        }
        if #available(macOS 15.2, *) {
            choose(.display)
            let both = SCContentFilter(.display)
            both.includedDisplays = [1, 2]
            session.contentSharingPicker(picker, didUpdateWith: both, for: nil)
            await flush()
            expect("changed")
        }
    }

    func enforceExpiry() async {
        // Expire and invoke each operation in one MainActor turn. The timer task
        // cannot intervene, so no successful result can be attributed to it.
        choose()
        session.expirePendingForTest()
        session.contentSharingPicker(picker, didUpdateWith: SCContentFilter(.window), for: nil)
        await flush()
        expect("timeout")
        check(!picker.isActive, "Accepted a late picker result")
        let late = await preview()
        activate()
        send("frame")
        let current = session
        current.expirePendingForTest()
        current.stream(late, didOutputSampleBuffer: sample(.complete), of: .screen)
        expect("timeout")
        check(current.testDeadline > .now && late.stopped && late.removed, "Accepted a late frame")
        for verb in ["start", "frame", "start again", "complete", "idle"] {
            let stream = await preview()
            if verb != "start" { activate() }
            let current = session
            let isSample = verb == "complete" || verb == "idle"
            if isSample { send("frame") }
            current.expireForTest()
            let expired = current.testDeadline
            if isSample {
                current.stream(stream, didOutputSampleBuffer: sample(verb == "idle" ? .idle : .complete), of: .screen)
            } else {
                send(verb == "start again" ? "start" : verb)
            }
            check(current.testDeadline == expired, "Extended expired deadline for \(verb)")
            check(stream.stopped && stream.removed && !picker.isActive, "Accepted expired \(verb)")
            expect("timeout")
            silent()
        }
        for firstPreview in [true, false] {
            let stream: SCStream
            if firstPreview {
                stream = await begin()
                stream.complete!(nil)
                await flush()
            } else {
                stream = await preview()
                activate()
                send("frame")
            }
            let current = session
            NSBitmapImageRep.afterEncoding = { current.expireForTest() }
            current.stream(stream, didOutputSampleBuffer: sample(.complete), of: .screen)
            check(NSBitmapImageRep.afterEncoding == nil, "The JPEG encoder was not called")
            check(current.testDeadline < .now && stream.stopped && stream.removed, "Expired JPEG accepted")
            expect("timeout")
            silent()
        }
    }

    func observe(_ seconds: Int, deadline: ContinuousClock.Instant, stream: SCStream? = nil) async {
        // The extra 500 ms are only the observation window for passive cleanup.
        // Reject late stops even if the observing task itself was scheduled late.
        let cutoff = deadline.advanced(by: .milliseconds(500))
        try! await Task.sleep(until: cutoff, tolerance: .zero, clock: .continuous)
        let observed = ContinuousClock.now
        let stopped = stream == nil ? picker.removedAt : stream?.stoppedAt
        let removed = stream == nil ? picker.removedAt : stream?.removedAt
        func offset(_ time: ContinuousClock.Instant?) -> String {
            guard let time else { return "pending" }
            let d = deadline.duration(to: time).components
            return String(format: "%+.3f ms", Double(d.seconds) * 1000 + Double(d.attoseconds) / 1e15)
        }
        print("Deadline \(seconds) s · stop \(offset(stopped)) · remove \(offset(removed)) · observed \(offset(observed))")
        guard let stopped, let removed else {
            check(false, "Cleanup pending at \(seconds) s + 500 ms")
            return
        }
        check(stopped >= deadline && removed >= stopped, "Premature or unordered cleanup")
        check(removed <= cutoff && !picker.isActive, "Cleanup exceeded the 500 ms observation window")
    }

    func elapsedLifetime() async {
        let selection = ContinuousClock.now
        choose()
        await observe(45, deadline: selection.advanced(by: .seconds(45)))
        expect("timeout")
        print("PASS 45-second selection timeout")
        let previewStart = ContinuousClock.now
        let idle = await preview()
        let previewDeadline = session.testDeadline
        check(previewDeadline >= previewStart.advanced(by: .seconds(60))
              && previewDeadline <= ContinuousClock.now.advanced(by: .seconds(60)), "Incorrect preview lifetime")
        await observe(60, deadline: previewDeadline, stream: idle)
        send("start")
        expect("timeout")
        print("PASS 60-second unshared preview expiry")
        let active = await preview()
        let oldDeadline = session.testDeadline
        let start = ContinuousClock.now
        activate()
        let deadline = session.testDeadline
        check(deadline >= start.advanced(by: .seconds(300))
              && deadline <= ContinuousClock.now.advanced(by: .seconds(300)), "Incorrect live lifetime")
        try! await Task.sleep(until: oldDeadline.advanced(by: .milliseconds(500)), tolerance: .zero, clock: .continuous)
        check(!active.stopped && picker.isActive)
        send("frame")
        session.stream(active, didOutputSampleBuffer: sample(.idle), of: .screen)
        expect("ok", gray: 20)
        print("PASS active share outlives the preview deadline")
        if CommandLine.arguments.contains("--full") {
            activate()  // A duplicate start must not extend the session.
            check(session.testDeadline == deadline, "Duplicate start extended an active share")
            await observe(300, deadline: deadline, stream: active)
            send("frame")
            expect("timeout")
            print("PASS 300-second session deadline despite duplicate activation")
        }
        send("close")
    }

    func timeout() async {
        let stream = await preview()
        activate()
        let start = ContinuousClock.now
        send("frame")
        await observe(5, deadline: start.advanced(by: .seconds(5)), stream: stream)
        expect("timeout")
    }
}

@main private struct Check {
    @MainActor static func main() async {
        setbuf(stdout, nil)
        await checkWire()
        print("PASS fragmented input, ordered replies and cancellation on socket EOF")
        let test = Test()
        await test.alreadyAuthorized()
        print("PASS existing authorization, window and display, no second picker, cancellation and denial")
        await test.frames()
        print("PASS synthetic CoreMedia, real JPEG decoding, idle, changed and invalid frames")
        await test.revocation()
        print("PASS withdrawal, late callbacks, cancellation and source replacement")
        await test.errors()
        print("PASS denial, entitlement, picker scope and stream errors")
        await test.enforceExpiry()
        print("PASS synchronous expiry before activation, repeat activation, frame, sample and JPEG delivery")
        await test.timeout()
        print("PASS real 5-second pending-frame timeout")
        if CommandLine.arguments.contains("--long") || CommandLine.arguments.contains("--full") {
            await test.elapsedLifetime()
        }
    }
}
