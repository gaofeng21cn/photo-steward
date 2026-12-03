import AppKit
import SwiftUI

struct SetupView: View {
    @ObservedObject var controller: PhotoStewardRuntimeController
    let onReady: () -> Void

    @State private var photosLibrary: URL?
    @State private var nasPhotos: URL?

    var body: some View {
        Form {
            Section {
                locationRow(
                    title: "本机 Photos 图库",
                    subtitle: photosLibrary?.path ?? "未选择",
                    symbol: "photo.on.rectangle.angled",
                    action: choosePhotosLibrary,
                    buttonTitle: "更改…"
                )
                locationRow(
                    title: "NAS 照片镜像目录",
                    subtitle: nasPhotos?.path ?? "未选择",
                    symbol: "externaldrive",
                    action: chooseNASDirectory,
                    buttonTitle: "选择…"
                )
            } header: {
                Text("初始化 Photo Steward")
            } footer: {
                Text("只需选择一次本机照片图库与已挂载的 NAS 目录；仅在你手动确认后执行计划，不安装后台定时改写任务。")
            }

            Section("环境准备状态") {
                if case .failed = controller.state {
                    Label(controller.stateMessage, systemImage: "exclamationmark.triangle.fill")
                        .foregroundStyle(.red)
                } else if isWorking || controller.state == .preparing {
                    ProgressView(controller.stateMessage)
                        .controlSize(.small)
                } else {
                    Text(controller.stateMessage)
                        .foregroundStyle(.secondary)
                }

                HStack {
                    Spacer()
                    Button("完成配置并开始使用") {
                        controller.completeSetup(
                            photosLibrary: photosLibrary!,
                            nasPhotos: nasPhotos!
                        )
                    }
                    .buttonStyle(.borderedProminent)
                    .disabled(
                        photosLibrary == nil
                            || nasPhotos == nil
                            || controller.state == .preparing
                            || isWorking
                    )
                }
            }
        }
        .formStyle(.grouped)
        .frame(minWidth: 560, idealWidth: 640, minHeight: 360, idealHeight: 420)
        .onAppear {
            if photosLibrary == nil {
                photosLibrary = discoverPhotosLibrary()
            }
        }
        .onChange(of: controller.state) { state in
            if state == .ready {
                onReady()
            }
        }
    }

    private var isWorking: Bool {
        if case .working = controller.state {
            return true
        }
        return false
    }

    @ViewBuilder
    private func locationRow(
        title: String,
        subtitle: String,
        symbol: String,
        action: @escaping () -> Void,
        buttonTitle: String
    ) -> some View {
        LabeledContent {
            HStack(spacing: 8) {
                Text(subtitle)
                    .font(.caption.monospaced())
                    .foregroundStyle(.secondary)
                    .lineLimit(1)
                    .truncationMode(.middle)
                Button(buttonTitle, action: action)
                    .controlSize(.small)
            }
        } label: {
            Label(title, systemImage: symbol)
        }
    }

    private func choosePhotosLibrary() {
        chooseDirectory(title: "选择 Photos 图库") { url in
            photosLibrary = url
        }
    }

    private func chooseNASDirectory() {
        chooseDirectory(title: "选择 NAS 照片镜像目录") { url in
            nasPhotos = url
        }
    }

    private func discoverPhotosLibrary() -> URL? {
        let picturesDirectory = FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent("Pictures", isDirectory: true)
        let preferredNames = [
            "Photos Library.photoslibrary",
            "照片图库.photoslibrary"
        ]

        for name in preferredNames {
            let candidate = picturesDirectory.appendingPathComponent(name, isDirectory: true)
            if isPhotosLibrary(candidate) {
                return candidate
            }
        }

        guard let entries = try? FileManager.default.contentsOfDirectory(
            at: picturesDirectory,
            includingPropertiesForKeys: [.isDirectoryKey],
            options: [.skipsHiddenFiles]
        ) else {
            return nil
        }
        return entries
            .filter(isPhotosLibrary)
            .sorted { $0.lastPathComponent.localizedStandardCompare($1.lastPathComponent) == .orderedAscending }
            .first
    }

    private func isPhotosLibrary(_ url: URL) -> Bool {
        guard url.pathExtension.caseInsensitiveCompare("photoslibrary") == .orderedSame else {
            return false
        }
        var isDirectory: ObjCBool = false
        return FileManager.default.fileExists(atPath: url.path, isDirectory: &isDirectory) && isDirectory.boolValue
    }

    private func chooseDirectory(title: String, completion: @escaping (URL) -> Void) {
        let panel = NSOpenPanel()
        panel.title = title
        panel.message = "请选择一个已经挂载且可写的目录"
        panel.canChooseFiles = false
        panel.canChooseDirectories = true
        panel.allowsMultipleSelection = false
        if panel.runModal() == .OK, let url = panel.url {
            completion(url)
        }
    }
}
