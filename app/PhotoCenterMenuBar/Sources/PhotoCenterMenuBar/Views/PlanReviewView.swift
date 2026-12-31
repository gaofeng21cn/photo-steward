import AppKit
import ImageIO
import Photos
import SwiftUI

struct PlanReviewView: View {
    @ObservedObject var store: PhotoCenterStore

    var body: some View {
        if store.pendingPlan == nil && !store.photosPermissionDenied {
            emptyState
        } else {
            Form {
                if store.photosPermissionDenied {
                    Section("权限提示") {
                        PhotosPermissionBanner(store: store)
                    }
                }

                if let planPath = store.pendingPlan {
                    Section {
                        LabeledContent("计划标识") {
                            Text(planID(for: planPath))
                                .font(.caption.monospaced())
                                .foregroundStyle(.secondary)
                                .textSelection(.enabled)
                        }
                        LabeledContent("将镜像到 NAS") {
                            Text(
                                "\(store.pendingMirrorCount) 项 · " +
                                ByteCountFormatter.string(
                                    fromByteCount: Int64(store.plan?.summary?.mirrorBytes ?? 0),
                                    countStyle: .file
                                )
                            )
                            .monospacedDigit()
                        }
                        LabeledContent("将移入隔离池") {
                            Text(
                                "\(store.pendingDeleteCount) 项 · " +
                                ByteCountFormatter.string(
                                    fromByteCount: Int64(store.plan?.summary?.deleteBytes ?? 0),
                                    countStyle: .file
                                )
                            )
                            .monospacedDigit()
                        }
                        LabeledContent("NAS 净空间差额") {
                            let mirrorB = Int64(store.plan?.summary?.mirrorBytes ?? 0)
                            let deleteB = Int64(store.plan?.summary?.deleteBytes ?? 0)
                            let deltaB = mirrorB - deleteB
                            let prefix = deltaB >= 0 ? "+" : "-"
                            Text("\(prefix)\(ByteCountFormatter.string(fromByteCount: abs(deltaB), countStyle: .file))（不含隔离池释放前暂存）")
                                .monospacedDigit()
                                .foregroundStyle(deltaB >= 0 ? Color.primary : Color.orange)
                        }
                        LabeledContent("审核状态") {
                            HStack(spacing: 6) {
                                Circle()
                                    .fill(unresolvedCount == 0 ? Color.green : Color.red)
                                    .frame(width: 7, height: 7)
                                Text(unresolvedCount == 0 ? "可以审核执行" : "存在 \(unresolvedCount) 项未解析，已阻塞")
                                    .foregroundStyle(unresolvedCount == 0 ? Color.secondary : Color.red)
                            }
                        }

                        if let details = store.planDetails {
                            reviewFooter(planID: details.planID)
                        } else {
                            ProgressView("正在读取待审文件明细…")
                                .controlSize(.small)
                        }
                    } header: {
                        Text("计划摘要")
                    } footer: {
                        Text("iCloud Photos 为唯一权威来源；执行计划仅更新 NAS 镜像与软删除隔离池，绝不修改 iCloud Photos。")
                    }

                    if let details = store.planDetails {
                        if !details.mirrorItems.isEmpty {
                            Section("镜像明细（iCloud Photos → NAS，共 \(details.mirrorItems.count) 项）") {
                                ForEach(details.mirrorItems) { item in
                                    PlanItemRow(item: item, siblingItems: details.mirrorItems)
                                }
                            }
                        }

                        if !details.quarantineItems.isEmpty {
                            Section("隔离明细（仅在 NAS → 移入隔离池，共 \(details.quarantineItems.count) 项）") {
                                ForEach(details.quarantineItems) { item in
                                    PlanItemRow(item: item, siblingItems: details.quarantineItems)
                                }
                            }
                        }
                    }
                }
            }
            .formStyle(.grouped)
        }
    }

