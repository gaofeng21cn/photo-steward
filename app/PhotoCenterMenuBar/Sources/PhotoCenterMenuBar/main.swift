import OPLMacMenuBarKit
import SwiftUI

private struct MenuBarStatusIcon: View {
    let health: PhotoCenterHealth

    var body: some View {
        ZStack(alignment: .topTrailing) {
            Image(systemName: "photo.on.rectangle.angled")
                .font(.system(size: 14, weight: .medium))

            if let badgeSymbol {
                Image(systemName: badgeSymbol)
                    .font(.system(size: badgeSize, weight: .bold))
                    .offset(x: 3, y: -2)
            }
        }
        .symbolRenderingMode(.monochrome)
        .frame(width: 20, height: 16)
        .accessibilityElement(children: .ignore)
    }

    private var badgeSymbol: String? {
        switch health {
        case .healthy:
            return nil
        case .attention:
            return "circle.fill"
        case .error:
            return "exclamationmark.circle.fill"
        case .unknown:
            return "circle"
        }
    }

    private var badgeSize: CGFloat {
        health == .error ? 7 : 5
    }
}

struct PhotoCenterApp: App {
    @StateObject private var store = PhotoCenterStore(autoRefresh: false)
    @StateObject private var runtime = PhotoStewardRuntimeController()
    @StateObject private var updater = AppUpdater()

    var body: some Scene {
        Window("Photo Steward", id: ControlCenterView.windowID) {
            rootView
        }
        .defaultSize(width: 960, height: 640)
        .windowToolbarStyle(.unified)
        .commands {
            CommandGroup(after: .appInfo) {
                Button("检查更新…") {
                    updater.checkForUpdates()
                }
                .disabled(!updater.canCheckForUpdates)

                Divider()

                Button("刷新状态") {
                    store.refresh()
                }
                .keyboardShortcut("r", modifiers: .command)
                .disabled(store.isBusy)

                Button("生成计划") {
                    store.createPlan()
                }
                .keyboardShortcut("p", modifiers: .command)
                .disabled(store.isBusy)
            }
        }

        MenuBarExtra {
            Group {
                if runtime.isReady {
                    MenuBarPopover(store: store, updater: updater)
                } else {
                    SetupView(controller: runtime) {
                        store.refresh()
                    }
                }
            }
            .oplMenuBarSurface()
        } label: {
            OPLMenuBarBadgedLabel(hasUpdate: updater.hasAvailableUpdate) {
                MenuBarStatusIcon(health: store.health)
            }
            .accessibilityLabel(updater.tooltip(base: "Photo Steward：\(store.health.displayName)"))
        }
        .menuBarExtraStyle(.window)

        Settings {
            ConfigurationView(controller: runtime, updater: updater)
                .frame(minWidth: 640, minHeight: 460)
        }
    }

    @ViewBuilder
    private var rootView: some View {
        if runtime.isReady {
            ControlCenterView(store: store, runtime: runtime, updater: updater)
                .onAppear {
                    if store.bundle.jobs.isEmpty {
                        store.refresh()
                    }
                }
        } else {
            SetupView(controller: runtime) {
                store.refresh()
            }
        }
    }
}

PhotoCenterApp.main()
