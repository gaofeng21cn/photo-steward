import Darwin
import Foundation
import Photos

private let mediaTypeImage = 1
private let mediaTypeVideo = 2
private let mediaSubtypePhotoLive = 8

private let resourceTypePhoto = 1
private let resourceTypeVideo = 2
private let resourceTypePairedVideo = 9

private struct ResourceDescriptorPayload: Encodable {
    let asset_local_identifier: String
    let asset_uuid: String
    let media_type: Int
    let media_subtypes: Int
    let creation_date: String?
    let modification_date: String?
    let resource_index: Int
    let resource_type: Int
    let original_filename: String
    let uniform_type_identifier: String?
    let file_size: Int64?
    let local_path: String?
}

private struct ExportRequestItem: Decodable {
    let request_id: String
    let asset_local_identifier: String
    let resource_index: Int
    let output_path: String
}

private struct ExportResultItem: Encodable {
    let request_id: String
    let output_path: String?
    let error: String?
}

private struct AssetMetadataPayload: Encodable {
    let local_identifier: String
    let is_favorite: Bool
    let has_edited: Bool
    let edited_filename: String?
    let edited_file_size: Int64?
    let creation_date: String?
    let modification_date: String?
    let latitude: Double?
    let longitude: Double?
    let albums: [String]
}

private struct AlbumMetadataPayload: Encodable {
    let album_id: String
    let title: String
    let asset_uuids: [String]
}

private struct LibraryMetadataPayload: Encodable {
    let assets: [String: AssetMetadataPayload]
    let albums: [AlbumMetadataPayload]
}

private struct EditedExportRequestItem: Decodable {
    let request_id: String
    let asset_local_identifier: String
    let output_path: String
}

private func writeStderr(_ message: String) {
    if let data = (message + "\n").data(using: .utf8) {
        FileHandle.standardError.write(data)
    }
}

private func ensureAuthorized() -> Bool {
    var status = PHPhotoLibrary.authorizationStatus(for: .readWrite)
    if status == .notDetermined {
        let sem = DispatchSemaphore(value: 0)
        PHPhotoLibrary.requestAuthorization(for: .readWrite) { resolved in
            status = resolved
            sem.signal()
        }
        _ = sem.wait(timeout: .now() + 60)
    }
    if status == .authorized || status == .limited {
        return true
    }
    writeStderr("photos authorization unavailable: PHAuthorizationStatus=\(status.rawValue)")
    return false
}

private func isoString(_ date: Date?) -> String? {
    guard let date else { return nil }
    let formatter = ISO8601DateFormatter()
    formatter.formatOptions = [.withInternetDateTime]
    return formatter.string(from: date)
}

private func resourceFileSize(_ resource: PHAssetResource) -> Int64? {
    if resource.responds(to: NSSelectorFromString("fileSize")),
       let num = resource.value(forKey: "fileSize") as? NSNumber {
        let v = num.int64Value
        if v >= 0 { return v }
    }
    return nil
}

private func selectPrimaryResource(for asset: PHAsset, resources: [PHAssetResource]) -> PHAssetResource? {
    if asset.mediaType == .video {
        return resources.first(where: { $0.type == .video })
            ?? resources.first(where: { $0.type == .fullSizeVideo })
            ?? resources.first
    }
    return resources.first(where: { $0.type == .photo })
        ?? resources.first(where: { $0.type == .fullSizePhoto })
        ?? resources.first(where: { $0.type == .alternatePhoto })
        ?? resources.first
}

private func selectPairedLiveVideoResource(resources: [PHAssetResource]) -> PHAssetResource? {
    resources.first(where: { $0.type == .pairedVideo })
        ?? resources.first(where: { $0.type == .fullSizePairedVideo })
}

private func liveVideoFilename(stillFilename: String, resource: PHAssetResource?) -> String {
    if let resName = resource?.originalFilename, !resName.isEmpty {
        return resName
    }
    let stem = (stillFilename as NSString).deletingPathExtension
    return (stem.isEmpty ? stillFilename : stem) + ".MOV"
}