    @ViewBuilder
    private func reviewFooter(planID: String) -> some View {
        HStack {
            Text("已加载 \(store.planDetails?.items.count ?? 0) 项明细")
                .font(.caption)
                .foregroundStyle(.secondary)

            Spacer()

            Button("刷新计划") {
                store.refresh()
            }
            .controlSize(.small)
            .disabled(store.isBusy)

            Button("确认并执行此计划", role: .destructive) {
                store.showApplyConfirmation = true
            }
            .buttonStyle(.borderedProminent)
            .controlSize(.small)
            .disabled(store.isBusy || unresolvedCount > 0 || !store.hasReviewablePlan)
            .confirmationDialog(
                "确认执行这份计划？",
                isPresented: $store.showApplyConfirmation,
                titleVisibility: .visible
            ) {
                Button("确认执行", role: .destructive) {
                    store.applyPendingPlan()
                }
                Button("取消", role: .cancel) {}
            } message: {
                Text(
                    "计划 \(planID) 将镜像 \(store.pendingMirrorCount) 项，" +
                        "并将 \(store.pendingDeleteCount) 项 NAS-only 文件移入隔离池。不会直接删除。"
                )
            }
        }
    }

    private var unresolvedCount: Int {
        store.plan?.summary?.unresolvedCount ?? 0
    }

    private var emptyState: some View {
        VStack(spacing: 10) {
            Image(systemName: "checkmark.circle")
                .font(.largeTitle)
                .foregroundStyle(.secondary)
            Text("没有待审计划")
                .font(.headline)
            Text("状态正常。需要检查差额时，点击右上角的“生成新计划”。")
                .foregroundStyle(.secondary)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
    }

    private func planID(for path: String) -> String {
        URL(fileURLWithPath: path).lastPathComponent
    }
}

private struct PlanItemRow: View {
    let item: PhotoCenterPlanItem
    let siblingItems: [PhotoCenterPlanItem]
    @State private var showingPreview = false
    @StateObject private var previewLoader: PhotoPreviewLoader

    init(item: PhotoCenterPlanItem, siblingItems: [PhotoCenterPlanItem] = []) {
        self.item = item
        self.siblingItems = siblingItems.isEmpty ? [item] : siblingItems
        _previewLoader = StateObject(wrappedValue: PhotoPreviewLoader(item: item))
    }

    private var formatTag: String {
        let ext = URL(fileURLWithPath: item.originalFilename).pathExtension.uppercased()
        return ext.isEmpty ? "ASSET" : ext
    }

    var body: some View {
        HStack(alignment: .top, spacing: 12) {
            Button {
                showingPreview = true
            } label: {
                HStack(alignment: .top, spacing: 12) {
                    PlanItemThumbnail(item: item, loader: previewLoader)

                    VStack(alignment: .leading, spacing: 5) {
                        HStack(spacing: 8) {
                            Text(item.originalFilename)
                                .font(.body.weight(.medium))
                                .lineLimit(1)
                            Text(formatTag)
                                .font(.system(size: 10, weight: .semibold, design: .monospaced))
                                .padding(.horizontal, 5.5)
                                .padding(.vertical, 1.5)
                                .background(.quaternary, in: Capsule())
                                .foregroundStyle(.secondary)
                            HStack(spacing: 5) {
                                Circle()
                                    .fill(item.action == .mirror ? Color.accentColor : Color.orange)
                                    .frame(width: 6, height: 6)
                                Text(item.action.title)
                                    .font(.caption)
                                    .foregroundStyle(.secondary)
                            }
                        }

                        Text(item.relativePath)
                            .font(.system(.callout, design: .monospaced))
                            .foregroundStyle(.secondary)
                            .lineLimit(2)
                            .textSelection(.enabled)

                        HStack(spacing: 12) {
                            Label(
                                ByteCountFormatter.string(
                                    fromByteCount: Int64(item.bytes),
                                    countStyle: .file
                                ),
                                systemImage: "doc"
                            )
                            .monospacedDigit()
                            if let img = previewLoader.image {
                                Label("\(Int(img.size.width))×\(Int(img.size.height))", systemImage: "viewfinder")
                                    .monospacedDigit()
                            }
                            if item.action == .quarantine {
                                Label("NAS-only", systemImage: "externaldrive")
                            } else {
                                Label("iCloud Photos", systemImage: "icloud")
                            }
                        }
                        .font(.caption)
                        .foregroundStyle(.secondary)

                        DisclosureGroup("查看 SHA-256") {
                            Text(item.sha256)
                                .font(.system(.caption2, design: .monospaced))
                                .textSelection(.enabled)
                                .foregroundStyle(.secondary)
                                .padding(.top, 2)
                        }
                        .font(.caption)
                    }

                    Spacer(minLength: 8)
                }
            }
            .buttonStyle(.plain)
            .help("查看照片预览和完整信息")

            if let sourcePath = item.sourcePath {
                Button {
                    NSWorkspace.shared.selectFile(sourcePath, inFileViewerRootedAtPath: "")
                } label: {
                    Image(systemName: "arrow.up.forward.app")
                }
                .buttonStyle(.borderless)
                .help("在 Finder 中查看")
                .accessibilityLabel("在 Finder 中查看")
            }
        }
        .sheet(isPresented: $showingPreview) {
            PlanItemPreview(initialItem: item, items: siblingItems)
        }
        .padding(.vertical, 4)
    }
}

private struct PlanItemThumbnail: View {
    let item: PhotoCenterPlanItem
    @ObservedObject var loader: PhotoPreviewLoader

