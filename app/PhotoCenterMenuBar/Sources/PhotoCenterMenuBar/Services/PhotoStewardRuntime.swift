import AppKit
import Darwin
import Foundation
import OPLMacMenuBarKit
import Photos
import SwiftUI

enum PhotoStewardSetupState: Equatable {
    case preparing
    case needsSetup(String)
    case ready
    case working(String)
    case failed(String)
}

enum PhotoStewardProcessRunner {
    private final class DataBox: @unchecked Sendable {
        var data = Data()
    }

    static func terminateWithEscalation(_ process: Process, graceSeconds: TimeInterval = 1.5) {
        let pid = process.processIdentifier
        guard pid > 0 else { return }
        if process.isRunning {
            process.terminate()
        }
        let deadline = Date().addingTimeInterval(max(0.1, graceSeconds))
        while process.isRunning && Date() < deadline {
            usleep(25_000)
        }
        if process.isRunning {
            _ = kill(pid, SIGKILL)
        }
    }

    static func runSync(
        executable: URL,
        arguments: [String],
        currentDirectoryURL: URL? = nil,
        environment: [String: String]? = nil,
        timeoutSeconds: TimeInterval = 30.0
    ) throws -> (exitCode: Int32, stdout: Data, stderr: Data, timedOut: Bool) {
        let process = Process()
        process.executableURL = executable
        process.arguments = arguments
        if let currentDirectoryURL {
            process.currentDirectoryURL = currentDirectoryURL
        }
        if let environment {
            process.environment = environment
        }

        let stdoutPipe = Pipe()
        let stderrPipe = Pipe()
        process.standardOutput = stdoutPipe
        process.standardError = stderrPipe

        let stdoutBox = DataBox()
        let stderrBox = DataBox()
        let readers = DispatchGroup()

        readers.enter()
        DispatchQueue.global(qos: .userInitiated).async {
            stdoutBox.data = stdoutPipe.fileHandleForReading.readDataToEndOfFile()
            readers.leave()
        }

        readers.enter()
        DispatchQueue.global(qos: .userInitiated).async {
            stderrBox.data = stderrPipe.fileHandleForReading.readDataToEndOfFile()
            readers.leave()
        }

        do {
            try process.run()
        } catch {
            try? stdoutPipe.fileHandleForWriting.close()
            try? stderrPipe.fileHandleForWriting.close()
            readers.wait()
            throw error
        }

        try? stdoutPipe.fileHandleForWriting.close()
        try? stderrPipe.fileHandleForWriting.close()

        let timeoutBox = TimedOutFlag()
        let watchdog = DispatchWorkItem {
            guard process.isRunning else { return }
            timeoutBox.markTimedOut()
            terminateWithEscalation(process, graceSeconds: 1.5)
        }
        if timeoutSeconds > 0 {
            DispatchQueue.global(qos: .utility).asyncAfter(
                deadline: .now() + timeoutSeconds,
                execute: watchdog
            )
        }

        readers.wait()
        process.waitUntilExit()
        watchdog.cancel()

        let timedOut = timeoutBox.isTimedOut
        let exitCode: Int32
        if timedOut {
            exitCode = 124
        } else {
            exitCode = process.terminationReason == .exit ? process.terminationStatus : -1
        }
        return (exitCode, stdoutBox.data, stderrBox.data, timedOut)
    }

    private final class TimedOutFlag: @unchecked Sendable {
        private let lock = NSLock()
        private var value = false

        func markTimedOut() {
            lock.lock()
            value = true
            lock.unlock()
        }

        var isTimedOut: Bool {
            lock.lock()
            defer { lock.unlock() }
            return value
        }
    }
}