private func runList() -> Int32 {
    guard ensureAuthorized() else { return 2 }

    let fetchOptions = PHFetchOptions()
    fetchOptions.includeHiddenAssets = false
    fetchOptions.includeAssetSourceTypes = [.typeUserLibrary, .typeiTunesSynced]

    let assets = PHAsset.fetchAssets(with: fetchOptions)
    var items: [ResourceDescriptorPayload] = []
    items.reserveCapacity(assets.count)

    assets.enumerateObjects { asset, _, _ in
        if asset.mediaType != .image && asset.mediaType != .video {
            return
        }
        if asset.sourceType == .typeCloudShared {
            return
        }
        let localID = asset.localIdentifier
        let assetUUID = localID.split(separator: "/", maxSplits: 1).first.map(String.init) ?? localID
        let resources = PHAssetResource.assetResources(for: asset)
        guard let primary = selectPrimaryResource(for: asset, resources: resources) else {
            return
        }

        let created = isoString(asset.creationDate)
        let modified = isoString(asset.modificationDate)
        let primaryFilename = primary.originalFilename.isEmpty ? "\(assetUUID).bin" : primary.originalFilename
        let primarySize = resourceFileSize(primary)

        if asset.mediaType == .video {
            items.append(
                ResourceDescriptorPayload(
                    asset_local_identifier: localID,
                    asset_uuid: assetUUID,
                    media_type: mediaTypeVideo,
                    media_subtypes: 0,
                    creation_date: created,
                    modification_date: modified,
                    resource_index: 0,
                    resource_type: resourceTypeVideo,
                    original_filename: primaryFilename,
                    uniform_type_identifier: primary.uniformTypeIdentifier,
                    file_size: primarySize,
                    local_path: nil
                )
            )
            return
        }

        let isLive = asset.mediaSubtypes.contains(.photoLive)
        let subtypes = isLive ? mediaSubtypePhotoLive : 0
        items.append(
            ResourceDescriptorPayload(
                asset_local_identifier: localID,
                asset_uuid: assetUUID,
                media_type: mediaTypeImage,
                media_subtypes: subtypes,
                creation_date: created,
                modification_date: modified,
                resource_index: 0,
                resource_type: resourceTypePhoto,
                original_filename: primaryFilename,
                uniform_type_identifier: primary.uniformTypeIdentifier,
                file_size: primarySize,
                local_path: nil
            )
        )

        if isLive, let paired = selectPairedLiveVideoResource(resources: resources) {
            items.append(
                ResourceDescriptorPayload(
                    asset_local_identifier: localID,
                    asset_uuid: assetUUID,
                    media_type: mediaTypeImage,
                    media_subtypes: mediaSubtypePhotoLive,
                    creation_date: created,
                    modification_date: modified,
                    resource_index: 1,
                    resource_type: resourceTypePairedVideo,
                    original_filename: liveVideoFilename(stillFilename: primaryFilename, resource: paired),
                    uniform_type_identifier: paired.uniformTypeIdentifier.isEmpty
                        ? "com.apple.quicktime-movie"
                        : paired.uniformTypeIdentifier,
                    file_size: resourceFileSize(paired),
                    local_path: nil
                )
            )
        }
    }

    items.sort {
        if $0.asset_uuid != $1.asset_uuid { return $0.asset_uuid < $1.asset_uuid }
        return $0.resource_index < $1.resource_index
    }

    let encoder = JSONEncoder()
    guard let data = try? encoder.encode(items) else {
        writeStderr("failed to encode PhotoKit resource descriptors")
        return 1
    }
    FileHandle.standardOutput.write(data)
    FileHandle.standardOutput.write(Data("\n".utf8))
    return 0
}

private func selectEditedResource(for asset: PHAsset, resources: [PHAssetResource]) -> PHAssetResource? {
    if asset.mediaType == .video {
        return resources.first(where: { $0.type == .fullSizeVideo })
    }
    return resources.first(where: { $0.type == .fullSizePhoto })
}

