import AppKit
import OPLMacMenuBarKit
import SwiftUI

struct MenuBarPopover: View {
    @ObservedObject var store: PhotoCenterStore
    @ObservedObject var updater: AppUpdater

    @Environment(\.openWindow) private var openWindow

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            OPLMenuBarHeader(
                title: "Photo Steward",
                subtitle: healthTitle,
                statusColor: store.statusColor
            ) {
                Image(systemName: store.statusSymbol)
                    .font(.system(size: 16, weight: .semibold))
                    .foregroundStyle(store.statusColor)
                    .frame(width: OPLMenuBarStyle.appIconSize, height: OPLMenuBarStyle.appIconSize)
                    .background(.quaternary.opacity(0.6), in: RoundedRectangle(cornerRadius: 8, style: .continuous))
                    .accessibilityHidden(true)
            } trailing: {
                HStack(spacing: 4) {
                    Button {
                        store.refresh()
                    } label: {
                        Image(systemName: "arrow.clockwise")
                            .font(.system(size: 14, weight: .medium))
                            .frame(width: 24, height: 24)
                            .contentShape(Rectangle())
                    }
                    .buttonStyle(.borderless)
                    .foregroundStyle(.secondary)
                    .help("刷新状态")
                    .accessibilityLabel("刷新状态")
                    .disabled(isExecuting)

                    Button {
                        store.createPlan()
                    } label: {
                        Image(systemName: "doc.text.magnifyingglass")
                            .font(.system(size: 14, weight: .medium))
                            .frame(width: 24, height: 24)
                            .contentShape(Rectangle())
                    }
                    .buttonStyle(.borderless)
                    .foregroundStyle(.secondary)
                    .help("生成计划")
                    .accessibilityLabel("生成计划")
                    .disabled(isExecuting)
                }
            }

            Divider()

            VStack(alignment: .leading, spacing: 10) {
                summaryRow("最近成功", value: recentSuccess)
                summaryRow("待审计划", value: pendingSummary)

                if isExecuting {
                    ProgressView(executionMessage)
                        .controlSize(.small)
                        .lineLimit(1)
                }

                if !store.message.isEmpty {
                    Text(store.message)
                        .font(.caption)
                        .foregroundStyle(.secondary)
                        .lineLimit(2)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            .padding(OPLMenuBarStyle.sectionPadding)

            Divider()

            OPLMenuBarFooter(
                updater: updater,
                appName: "Photo Steward",
                onQuit: { NSApplication.shared.terminate(nil) }
            ) {
                Button("打开控制台", systemImage: "macwindow") {
                    openWindow(id: ControlCenterView.windowID)
                }
                .buttonStyle(.bordered)
                .controlSize(.small)
            }
        }
        .frame(width: OPLMenuBarStyle.defaultWidth)
        .fixedSize(horizontal: false, vertical: true)
    }

    private var isExecuting: Bool {
        store.isBusy
    }

    private var healthTitle: String {
        store.health.displayName
    }

    private var recentSuccess: String {
        store.plan?.lastSuccessAtDisplay ?? "暂无成功记录"
    }

    private var pendingSummary: String {
        guard store.pendingPlan != nil else {
            return "当前没有待审计划"
        }

        let changes = store.pendingMirrorCount + store.pendingDeleteCount
        return "\(changes) 项变更，待审核"
    }

    private var executionMessage: String {
        store.message.isEmpty ? "正在更新照片中心" : store.message
    }

    @ViewBuilder
    private func summaryRow(_ title: String, value: String) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 12) {
            Text(title)
                .foregroundStyle(.secondary)
            Spacer(minLength: 12)
            Text(value)
                .multilineTextAlignment(.trailing)
                .lineLimit(2)
        }
        .font(.callout)
    }
}
