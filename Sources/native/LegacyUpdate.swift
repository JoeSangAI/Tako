import AppKit
import Darwin

/// An update is installed by the copy that is leaving. Older updaters therefore still
/// create a launchable rollback on the first upgrade. Keep its bytes, not its .app name.
enum LegacyUpdate {
    @discardableResult
    static func park(in home: URL, through version: String, signed: (URL) -> Bool) -> Int {
        guard (try? home.resourceValues(forKeys: [.isSymbolicLinkKey]).isSymbolicLink) == false else { return 0 }
        let root = home.resolvingSymlinksInPath()
        var parked = 0
        for (path, destination) in [("previous-version.app", "Tako.previous"),
                                    ("update/unpacked/Tako.app", "Tako.pending")] {
            let source = root.appendingPathComponent(path, isDirectory: true)
            guard source.resolvingSymlinksInPath().path == source.path,
                  let info = try? source.resourceValues(forKeys: [.isDirectoryKey, .fileResourceIdentifierKey]),
                  info.isDirectory == true, let identity = info.fileResourceIdentifier,
                  signed(source),
                  let plist = try? Data(contentsOf: source.appendingPathComponent("Contents/Info.plist")),
                  let fields = try? PropertyListSerialization.propertyList(from: plist, format: nil) as? [String: Any],
                  fields["CFBundleIdentifier"] as? String == "com.joesang.tako",
                  fields["CFBundleExecutable"] as? String == "Tako",
                  let old = fields["CFBundleShortVersionString"] as? String,
                  old.range(of: #"^\d+\.\d+\.\d+$"#, options: .regularExpression) != nil,
                  old.compare(version, options: .numeric) != .orderedDescending else { continue }

            // Even a trusted old copy could still be open. Never follow a link or overwrite a backup.
            let running = NSRunningApplication.runningApplications(withBundleIdentifier: "com.joesang.tako")
            guard !running.contains(where: { $0.bundleURL?.resolvingSymlinksInPath().path == source.path }),
                  source.resolvingSymlinksInPath().path == source.path,
                  let after = try? URL(fileURLWithPath: source.path).resourceValues(forKeys: [.fileResourceIdentifierKey]),
                  identity.isEqual(after.fileResourceIdentifier) else { continue }
            let target = source.deletingLastPathComponent().appendingPathComponent(destination)
            if renamex_np(source.path, target.path, UInt32(RENAME_EXCL)) == 0 {
                parked += 1
            } else if errno == EEXIST {
                let extra = target.deletingLastPathComponent().appendingPathComponent("Tako-\(old)-\(UUID().uuidString).previous")
                if renamex_np(source.path, extra.path, UInt32(RENAME_EXCL)) == 0 { parked += 1 }
            }
        }
        return parked
    }
}