private func streamResourceToFile(resource: PHAssetResource, assetLocalID: String, outputPath: String) throws -> String {
    let fm = FileManager.default
    let targetURL = URL(fileURLWithPath: outputPath)
    let parentURL = targetURL.deletingLastPathComponent()
    try fm.createDirectory(at: parentURL, withIntermediateDirectories: true)
    let stagingURL = parentURL.appendingPathComponent(".\(targetURL.lastPathComponent).photokit-\(UUID().uuidString).tmp")
    try? fm.removeItem(at: stagingURL)
    fm.createFile(atPath: stagingURL.path, contents: nil)
    let outHandle = try FileHandle(forWritingTo: stagingURL)
    let handleLock = NSLock()
    var handleClosed = false
    let closeStagingHandle: () -> Void = {
        handleLock.lock()
        defer { handleLock.unlock() }
        if !handleClosed {
            try? outHandle.close()
            handleClosed = true
        }
    }

    let options = PHAssetResourceRequestOptions()
    options.isNetworkAccessAllowed = true

    let sem = DispatchSemaphore(value: 0)
    var writeError: Error?
    let reqID = PHAssetResourceManager.default().requestData(
        for: resource,
        options: options,
        dataReceivedHandler: { chunk in
            handleLock.lock()
            defer { handleLock.unlock() }
            if !handleClosed, writeError == nil {
                do {
                    try outHandle.write(contentsOf: chunk)
                } catch {
                    writeError = error
                }
            }
        },
        completionHandler: { err in
            if let err, writeError == nil {
                writeError = err
            }
            closeStagingHandle()
            sem.signal()
        }
    )
    if sem.wait(timeout: .now() + 300) == .timedOut {
        PHAssetResourceManager.default().cancelDataRequest(reqID)
        closeStagingHandle()
        try? fm.removeItem(at: stagingURL)
        throw NSError(
            domain: "PhotoStewardPhotoKit",
            code: 13,
            userInfo: [NSLocalizedDescriptionKey: "PhotoKit export timed out after 300s for \(assetLocalID)"]
        )
    }
    closeStagingHandle()
    if let err = writeError {
        try? fm.removeItem(at: stagingURL)
        throw err
    }

    let fd = open(stagingURL.path, O_RDONLY)
    if fd >= 0 {
        _ = fsync(fd)
        close(fd)
    }
    if fm.fileExists(atPath: targetURL.path) {
        _ = try fm.replaceItemAt(targetURL, withItemAt: stagingURL)
    } else {
        try fm.moveItem(at: stagingURL, to: targetURL)
    }
    return targetURL.path
}

private func exportSingleResource(asset: PHAsset, resourceIndex: Int, outputPath: String) throws -> String {
    guard resourceIndex == 0 || resourceIndex == 1 else {
        throw NSError(
            domain: "PhotoStewardPhotoKit",
            code: 10,
            userInfo: [NSLocalizedDescriptionKey: "resource index out of range: \(resourceIndex)"]
        )
    }
    let resources = PHAssetResource.assetResources(for: asset)
    let chosen: PHAssetResource?
    if resourceIndex == 1 {
        guard asset.mediaSubtypes.contains(.photoLive) else {
            throw NSError(
                domain: "PhotoStewardPhotoKit",
                code: 11,
                userInfo: [NSLocalizedDescriptionKey: "resource index out of range for non-live asset: \(asset.localIdentifier)"]
            )
        }
        chosen = selectPairedLiveVideoResource(resources: resources)
    } else {
        chosen = selectPrimaryResource(for: asset, resources: resources)
    }
    guard let resource = chosen else {
        throw NSError(
            domain: "PhotoStewardPhotoKit",
            code: 12,
            userInfo: [NSLocalizedDescriptionKey: "no matching PHAssetResource for \(asset.localIdentifier):\(resourceIndex)"]
        )
    }
    return try streamResourceToFile(resource: resource, assetLocalID: asset.localIdentifier, outputPath: outputPath)
}