    var body: some View {
        ZStack {
            RoundedRectangle(cornerRadius: 7)
                .fill(.quaternary)

            if let image = loader.image {
                Image(nsImage: image)
                    .resizable()
                    .scaledToFill()
            } else if loader.isLoading {
                ProgressView()
            } else {
                Image(systemName: item.action == .quarantine ? "photo" : "icloud")
                    .font(.title3)
                    .foregroundStyle(.secondary)
            }
        }
        .frame(width: 76, height: 76)
        .clipShape(RoundedRectangle(cornerRadius: 7))
        .overlay {
            RoundedRectangle(cornerRadius: 7)
                .stroke(.separator, lineWidth: 0.5)
        }
        .onAppear {
            loader.load(targetSize: CGSize(width: 180, height: 180))
        }
    }
}

private struct PlanItemPreview: View {
    let items: [PhotoCenterPlanItem]
    @State private var currentIndex: Int
    @StateObject private var loader: PhotoPreviewLoader
    @Environment(\.dismiss) private var dismiss

    init(initialItem: PhotoCenterPlanItem, items: [PhotoCenterPlanItem]) {
        let list = items.isEmpty ? [initialItem] : items
        let idx = list.firstIndex(where: { $0.id == initialItem.id }) ?? 0
        self.items = list
        _currentIndex = State(initialValue: idx)
        _loader = StateObject(wrappedValue: PhotoPreviewLoader(item: list[idx]))
    }

    private var item: PhotoCenterPlanItem {
        items[min(max(0, currentIndex), items.count - 1)]
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            HStack {
                VStack(alignment: .leading, spacing: 5) {
                    HStack(spacing: 8) {
                        Text(item.originalFilename)
                            .font(.title3.weight(.semibold))
                        if items.count > 1 {
                            Text("\(currentIndex + 1) / \(items.count)")
                                .font(.caption.monospacedDigit())
                                .padding(.horizontal, 7)
                                .padding(.vertical, 2)
                                .background(.quaternary, in: Capsule())
                                .foregroundStyle(.secondary)
                        }
                    }
                    HStack(spacing: 6) {
                        Circle()
                            .fill(item.action == .mirror ? Color.accentColor : Color.orange)
                            .frame(width: 7, height: 7)
                        Text(item.action.title)
                            .foregroundStyle(.secondary)
                        if let img = loader.image {
                            Text("· \(Int(img.size.width))×\(Int(img.size.height)) px")
                                .font(.caption.monospacedDigit())
                                .foregroundStyle(.secondary)
                        }
                    }
                }
                Spacer()
                if items.count > 1 {
                    HStack(spacing: 6) {
                        Button {
                            step(by: -1)
                        } label: {
                            Image(systemName: "chevron.left")
                        }
                        .buttonStyle(.bordered)
                        .controlSize(.small)
                        .disabled(currentIndex <= 0)
                        .keyboardShortcut(.leftArrow, modifiers: [])
                        .help("上一项 (←)")

                        Button {
                            step(by: 1)
                        } label: {
                            Image(systemName: "chevron.right")
                        }
                        .buttonStyle(.bordered)
                        .controlSize(.small)
                        .disabled(currentIndex + 1 >= items.count)
                        .keyboardShortcut(.rightArrow, modifiers: [])
                        .help("下一项 (→)")
                    }
                }
                Button("关闭", systemImage: "xmark") {
                    dismiss()
                }
                .buttonStyle(.borderless)
                .keyboardShortcut(.cancelAction)
                .accessibilityLabel("关闭预览")
            }

            ZStack {
                RoundedRectangle(cornerRadius: 10, style: .continuous)
                    .fill(.quaternary)
                if let image = loader.image {
                    Image(nsImage: image)
                        .resizable()
                        .scaledToFit()
                        .padding(8)
                } else if loader.isLoading {
                    ProgressView("正在读取预览...")
                } else {
                    VStack(spacing: 8) {
                        Image(systemName: "exclamationmark.triangle")
                            .font(.largeTitle)
                            .foregroundStyle(.secondary)
                        Text(loader.errorMessage ?? "暂时无法读取预览")
                            .foregroundStyle(.secondary)
                        HStack {
                            Button("重试", systemImage: "arrow.clockwise") {
                                loader.reload(targetSize: CGSize(width: 1600, height: 1600))
                            }
                            if item.sourcePath != nil {
                                Button("在 Finder 中查看", systemImage: "arrow.up.forward.app") {
                                    revealSource()
                                }
                            }
                        }
                        .buttonStyle(.bordered)
                        Text(item.action == .mirror ? "请确认 Photo Steward 已获得 Photos 权限，且原图已下载到本机。" : "文件仍可在 Finder 中查看。")
                            .font(.callout)
                            .foregroundStyle(.secondary)
                    }
                }
            }
            .frame(minWidth: 520, minHeight: 330)
            .id(item.id)

            VStack(alignment: .leading, spacing: 7) {
                LabeledContent("目标路径", value: item.relativePath)
                LabeledContent(
                    "文件大小",
                    value: ByteCountFormatter.string(
                        fromByteCount: Int64(item.bytes),
                        countStyle: .file
                    )
                )
                LabeledContent("SHA-256", value: item.sha256)
                    .textSelection(.enabled)
            }
            .font(.callout)
            .textSelection(.enabled)
        }
        .padding(22)
        .frame(minWidth: 620, minHeight: 510)
        .onAppear {
            loader.load(targetSize: CGSize(width: 1600, height: 1600))
        }
    }