struct PhotoStewardRuntimeInstaller: Sendable {
    func install() throws -> URL {
        guard let bundledRuntime = Bundle.main.url(forResource: "PhotoStewardRuntime", withExtension: nil) else {
            throw RuntimeInstallerError.missingBundleRuntime
        }

        let outcome = try PhotoStewardProcessRunner.runSync(
            executable: bundledRuntime.appendingPathComponent("bin/python3"),
            arguments: [
                bundledRuntime.appendingPathComponent("scripts/manage_installation.py").path,
                "prepare", "--app-path", Bundle.main.bundleURL.path, "--json",
            ],
            currentDirectoryURL: bundledRuntime,
            timeoutSeconds: 60.0
        )
        if outcome.timedOut {
            throw RuntimeInstallerError.commandFailed("准备 Photo Steward 运行环境超时，请重试。")
        }
        guard outcome.exitCode == 0 else {
            let combined = String(data: outcome.stdout + outcome.stderr, encoding: .utf8)?
                .trimmingCharacters(in: .whitespacesAndNewlines)
            let detail = (combined?.isEmpty == false ? combined : nil) ?? "无法选择 Photo Steward 运行环境"
            throw RuntimeInstallerError.commandFailed(detail)
        }
        let result = try JSONSerialization.jsonObject(with: outcome.stdout) as? [String: Any]
        guard result?["active_installation_status"] as? String == "active" else {
            throw RuntimeInstallerError.commandFailed("请在 OPL 软件中心选择一个激活的 Photo Steward 安装。")
        }
        return FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent("Library/Application Support/Photo Steward/runtime/current", isDirectory: true)
    }
}

enum RuntimeInstallerError: LocalizedError {
    case missingBundleRuntime
    case commandFailed(String)

    var errorDescription: String? {
        switch self {
        case .missingBundleRuntime:
            return "当前 App 不包含内置运行时。请从 Photo Steward 正式发布包安装，而不是直接运行源码构建。"
        case let .commandFailed(message):
            return message
        }
    }
}

@MainActor
final class PhotoStewardRuntimeController: ObservableObject {
    @Published private(set) var state: PhotoStewardSetupState = .preparing
    @Published private(set) var runtimeRoot: URL?
    @Published private(set) var configSummary: RuntimeConfigSummary?

    private let installer = PhotoStewardRuntimeInstaller()
    private var prepareGeneration: UInt64 = 0

    var isReady: Bool {
        state == .ready
    }

    var stateMessage: String {
        switch state {
        case .preparing:
            return "正在准备 Photo Steward 运行环境..."
        case let .needsSetup(message), let .failed(message), let .working(message):
            return message
        case .ready:
            return "运行环境已准备好"
        }
    }

    init() {
        let isAppBundle = Bundle.main.bundleURL.pathExtension == "app"
        prepare(runBundleHygiene: isAppBundle)
    }

    func prepare(runBundleHygiene: Bool = false) {
        state = .preparing
        prepareGeneration &+= 1
        let generation = prepareGeneration
        let installer = self.installer

        Task { @MainActor [weak self] in
            let outcome = await Task.detached(priority: .userInitiated) {
                if runBundleHygiene {
                    _ = OPLPaths.pruneLogs(slug: "photo-steward")
                    _ = OPLLegacyHygiene.sweepStaleApplicationStaging()
                }
                return Self.prepareOffMainActor(installer: installer)
            }.value
            guard let self, self.prepareGeneration == generation else { return }
            if let root = outcome.runtimeRoot {
                self.runtimeRoot = root
            }
            if let summary = outcome.configSummary {
                self.configSummary = summary
            }
            self.state = outcome.state
        }
    }

    nonisolated private static func prepareOffMainActor(
        installer: PhotoStewardRuntimeInstaller
    ) -> (runtimeRoot: URL?, configSummary: RuntimeConfigSummary?, state: PhotoStewardSetupState) {
        do {
            let root = try installer.install()
            try requireSuccess(
                try runProcess(
                    executable: root.appendingPathComponent("scripts/retire_launchd_agents.sh"),
                    arguments: []
                ),
                action: "停用旧后台计划任务"
            )
            let configPathResult = try runProcess(
                executable: root.appendingPathComponent("scripts/icloud-photo-sync"),
                arguments: ["config", "path"]
            )
            let configPath = URL(
                fileURLWithPath: configPathResult.output.trimmingCharacters(in: .whitespacesAndNewlines)
            )
            if configPathResult.exitCode == 0, FileManager.default.fileExists(atPath: configPath.path) {
                let result = try runProcess(
                    executable: root.appendingPathComponent("scripts/icloud-photo-sync"),
                    arguments: ["config", "validate"]
                )
                if result.exitCode == 0 {
                    let configSummary = try JSONDecoder().decode(
                        RuntimeConfigSummary.self,
                        from: Data(result.output.utf8)
                    )
                    return (root, configSummary, .ready)
                }
                return (root, nil, .needsSetup("已有配置，但校验未通过。请重新选择照片图库和 NAS 照片目录。"))
            }
            return (root, nil, .needsSetup("首次使用需要选择本机 Photos 图库和 NAS 照片目录。"))
        } catch {
            return (nil, nil, .failed(error.localizedDescription))
        }
    }

