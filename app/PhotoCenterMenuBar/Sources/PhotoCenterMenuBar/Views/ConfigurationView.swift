import AppKit
import OPLMacMenuBarKit
import SwiftUI

struct ConfigurationView: View {
    @ObservedObject var controller: PhotoStewardRuntimeController
    @ObservedObject var updater: AppUpdater

    @State private var photosLibrary: URL?
    @State private var nasPhotos: URL?

    var body: some View {
        Form {
            Section("当前配置") {
                configRow("配置文件", value: controller.configSummary?.configPath ?? "未读取")
                configRow("Photos 图库", value: controller.configSummary?.photosLibrary ?? "未读取")
                configRow("NAS 挂载点", value: controller.configSummary?.mirrorMountRoot ?? "未读取")
                configRow("NAS 照片目录", value: controller.configSummary?.mirrorPhotosRoot ?? "未读取")
            }

            Section {
                locationRow(
                    title: "Photos 图库",
                    value: photosLibrary?.path ?? controller.configSummary?.photosLibrary ?? "未选择",
                    symbol: "photo.on.rectangle.angled"
                ) {
                    choosePhotosLibrary()
                }
                locationRow(
                    title: "NAS 照片镜像目录",
                    value: nasPhotos?.path ?? controller.configSummary?.mirrorPhotosRoot ?? "未选择",
                    symbol: "externaldrive"
                ) {
                    chooseNASDirectory()
                }

                HStack {
                    if isWorking {
                        ProgressView(controller.stateMessage)
                            .controlSize(.small)
                    } else if case .failed = controller.state {
                        Label(controller.stateMessage, systemImage: "exclamationmark.triangle.fill")
                            .font(.caption)
                            .foregroundStyle(.red)
                            .lineLimit(2)
                    } else {
                        Text("运行模式：手动生成并审阅计划后执行")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    }

                    Spacer()

                    Button("在访达中打开 NAS 目录") {
                        guard let path = controller.configSummary?.mirrorPhotosRoot else { return }
                        NSWorkspace.shared.open(URL(fileURLWithPath: path, isDirectory: true))
                    }
                    .controlSize(.small)
                    .disabled(controller.configSummary?.mirrorPhotosRoot == nil)

                    Button("保存并重新校验") {
                        saveConfiguration()
                    }
                    .buttonStyle(.borderedProminent)
                    .controlSize(.small)
                    .disabled(!canSave || isWorking)
                }
            } header: {
                Text("目录设置")
            } footer: {
                Text("本机 Photos 图库是唯一权威来源，NAS 仅保存受控镜像与软删除隔离池。")
            }

            Section {
                LabeledContent("当前版本", value: updater.currentVersionLabel)
                OPLMenuBarUpdateBanner(updater: updater)
                Toggle("自动检查更新", isOn: $updater.automaticallyChecksForUpdates)
                    .disabled(!updater.isConfigured)
                LabeledContent("手动检查") {
                    Button("检查更新…") {
                        updater.checkForUpdates()
                    }
                    .disabled(!updater.canCheckForUpdates)
                }
            } header: {
                Text("应用更新")
            } footer: {
                Text("使用 Sparkle 2 验证 Ed25519 签名与公证更新包，仅在你确认后安装。")
            }
        }
        .formStyle(.grouped)
        .onAppear {
            loadCurrentConfiguration()
        }
    }

    private var canSave: Bool {
        photosLibrary != nil && nasPhotos != nil
    }

    private var isWorking: Bool {
        if case .working = controller.state {
            return true
        }
        return false
    }

    private func loadCurrentConfiguration() {
        guard let summary = controller.configSummary else { return }
        if photosLibrary == nil {
            photosLibrary = URL(fileURLWithPath: summary.photosLibrary, isDirectory: true)
        }
        if nasPhotos == nil {
            nasPhotos = URL(fileURLWithPath: summary.mirrorPhotosRoot, isDirectory: true)
        }
    }

    private func saveConfiguration() {
        guard let photosLibrary, let nasPhotos else { return }
        controller.reconfigure(
            photosLibrary: photosLibrary,
            nasPhotos: nasPhotos
        )
    }

    private func choosePhotosLibrary() {
        chooseDirectory(title: "选择 Photos 图库") { photosLibrary = $0 }
    }

    private func chooseNASDirectory() {
        chooseDirectory(title: "选择 NAS 照片镜像目录") { nasPhotos = $0 }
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

    @ViewBuilder
    private func configRow(_ title: String, value: String) -> some View {
        LabeledContent(title) {
            Text(value)
                .font(.caption.monospaced())
                .foregroundStyle(.secondary)
                .multilineTextAlignment(.trailing)
                .lineLimit(1)
                .truncationMode(.middle)
                .textSelection(.enabled)
        }
    }

    @ViewBuilder
    private func locationRow(
        title: String,
        value: String,
        symbol: String,
        action: @escaping () -> Void
    ) -> some View {
        LabeledContent {
            HStack(spacing: 8) {
                Text(value)
                    .font(.caption.monospaced())
                    .foregroundStyle(.secondary)
                    .lineLimit(1)
                    .truncationMode(.middle)
                Button("更改…", action: action)
                    .controlSize(.small)
            }
        } label: {
            Label(title, systemImage: symbol)
        }
    }
}
