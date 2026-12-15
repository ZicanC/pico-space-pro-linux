// swift-tools-version: 6.0
// PSLSim: the macOS front end of the interactive simulator (M5.12). No dependencies; builds with the
// Command Line Tools alone. build-app.py builds it into WORK/simulator/out/macos-app and makes PSLSim.app.
import PackageDescription

let package = Package(
    name: "PSLSim",
    platforms: [.macOS(.v14)],
    products: [
        .executable(name: "PSLSimApp", targets: ["PSLSimApp"]),   // not "PSLSim": it would clash with "pslsim" on a case-insensitive disk
        .executable(name: "pslsim", targets: ["pslsim"]),
    ],
    targets: [
        // Foundation only: launcher process, session files, ctl.sock, QMP, PPM, log lines
        .target(name: "PSLSimCore"),
        // SwiftUI views and the session model (a library so the tests can render the views)
        .target(name: "PSLSimUI", dependencies: ["PSLSimCore"]),
        .executableTarget(name: "PSLSimApp", dependencies: ["PSLSimUI", "PSLSimCore"]),
        // headless CLI over PSLSimCore: start / status / view / key / frame / stop / selftest
        .executableTarget(name: "pslsim", dependencies: ["PSLSimCore"]),
        .testTarget(name: "PSLSimCoreTests", dependencies: ["PSLSimCore", "PSLSimUI"]),
    ],
    swiftLanguageModes: [.v6]
)