private func runListMetadata() -> Int32 {
    guard ensureAuthorized() else { return 2 }

    let assetFetchOptions = PHFetchOptions()
    assetFetchOptions.includeHiddenAssets = false
    assetFetchOptions.includeAssetSourceTypes = [.typeUserLibrary, .typeiTunesSynced]

    let collections = PHAssetCollection.fetchAssetCollections(with: .album, subtype: .any, options: nil)
    var albumTitlesByUUID: [String: [String]] = [:]
    var albumsPayload: [AlbumMetadataPayload] = []

    collections.enumerateObjects { collection, _, _ in
        if collection.assetCollectionSubtype == .albumCloudShared {
            return
        }
        guard let title = collection.localizedTitle?.trimmingCharacters(in: .whitespacesAndNewlines),
              !title.isEmpty else {
            return
        }
        let fetchedInAlbum = PHAsset.fetchAssets(in: collection, options: assetFetchOptions)
        if fetchedInAlbum.count == 0 {
            return
        }
        var uuids: [String] = []
        uuids.reserveCapacity(fetchedInAlbum.count)
        fetchedInAlbum.enumerateObjects { asset, _, _ in
            if asset.mediaType != .image && asset.mediaType != .video {
                return
            }
            if asset.sourceType == .typeCloudShared {
                return
            }
            let localID = asset.localIdentifier
            let uuid = localID.split(separator: "/", maxSplits: 1).first.map(String.init) ?? localID
            uuids.append(uuid)
            var list = albumTitlesByUUID[uuid] ?? []
            if !list.contains(title) {
                list.append(title)
            }
            albumTitlesByUUID[uuid] = list
        }
        if !uuids.isEmpty {
            uuids.sort()
            albumsPayload.append(
                AlbumMetadataPayload(
                    album_id: collection.localIdentifier,
                    title: title,
                    asset_uuids: uuids
                )
            )
        }
    }
    albumsPayload.sort {
        if $0.title != $1.title { return $0.title < $1.title }
        return $0.album_id < $1.album_id
    }

    let assets = PHAsset.fetchAssets(with: assetFetchOptions)
    var assetsMap: [String: AssetMetadataPayload] = [:]
    assetsMap.reserveCapacity(assets.count)

    assets.enumerateObjects { asset, _, _ in
        if asset.mediaType != .image && asset.mediaType != .video {
            return
        }
        if asset.sourceType == .typeCloudShared {
            return
        }
        let localID = asset.localIdentifier
        let uuid = localID.split(separator: "/", maxSplits: 1).first.map(String.init) ?? localID
        let resources = PHAssetResource.assetResources(for: asset)
        let editedRes = selectEditedResource(for: asset, resources: resources)
        let hasEdited = editedRes != nil
        let editedFilename: String? = editedRes.flatMap { $0.originalFilename.isEmpty ? nil : $0.originalFilename }
        let editedSize: Int64? = editedRes.flatMap { resourceFileSize($0) }
        let loc = asset.location
        let lat: Double? = loc.map { $0.coordinate.latitude }
        let lon: Double? = loc.map { $0.coordinate.longitude }
        let albumList = (albumTitlesByUUID[uuid] ?? []).sorted()

        assetsMap[uuid] = AssetMetadataPayload(
            local_identifier: localID,
            is_favorite: asset.isFavorite,
            has_edited: hasEdited,
            edited_filename: editedFilename,
            edited_file_size: editedSize,
            creation_date: isoString(asset.creationDate),
            modification_date: isoString(asset.modificationDate),
            latitude: lat,
            longitude: lon,
            albums: albumList
        )
    }

    let payload = LibraryMetadataPayload(assets: assetsMap, albums: albumsPayload)
    guard let data = try? JSONEncoder().encode(payload) else {
        writeStderr("failed to encode PhotoKit metadata")
        return 1
    }
    FileHandle.standardOutput.write(data)
    FileHandle.standardOutput.write(Data("\n".utf8))
    return 0
}

private func runExportEditedBatch() -> Int32 {
    guard ensureAuthorized() else { return 2 }

    let inputData = FileHandle.standardInput.readDataToEndOfFile()
    guard let requests = try? JSONDecoder().decode([EditedExportRequestItem].self, from: inputData) else {
        writeStderr("invalid JSON array for export-edited-batch")
        return 2
    }
    if requests.isEmpty {
        FileHandle.standardOutput.write(Data("{}\n".utf8))
        return 0
    }

    let normalizedIDs = Array(Set(requests.map { normalizeLocalID($0.asset_local_identifier) }))
    let fetched = PHAsset.fetchAssets(withLocalIdentifiers: normalizedIDs, options: nil)
    var byUUID: [String: PHAsset] = [:]
    var byLocalID: [String: PHAsset] = [:]
    fetched.enumerateObjects { asset, _, _ in
        byLocalID[asset.localIdentifier] = asset
        if let uuid = asset.localIdentifier.split(separator: "/", maxSplits: 1).first.map(String.init) {
            byUUID[uuid] = asset
        }
    }

    var results: [String: ExportResultItem] = [:]
    for req in requests {
        let uuid = req.asset_local_identifier.split(separator: "/", maxSplits: 1).first.map(String.init) ?? req.asset_local_identifier
        guard let asset = byLocalID[req.asset_local_identifier] ?? byUUID[uuid] else {
            results[req.request_id] = ExportResultItem(
                request_id: req.request_id,
                output_path: nil,
                error: "asset not found: \(req.asset_local_identifier)"
            )
            continue
        }
        let resources = PHAssetResource.assetResources(for: asset)
        guard let edited = selectEditedResource(for: asset, resources: resources) else {
            results[req.request_id] = ExportResultItem(
                request_id: req.request_id,
                output_path: nil,
                error: "no edited rendition for \(req.asset_local_identifier)"
            )
            continue
        }
        do {
            let outPath = try streamResourceToFile(
                resource: edited,
                assetLocalID: asset.localIdentifier,
                outputPath: req.output_path
            )
            results[req.request_id] = ExportResultItem(
                request_id: req.request_id,
                output_path: outPath,
                error: nil
            )
        } catch {
            let msg = error.localizedDescription
            if msg.lowercased().contains("not authorized") || msg.lowercased().contains("permission denied") {
                writeStderr("photos authorization unavailable: \(msg)")
                return 2
            }
            results[req.request_id] = ExportResultItem(
                request_id: req.request_id,
                output_path: nil,
                error: msg
            )
        }
    }

    guard let outData = try? JSONEncoder().encode(results) else {
        writeStderr("failed to encode export-edited-batch output")
        return 1
    }
    FileHandle.standardOutput.write(outData)
    FileHandle.standardOutput.write(Data("\n".utf8))
    return 0
}