    func completeSetup(photosLibrary: URL, nasPhotos: URL) {
        configure(photosLibrary: photosLibrary, nasPhotos: nasPhotos)
    }

    func reconfigure(photosLibrary: URL, nasPhotos: URL) {
        configure(photosLibrary: photosLibrary, nasPhotos: nasPhotos)
    }

    private func configure(photosLibrary: URL, nasPhotos: URL) {
        guard let runtimeRoot else {
            state = .failed("内置运行环境尚未准备好。")
            return
        }

        state = .working("正在请求照片访问权限...")
        PHPhotoLibrary.requestAuthorization(for: .readWrite) { [weak self] status in
            DispatchQueue.main.async {
                guard status == .authorized || status == .limited else {
                    self?.state = .failed("没有获得 Photos 读取权限。请在“系统设置 > 隐私与安全性 > 照片”中允许 Photo Steward 访问。")
                    return
                }
                self?.runSetup(
                    runtimeRoot: runtimeRoot,
                    photosLibrary: photosLibrary,
                    nasPhotos: nasPhotos
                )
            }
        }
    }

    private func runSetup(
        runtimeRoot: URL,
        photosLibrary: URL,
        nasPhotos: URL
    ) {
        state = .working("正在检查 NAS 并写入私有配置...")
        Task.detached {
            do {
                let cli = runtimeRoot.appendingPathComponent("scripts/icloud-photo-sync")
                try Self.requireSuccess(
                    try Self.runProcess(
                        executable: cli,
                        arguments: [
                            "config",
                            "setup",
                            "--photos-library",
                            photosLibrary.path,
                            "--nas-photos",
                            nasPhotos.path,
                            "--force",
                        ]
                    ),
                    action: "写入私有配置"
                )
                let configResult = try Self.runProcess(
                    executable: cli,
                    arguments: ["config", "validate"]
                )
                try Self.requireSuccess(configResult, action: "读取私有配置")
                let summary = try JSONDecoder().decode(
                    RuntimeConfigSummary.self,
                    from: Data(configResult.output.utf8)
                )
                try Self.requireSuccess(
                    try Self.runProcess(executable: cli, arguments: ["preflight"]),
                    action: "执行 NAS 预检"
                )
                await MainActor.run {
                    self.configSummary = summary
                    self.state = .ready
                }
            } catch {
                await MainActor.run {
                    self.state = .failed(error.localizedDescription)
                }
            }
        }
    }

    nonisolated private static func requireSuccess(_ result: ProcessResult, action: String) throws {
        if result.timedOut {
            throw RuntimeInstallerError.commandFailed("\(action)超时，请检查本机与 NAS 连接后重试。")
        }
        guard result.exitCode == 0 else {
            let detail = result.output.split(separator: "\n").last.map(String.init) ?? "未知错误"
            throw RuntimeInstallerError.commandFailed("\(action)失败：\(detail)")
        }
    }

    nonisolated private static func runProcess(
        executable: URL,
        arguments: [String],
        timeoutSeconds: TimeInterval = 30.0
    ) throws -> ProcessResult {
        var environment = ProcessInfo.processInfo.environment
        let runtimeRoot = executable.deletingLastPathComponent().deletingLastPathComponent()
        environment["PHOTO_STEWARD_RUNTIME_ROOT"] = runtimeRoot.path
        let outcome = try PhotoStewardProcessRunner.runSync(
            executable: executable,
            arguments: arguments,
            environment: environment,
            timeoutSeconds: timeoutSeconds
        )
        let combined = String(decoding: outcome.stdout + outcome.stderr, as: UTF8.self)
        return ProcessResult(exitCode: outcome.exitCode, output: combined, timedOut: outcome.timedOut)
    }
}

private struct ProcessResult: Sendable {
    let exitCode: Int32
    let output: String
    let timedOut: Bool
}

struct RuntimeConfigSummary: Decodable, Equatable {
    let configPath: String
    let photosLibrary: String
    let mirrorMountRoot: String
    let mirrorPhotosRoot: String
    let backupConfigured: Bool
    let todoExtensionConfigured: Bool

    enum CodingKeys: String, CodingKey {
        case configPath = "config_path"
        case photosLibrary = "photos_library"
        case mirrorMountRoot = "mirror_mount_root"
        case mirrorPhotosRoot = "mirror_photos_root"
        case backupConfigured = "backup_configured"
        case todoExtensionConfigured = "todo_extension_configured"
    }
}