    private func step(by delta: Int) {
        let next = currentIndex + delta
        guard next >= 0 && next < items.count else { return }
        currentIndex = next
        loader.switchItem(to: items[next], targetSize: CGSize(width: 1600, height: 1600))
    }

    private func revealSource() {
        guard let sourcePath = item.sourcePath else { return }
        NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: sourcePath)])
    }
}

private final class PhotoPreviewLoader: ObservableObject {
    @Published private(set) var image: NSImage?
    @Published private(set) var isLoading = false
    @Published private(set) var errorMessage: String?

    private var item: PhotoCenterPlanItem
    private var loadedMaxPixelSize = 0
    private var requestedMaxPixelSize = 0
    private var requestGeneration = 0
    private var imageRequestID = PHInvalidImageRequestID
    private var timeoutWorkItem: DispatchWorkItem?

    init(item: PhotoCenterPlanItem) {
        self.item = item
    }

    func switchItem(to newItem: PhotoCenterPlanItem, targetSize: CGSize) {
        guard newItem.id != item.id else {
            load(targetSize: targetSize)
            return
        }
        cancelOutstandingRequest()
        requestGeneration += 1
        self.item = newItem
        self.image = nil
        self.errorMessage = nil
        self.isLoading = false
        self.loadedMaxPixelSize = 0
        self.requestedMaxPixelSize = 0
        load(targetSize: targetSize)
    }

    func load(targetSize: CGSize) {
        let maxPixelSize = max(1, Int(max(targetSize.width, targetSize.height)))
        requestedMaxPixelSize = max(requestedMaxPixelSize, maxPixelSize)
        guard errorMessage == nil,
              !isLoading,
              image == nil || maxPixelSize > loadedMaxPixelSize
        else {
            return
        }

        cancelOutstandingRequest()
        requestGeneration += 1
        let generation = requestGeneration
        isLoading = true
        errorMessage = nil
        let requestSize = requestedMaxPixelSize

        if let sourcePath = item.sourcePath {
            scheduleTimeout(
                generation: generation,
                loadedSize: requestSize,
                seconds: 20,
                message: "预览读取超时。请检查文件是否仍可访问后重试。"
            )
            DispatchQueue.global(qos: .userInitiated).async { [weak self] in
                let image = Self.imageFromFile(path: sourcePath, maxPixelSize: requestSize)
                self?.finish(
                    generation: generation,
                    image: image,
                    error: image == nil ? "无法读取文件或解码照片格式。" : nil,
                    loadedSize: requestSize
                )
            }
            return
        }

        guard let localIdentifier = item.assetLocalIdentifier else {
            finish(
                generation: generation,
                image: nil,
                error: "计划没有可用的照片来源。",
                loadedSize: requestSize
            )
            return
        }

        scheduleTimeout(
            generation: generation,
            loadedSize: requestSize,
            seconds: 60,
            message: "等待 Photos 授权超时。请确认系统权限提示后重试。"
        )
        requestPhotosAccess(
            localIdentifier: localIdentifier,
            requestSize: requestSize,
            generation: generation
        )
    }