private func normalizeLocalID(_ raw: String) -> String {
    if raw.contains("/") { return raw }
    return "\(raw)/L0/001"
}

private func runExportBatch() -> Int32 {
    guard ensureAuthorized() else { return 2 }

    let inputData = FileHandle.standardInput.readDataToEndOfFile()
    guard let requests = try? JSONDecoder().decode([ExportRequestItem].self, from: inputData) else {
        writeStderr("invalid JSON array for export-batch")
        return 2
    }
    if requests.isEmpty {
        FileHandle.standardOutput.write(Data("{}\n".utf8))
        return 0
    }

    let normalizedIDs = Array(Set(requests.map { normalizeLocalID($0.asset_local_identifier) }))
    let fetched = PHAsset.fetchAssets(withLocalIdentifiers: normalizedIDs, options: nil)
    var byUUID: [String: PHAsset] = [:]
    var byLocalID: [String: PHAsset] = [:]
    fetched.enumerateObjects { asset, _, _ in
        byLocalID[asset.localIdentifier] = asset
        if let uuid = asset.localIdentifier.split(separator: "/", maxSplits: 1).first.map(String.init) {
            byUUID[uuid] = asset
        }
    }

    var results: [String: ExportResultItem] = [:]
    for req in requests {
        let uuid = req.asset_local_identifier.split(separator: "/", maxSplits: 1).first.map(String.init) ?? req.asset_local_identifier
        guard let asset = byLocalID[req.asset_local_identifier] ?? byUUID[uuid] else {
            results[req.request_id] = ExportResultItem(
                request_id: req.request_id,
                output_path: nil,
                error: "asset not found: \(req.asset_local_identifier)"
            )
            continue
        }
        do {
            let outPath = try exportSingleResource(
                asset: asset,
                resourceIndex: req.resource_index,
                outputPath: req.output_path
            )
            results[req.request_id] = ExportResultItem(
                request_id: req.request_id,
                output_path: outPath,
                error: nil
            )
        } catch {
            let msg = error.localizedDescription
            if msg.lowercased().contains("not authorized") || msg.lowercased().contains("permission denied") {
                writeStderr("photos authorization unavailable: \(msg)")
                return 2
            }
            results[req.request_id] = ExportResultItem(
                request_id: req.request_id,
                output_path: nil,
                error: msg
            )
        }
    }

    guard let outData = try? JSONEncoder().encode(results) else {
        writeStderr("failed to encode export-batch output")
        return 1
    }
    FileHandle.standardOutput.write(outData)
    FileHandle.standardOutput.write(Data("\n".utf8))
    return 0
}

let args = Array(CommandLine.arguments.dropFirst())
guard let subcommand = args.first else {
    writeStderr("usage: photo-steward-photokit <list|list-metadata|export-batch|export-edited-batch>")
    exit(2)
}

switch subcommand {
case "list":
    exit(runList())
case "list-metadata":
    exit(runListMetadata())
case "export-batch":
    exit(runExportBatch())
case "export-edited-batch":
    exit(runExportEditedBatch())
case "--help", "-h":
    print("usage: photo-steward-photokit <list|list-metadata|export-batch|export-edited-batch>")
    exit(0)
default:
    writeStderr("unknown subcommand: \(subcommand)")
    exit(2)
}
