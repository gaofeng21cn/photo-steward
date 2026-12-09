import OPLMacMenuBarKit
import SwiftUI

enum ControlCenterSection: String, CaseIterable, Identifiable {
    case overview
    case planReview
    case activity
    case settings

    var id: Self { self }

    var title: String {
        switch self {
        case .overview:
            return "概览"
        case .planReview:
            return "待审计划"
        case .activity:
            return "运行记录"
        case .settings:
            return "设置"
        }
    }

    var systemImage: String {
        switch self {
        case .overview:
            return "rectangle.3.group"
        case .planReview:
            return "doc.text.magnifyingglass"
        case .activity:
            return "clock.arrow.circlepath"
        case .settings:
            return "gearshape"
        }
    }
}

struct ControlCenterView: View {
    static let windowID = "photo-center-control-center"

    @ObservedObject var store: PhotoCenterStore
    @ObservedObject var runtime: PhotoStewardRuntimeController
    @ObservedObject var updater: AppUpdater
    @State private var selection: ControlCenterSection? = .overview

    var body: some View {
        NavigationSplitView {
            List(selection: $selection) {
                Section("照片中心") {
                    ForEach([ControlCenterSection.overview, .planReview, .activity]) { section in
                        HStack(spacing: 6) {
                            Label(section.title, systemImage: section.systemImage)
                                .lineLimit(1)
                            Spacer(minLength: 4)
                            if section == .planReview, store.pendingPlan != nil {
                                Circle()
                                    .fill(Color.accentColor)
                                    .frame(width: 7, height: 7)
                            }
                        }
                        .tag(section)
                    }
                }
                Section("配置") {
                    Label(ControlCenterSection.settings.title, systemImage: ControlCenterSection.settings.systemImage)
                        .lineLimit(1)
                        .tag(ControlCenterSection.settings)
                }
            }
            .navigationTitle("Photo Steward")
            .listStyle(.sidebar)
            .modifier(PhotoSidebarFooterModifier(updater: updater) { selection = .settings })
            .navigationSplitViewColumnWidth(min: 195, ideal: 215, max: 255)
        } detail: {
            detailView
                .navigationTitle(selection?.title ?? "Photo Steward")
                .toolbar {
                    ToolbarItemGroup(placement: .primaryAction) {
                        Button {
                            store.refresh()
                        } label: {
                            Label("刷新状态", systemImage: "arrow.clockwise")
                        }
                        .help("刷新状态")
                        .accessibilityLabel("刷新状态")
                        .disabled(isExecuting)

                        Button {
                            store.createPlan()
                        } label: {
                            Label("生成新计划", systemImage: "doc.text.magnifyingglass")
                        }
                        .help("生成计划")
                        .accessibilityLabel("生成计划")
                        .disabled(isExecuting)
                    }
                }
        }
        .onChange(of: store.pendingPlan) { pendingPlan in
            if pendingPlan != nil {
                selection = .planReview
            }
        }
        .frame(minWidth: 860, idealWidth: 980, minHeight: 560, idealHeight: 660)
    }

    @ViewBuilder
    private var detailView: some View {
        switch selection ?? .overview {
        case .overview:
            OverviewView(store: store) {
                selection = .planReview
            }
        case .planReview:
            PlanReviewView(store: store)
        case .activity:
            ActivityView(store: store)
        case .settings:
            ConfigurationView(controller: runtime, updater: updater)
        }
    }

    private var isExecuting: Bool {
        store.isBusy
    }
}

private struct OverviewView: View {
    @ObservedObject var store: PhotoCenterStore
    let onOpenPlan: () -> Void