    func reload(targetSize: CGSize) {
        cancelOutstandingRequest()
        requestGeneration += 1
        image = nil
        loadedMaxPixelSize = 0
        requestedMaxPixelSize = 0
        isLoading = false
        errorMessage = nil
        load(targetSize: targetSize)
    }

    private func requestPhotosAccess(
        localIdentifier: String,
        requestSize: Int,
        generation: Int
    ) {
        PhotosAuthorizationCoordinator.request { [weak self] status in
            guard let self, generation == self.requestGeneration else { return }
            switch status {
            case .authorized, .limited:
                self.requestPhotosImage(
                    localIdentifier: localIdentifier,
                    requestSize: requestSize,
                    generation: generation
                )
            case .denied:
                self.finish(
                    generation: generation,
                    image: nil,
                    error: "Photo Steward 的 Photos 读取权限已关闭。请在系统设置中允许后重试。",
                    loadedSize: requestSize
                )
            case .restricted:
                self.finish(
                    generation: generation,
                    image: nil,
                    error: "这台 Mac 限制了 Photos 访问，无法读取预览。",
                    loadedSize: requestSize
                )
            case .notDetermined:
                self.finish(
                    generation: generation,
                    image: nil,
                    error: "Photo Steward 没有 Photos 读取权限。请在系统设置中允许后重试。",
                    loadedSize: requestSize
                )
            @unknown default:
                self.finish(
                    generation: generation,
                    image: nil,
                    error: "无法确认 Photos 访问权限。",
                    loadedSize: requestSize
                )
            }
        }
    }

    private func requestPhotosImage(
        localIdentifier: String,
        requestSize: Int,
        generation: Int
    ) {
        guard generation == requestGeneration else { return }
        scheduleTimeout(
            generation: generation,
            loadedSize: requestSize,
            seconds: 20,
            message: "预览读取超时。请检查 Photos 权限或网络后重试。"
        )
        let assets = PHAsset.fetchAssets(withLocalIdentifiers: [localIdentifier], options: nil)
        guard let asset = assets.firstObject else {
            finish(
                generation: generation,
                image: nil,
                error: "在本机 Photos 中找不到这项资产。",
                loadedSize: requestSize
            )
            return
        }

        let options = PHImageRequestOptions()
        options.deliveryMode = .opportunistic
        options.resizeMode = .fast
        options.isNetworkAccessAllowed = true
        imageRequestID = PHImageManager.default().requestImage(
            for: asset,
            targetSize: CGSize(width: requestSize, height: requestSize),
            contentMode: .aspectFit,
            options: options
        ) { [weak self] image, info in
            let isDegraded = (info?[PHImageResultIsDegradedKey] as? Bool) ?? false
            if let image, isDegraded {
                self?.publishPreview(image, generation: generation)
            } else if let image {
                self?.finish(
                    generation: generation,
                    image: image,
                    error: nil,
                    loadedSize: requestSize
                )
            } else if let error = info?[PHImageErrorKey] as? Error {
                self?.finish(
                    generation: generation,
                    image: nil,
                    error: error.localizedDescription,
                    loadedSize: requestSize
                )
            } else if (info?[PHImageCancelledKey] as? Bool) == true {
                self?.finish(
                    generation: generation,
                    image: nil,
                    error: "预览读取已取消。",
                    loadedSize: requestSize
                )
            } else if !isDegraded && image == nil {
                self?.finish(
                    generation: generation,
                    image: nil,
                    error: "Photos 没有返回可显示的预览。",
                    loadedSize: requestSize
                )
            }
        }
    }

    private func publishPreview(_ image: NSImage, generation: Int) {
        DispatchQueue.main.async { [weak self] in
            guard let self, generation == self.requestGeneration else { return }
            self.image = image
        }
    }

