import Foundation

/// Where the checkout (ROOT, with tools/workspace.py) and the build copy (WORK) are.
///
/// Order: an explicit path (pslsim --repo) → the user's setting (the app's 设置) → PSLRepoRoot in the built
/// bundle's Info.plist (written by build-app.py; the bundle is never tracked) → walking up from the executable to
/// BUILD/.sources.json, whose "root" names the checkout → the PSL_REPO environment variable → walking up from the
/// current directory to a checkout.
public struct RepoLocation: Sendable, Equatable {
    public let root: URL           // the checkout
    public let work: URL           // BUILD/work
    public let source: String      // how it was found (shown in the app)

    public init(root: URL, work: URL, source: String) {
        self.root = root; self.work = work; self.source = source
    }

    public var workspaceScript: URL { root.appendingPathComponent("tools/workspace.py") }
    public var interactiveOut: URL { work.appendingPathComponent("simulator/out/interactive") }
    public var sessionFile: URL { interactiveOut.appendingPathComponent("session.json") }
    public var liveFile: URL { interactiveOut.appendingPathComponent("live.json") }
    public var lockFile: URL { interactiveOut.appendingPathComponent(".session.lock") }
    /// launch.py in the build copy (the --fake stand-in runs it directly).
    public var workLauncher: URL { work.appendingPathComponent("simulator/interactive/launch.py") }
    public var appOut: URL { work.appendingPathComponent("simulator/out/macos-app") }
}

public enum RepoLocator {
    public static let userDefaultsKey = "PSLRepoRoot"
    public static let plistKey = "PSLRepoRoot"

    public static func isCheckout(_ url: URL) -> Bool {
        FileManager.default.isReadableFile(atPath: url.appendingPathComponent("tools/workspace.py").path)
            && FileManager.default.fileExists(atPath: url.appendingPathComponent("simulator/interactive/launch.py").path)
    }

    /// tools/workspace.py: BUILD = $PSL_BUILD_DIR or ROOT/../pico-space-linux-build.nosync; WORK = BUILD/work.
    public static func work(forRoot root: URL, env: [String: String] = ProcessInfo.processInfo.environment) -> URL {
        if let b = env["PSL_BUILD_DIR"], !b.isEmpty {
            return URL(fileURLWithPath: (b as NSString).expandingTildeInPath).standardizedFileURL.appendingPathComponent("work")
        }
        return root.deletingLastPathComponent().appendingPathComponent("pico-space-linux-build.nosync/work")
    }

    /// Walks up from `start` to a directory holding .sources.json and returns (root from it, that BUILD dir).
    public static func fromSourcesJSON(above start: URL) -> (root: URL, build: URL)? {
        var dir = start.standardizedFileURL
        for _ in 0..<12 {
            let f = dir.appendingPathComponent(".sources.json")
            if let data = try? Data(contentsOf: f),
               let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
               let root = obj["root"] as? String {
                return (URL(fileURLWithPath: root), dir)
            }
            let up = dir.deletingLastPathComponent()
            if up.path == dir.path { break }
            dir = up
        }
        return nil
    }

    public static func locate(explicit: String? = nil,
                              userSetting: String? = UserDefaults.standard.string(forKey: userDefaultsKey),
                              bundle: Bundle = .main,
                              executable: URL? = Bundle.main.executableURL,
                              env: [String: String] = ProcessInfo.processInfo.environment,
                              cwd: URL = URL(fileURLWithPath: FileManager.default.currentDirectoryPath)) -> RepoLocation? {
        func make(_ path: String, _ how: String) -> RepoLocation? {
            let root = URL(fileURLWithPath: (path as NSString).expandingTildeInPath).standardizedFileURL
            guard isCheckout(root) else { return nil }
            return RepoLocation(root: root, work: work(forRoot: root, env: env), source: how)
        }
        if let explicit, !explicit.isEmpty { return make(explicit, "--repo") }
        if let userSetting, !userSetting.isEmpty, let r = make(userSetting, "设置") { return r }
        if let p = bundle.object(forInfoDictionaryKey: plistKey) as? String, let r = make(p, "Info.plist") { return r }
        if let exe = executable, let (root, build) = fromSourcesJSON(above: exe.deletingLastPathComponent()),
           isCheckout(root) {
            return RepoLocation(root: root.standardizedFileURL, work: build.appendingPathComponent("work"), source: ".sources.json")
        }
        if let p = env["PSL_REPO"], !p.isEmpty, let r = make(p, "PSL_REPO") { return r }
        var dir = cwd.standardizedFileURL
        for _ in 0..<12 {
            if isCheckout(dir) { return make(dir.path, "当前目录") }
            if let (root, build) = fromSourcesJSON(above: dir), isCheckout(root) {
                return RepoLocation(root: root.standardizedFileURL, work: build.appendingPathComponent("work"), source: ".sources.json")
            }
            let up = dir.deletingLastPathComponent()
            if up.path == dir.path { break }
            dir = up
        }
        return nil
    }
}