    var body: some View {
        Form {
            if store.photosPermissionDenied {
                Section("权限提示") {
                    VStack(alignment: .leading, spacing: 8) {
                        Label("无法读取 Photos", systemImage: "lock.trianglebadge.exclamationmark")
                            .font(.headline)
                            .foregroundStyle(.red)
                        Text("macOS 尚未授权 Photo Steward 读取照片，因此不能生成新计划。")
                            .foregroundStyle(.secondary)
                        HStack {
                            Button("打开照片权限", systemImage: "gear") {
                                store.openPhotosPermissionSettings()
                            }
                            Button("重试", systemImage: "arrow.clockwise") {
                                store.refresh()
                            }
                            .disabled(store.isBusy)
                        }
                        .controlSize(.small)
                    }
                }
            }

            if let notice = store.planNotice {
                Section("注意事项") {
                    Label(notice, systemImage: "exclamationmark.triangle.fill")
                        .foregroundStyle(.orange)
                    if store.pendingPlan != nil {
                        Text("已有计划仍可在“待审计划”中查看；修复权限后，点击右上角“生成新计划”获取最新差额。")
                            .font(.callout)
                            .foregroundStyle(.secondary)
                    }
                }
            }

            Section("服务状态") {
                LabeledContent("运行状态") {
                    HStack(spacing: 6) {
                        Circle()
                            .fill(store.statusColor)
                            .frame(width: 7, height: 7)
                        Text(store.health.displayName)
                            .foregroundStyle(.secondary)
                    }
                }
                LabeledContent("最近成功", value: recentSuccess)
            }

            Section("待审计划") {
                if store.pendingPlan != nil {
                    LabeledContent("将镜像到 NAS") {
                        Text("\(store.pendingMirrorCount) 个资源")
                            .monospacedDigit()
                    }
                    LabeledContent("将移入隔离池") {
                        Text("\(store.pendingDeleteCount) 个文件")
                            .monospacedDigit()
                    }
                    LabeledContent("预计数据量") {
                        Text(byteCount)
                            .monospacedDigit()
                            .foregroundStyle(.secondary)
                    }
                    HStack {
                        Spacer()
                        Button("查看待审计划", systemImage: "doc.text.magnifyingglass") {
                            onOpenPlan()
                        }
                        .buttonStyle(.borderedProminent)
                        .controlSize(.small)
                    }
                } else {
                    Text("当前没有待审计划。")
                        .foregroundStyle(.secondary)
                }
            }

            Section("状态说明") {
                if store.isBusy {
                    ProgressView(store.message.isEmpty ? "正在更新照片中心" : store.message)
                        .controlSize(.small)
                } else {
                    Text(store.message)
                        .foregroundStyle(.secondary)
                }
            }
        }
        .formStyle(.grouped)
    }

    private var recentSuccess: String {
        store.plan?.lastSuccessAtDisplay ?? "暂无成功记录"
    }

    private var byteCount: String {
        store.pendingBytesDisplay
    }
}

private struct PhotoSidebarFooterModifier: ViewModifier {
    @ObservedObject var updater: AppUpdater
    let onOpenSettings: () -> Void

    private var footerContent: some View {
        VStack(alignment: .leading, spacing: 8) {
            OPLMenuBarUpdateBanner(updater: updater)

            HStack(spacing: 6) {
                Text(updater.currentVersionLabel)
                    .font(.caption2)
                    .monospacedDigit()
                    .foregroundStyle(.tertiary)

                Spacer(minLength: 4)

                if #available(macOS 14.0, *) {
                    SettingsLink {
                        Image(systemName: "gearshape")
                            .font(.caption)
                    }
                    .buttonStyle(.borderless)
                    .foregroundStyle(.secondary)
                    .help("打开设置（⌘,）")
                } else {
                    Button(action: onOpenSettings) {
                        Image(systemName: "gearshape")
                            .font(.caption)
                    }
                    .buttonStyle(.borderless)
                    .foregroundStyle(.secondary)
                    .help("打开设置")
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(.horizontal, 12)
        .padding(.vertical, 8)
    }

    @ViewBuilder
    func body(content: Content) -> some View {
        #if compiler(>=6.2)
        if #available(macOS 26.0, *) {
            content.safeAreaBar(edge: .bottom, alignment: .leading, spacing: 0) {
                footerContent
            }
        } else {
            content.safeAreaInset(edge: .bottom, spacing: 0) {
                footerContent
                    .background(.bar)
                    .overlay(alignment: .top) { Divider() }
            }
        }
        #else
        content.safeAreaInset(edge: .bottom, spacing: 0) {
            footerContent
                .background(.bar)
                .overlay(alignment: .top) { Divider() }
        }
        #endif
    }
}