    private func scheduleTimeout(
        generation: Int,
        loadedSize: Int,
        seconds: TimeInterval,
        message: String
    ) {
        timeoutWorkItem?.cancel()
        let workItem = DispatchWorkItem { [weak self] in
            self?.finish(
                generation: generation,
                image: nil,
                error: message,
                loadedSize: loadedSize
            )
        }
        timeoutWorkItem = workItem
        DispatchQueue.main.asyncAfter(deadline: .now() + seconds, execute: workItem)
    }

    private func finish(
        generation: Int,
        image: NSImage?,
        error: String?,
        loadedSize: Int
    ) {
        DispatchQueue.main.async { [weak self] in
            guard let self, generation == self.requestGeneration else { return }
            self.timeoutWorkItem?.cancel()
            self.timeoutWorkItem = nil
            if self.imageRequestID != PHInvalidImageRequestID {
                PHImageManager.default().cancelImageRequest(self.imageRequestID)
                self.imageRequestID = PHInvalidImageRequestID
            }
            self.isLoading = false
            let requestedSize = self.requestedMaxPixelSize
            let shouldLoadLargerImage = image != nil && requestedSize > loadedSize
            if let resolvedImage = image ?? self.image {
                self.image = resolvedImage
                self.loadedMaxPixelSize = loadedSize
                self.errorMessage = nil
            } else {
                self.errorMessage = error ?? "暂时无法读取预览。"
            }
            self.requestGeneration += 1

            if shouldLoadLargerImage {
                self.load(targetSize: CGSize(width: requestedSize, height: requestedSize))
            }
        }
    }

    private func cancelOutstandingRequest() {
        timeoutWorkItem?.cancel()
        timeoutWorkItem = nil
        if imageRequestID != PHInvalidImageRequestID {
            PHImageManager.default().cancelImageRequest(imageRequestID)
            imageRequestID = PHInvalidImageRequestID
        }
    }

    deinit {
        timeoutWorkItem?.cancel()
        if imageRequestID != PHInvalidImageRequestID {
            PHImageManager.default().cancelImageRequest(imageRequestID)
        }
    }

    private static func imageFromFile(path: String, maxPixelSize: Int) -> NSImage? {
        let url = URL(fileURLWithPath: path)
        guard let data = try? Data(contentsOf: url, options: .mappedIfSafe), !data.isEmpty else {
            return nil
        }

        if let source = CGImageSourceCreateWithData(data as CFData, nil) {
            let options: [CFString: Any] = [
                kCGImageSourceCreateThumbnailFromImageAlways: true,
                kCGImageSourceCreateThumbnailWithTransform: true,
                kCGImageSourceThumbnailMaxPixelSize: maxPixelSize
            ]
            if let thumbnail = CGImageSourceCreateThumbnailAtIndex(source, 0, options as CFDictionary) {
                return NSImage(cgImage: thumbnail, size: .zero)
            }
        }

        return NSImage(data: data)
    }
}

private enum PhotosAuthorizationCoordinator {
    private static var isRequesting = false
    private static var completions: [(PHAuthorizationStatus) -> Void] = []

    static func request(completion: @escaping (PHAuthorizationStatus) -> Void) {
        dispatchPrecondition(condition: .onQueue(.main))
        let status = PHPhotoLibrary.authorizationStatus(for: .readWrite)
        guard status == .notDetermined else {
            completion(status)
            return
        }

        completions.append(completion)
        guard !isRequesting else { return }
        isRequesting = true

        PHPhotoLibrary.requestAuthorization(for: .readWrite) { status in
            DispatchQueue.main.async {
                let pendingCompletions = completions
                completions.removeAll()
                isRequesting = false
                pendingCompletions.forEach { $0(status) }
            }
        }
    }
}

private struct PhotosPermissionBanner: View {
    @ObservedObject var store: PhotoCenterStore

    var body: some View {
        HStack(alignment: .top, spacing: 10) {
            Image(systemName: "lock.trianglebadge.exclamationmark")
                .foregroundStyle(.red)
            VStack(alignment: .leading, spacing: 5) {
                Text("无法读取 Photos")
                    .font(.headline)
                Text("macOS 没有允许 Photo Steward 读取照片，因此不能生成新计划。待审计划仍可查看；允许权限后再重试。")
                    .font(.callout)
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
            Spacer()
        }
        .padding(.vertical, 4)
    }
}
