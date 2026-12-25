import PSLSimCore

/// Every user-facing string of the app (plain Chinese, short sentences).
public enum S {
    static let appTitle = "PICO Space 模拟器"

    // toolbar
    static let start = "启动"
    static let stop = "停止"
    static let stopping = "正在停止…"
    static let showQemu = "切到设备窗口"
    static let qemuHint = "点窗口捕获键鼠，⌃⌥G 释放"
    static let previewLabel = "预览"
    static let capture = "捕获键鼠"
    static let captureRelease = "释放键鼠"

    // sidebar
    static let modeSection = "模式"
    static let modeFast = "快速"
    static let modeFull = "完整"
    static let modeDebug = "调试"
    static let modeFastHelp = "快速模式：原生 QEMU 直接出画面，没有设备模型。"
    static let modeFullHelp = "完整模式：经 Vivian 设备模型出图，可以看 AP、左眼、右眼。"
    static let modeDebugHelp = "调试模式：只启动 Arch 和桌面，画面平铺在正前方。鼠标指着哪里就是看着哪里，按下就是捏住。改了 desktop/ 里的源码，几秒后自动换上。"
    static func modeName(_ m: String) -> String {
        switch SimMode(rawValue: m) {
        case .full: return modeFull
        case .debug: return modeDebug
        default: return modeFast
        }
    }
    static func modeHelp(_ m: SimMode) -> String {
        switch m {
        case .fast: return modeFastHelp
        case .full: return modeFullHelp
        case .debug: return modeDebugHelp
        }
    }
    static let desktopSection = "桌面"
    static let desktopShell = "外壳"
    static let desktopClassic = "旧规则"
    static let desktopShellHelp = "先出现主页和程序坞。看着图标，捏一下就打开。"
    static let desktopDebugOnly = "调试模式显示的就是外壳。"
    static let desktopClassicHelp = "开机打开浏览器、终端和文件管理器，用射线抓窗口。"
    static let setup = "先走首次设置"
    static let setupHelp = "选语言、校准眼睛、练习捏合，走完才是桌面。每次启动都从头走。"
    static let setupOnlyShell = "只有外壳有首次设置。"
    static let setupOn = "，先走首次设置"
    static let linkSection = "链路"
    static let linkResolution = "链路分辨率"
    static let linkOnlyFull = "只有完整模式有链路。"
    static let sizeFast = "画面分辨率"
    static let sizeFull = "预览窗口分辨率"
    static let sizeCustom = "自定义"
    static let sizePlaceholder = "宽x高"
    static let advanced = "高级"
    static let smp = "vCPU"
    static let mem = "内存"
    static let accel = "加速"
    static let accelFastNote = "快速模式和调试模式总是用 HVF。"
    static let noTap = "模型不接 AP 输出（核对「面板无输出」）"
    static let readyTimeout = "就绪超时"
    static let seconds = "秒"
    static let display = "画面"
    static let displayCocoa = "QEMU 窗口"
    static let displayNone = "内嵌画面"
    static let debugDisplayHelp = "QEMU 窗口：鼠标移进去就能用，不用先捕获。内嵌画面：在本窗口看和操作，最多每秒 25 张。"
    static let displayHelp = "QEMU 窗口：键鼠由 QEMU 捕获，窗口在后面时可能变慢。内嵌画面：在本窗口看和操作，看性能数字用它。"
    static let fake = "用替身（不启动 QEMU，测界面用）"
    static let repoSection = "仓库"
    static let repoChoose = "选择…"
    static let repoMissing = "找不到仓库。请选择检出目录（里面有 tools/workspace.py）。"
    static let lockedWhileRunning = "运行中不能改配置。"

    static func linkName(_ l: SimLink) -> String {
        switch l {
        case .bypass: return "Bypass"
        case .dpu: return "DPU"
        case .mr: return "MR"
        }
    }

    // tabs
    static let tabStatus = "状态"
    static let tabScreen = "画面"
    static let tabPerformance = "性能"
    static let tabDesktop = "空间桌面"
    static let tabErrors = "错误"
    static let tabLog = "日志"

    // phases
    static func phase(_ p: Phase?) -> String {
        switch p {
        case .preparing: return "准备中：检查 QEMU、编译客体程序"
        case .buildingQemu: return "重新构建 QEMU（约一分钟）"
        case .booting: return "启动中：等客体就绪"
        case .ready: return "就绪"
        case .stopping: return "正在关机"
        case .stopped: return "已停止"
        case .failed: return "失败"
        case nil: return "没有运行"
        }
    }
    static let launching = "正在启动：同步构建副本"
    static let idle = "没有运行"
    static let previousSession = "上次的会话"
    static let staleSession = "上次的会话没有正常结束（启动器已经不在了）。"
    static let reattached = "已接上正在运行的会话。"
    static let fakeBadge = "替身"
    static let readyIn = "启动用时"
    static let milestones = "客体进度"
    static let noMilestones = "还没有进度。"
    static let facts = "本次配置"
    static let exitCode = "退出码"
    static let recording = "操作记录"

    static func viewName(_ v: PreviewView) -> String {
        switch v {
        case .ap: return "AP"
        case .left: return "左眼"
        case .right: return "右眼"
        case .sbs: return "双眼"
        }
    }
    static let previewStale = "预览无输出"
    static let previewFastOff = "只有完整模式能切换预览。"
    static let previewNotReady = "就绪以后才能切换预览。"

    // performance
    static let perfSubmit = MetricLabel.submit
    static let perfSubmitHelp = "psl-spaced 每秒提交的帧（客体时钟）。不是屏幕上的帧率。"
    static let perfComposed = MetricLabel.composed
    static let perfComposedHelp = "最近 10 秒里 Monado 合成的帧（帧号标记，客体时钟）。"
    static let perfPairs = MetricLabel.pairs
    static let perfPairsHelp = "设备模型每秒送出几对左右眼。只有完整模式有。"
    static let perfModelIn = MetricLabel.modelIn
    static let perfLatency = MetricLabel.latency
    static let perfLatencyHelp = "客体时钟上，输入桥收到输入到下一帧合成。是下限，不含合成以后到屏幕的部分。权威数字用 profile 量。"
    static let perfMedian = "中位数"
    static let perfSamples = "次数"
    static let perfFewSamples = "样本少，只作参考"
    static let perfDrops = MetricLabel.drops
    static let perfAges = MetricLabel.ages
    static let perfNoData = "没有数据"
    static let perfLast2min = "最近 2 分钟"
    static let fps = MetricLabel.fps
    static let ms = MetricLabel.ms

    // embedded picture
    static let captureHint = "点画面捕获键鼠，⌃⌥G 释放。"
    static let captureReleaseHint = "⌃⌥G 释放。切到别的应用也会释放。"
    static let debugCaptureHint = "点画面开始操作：鼠标指着哪里就是看着哪里，按下就是捏住。"
    static let debugReleaseHint = "正在操作。⌃⌥G 或者点画面外面，键盘就还给这个应用。"
    static let debugWindowHint = "鼠标移进窗口就能用，不用先捕获。鼠标指着哪里就是看着哪里，按下就是捏住。"
    static let capturedBanner = "已捕获 · ⌃⌥G 释放"
    static let screenWaiting = "等第一帧…"
    static let screenNoStats = "还没有截图。"
    static let screenCost = "每张"
    static let screenPeriod = "间隔"
    static let screenDuty = "占用"
    static let screenErrors = "出错"
    static let screenMean = "平均"
    static let screenDumpFailed = "截图出错"
    static let screenIdle = "没有运行。把左边的「画面」设成「内嵌画面」，再启动。"
    static let screenIdleEmbedded = "没有运行。启动后画面显示在这里。"
    static let screenInQemuWindow = "这次的画面在 QEMU 窗口里。要在这里看：先停下，把左边的「画面」改成「内嵌画面」，再启动。"
    static let screenNotReady = "就绪以后才有画面。"
    static let screenFailed = "内嵌画面开不了"

    // 测一次性能
    static let profileTitle = "测一次性能"
    static let profileHelp = "单独跑一次 profile，在宿主时钟上量输入到画面的延迟。约 3 分钟，期间不能启动模拟器。"
    static let profileRun = "测一次性能"
    static let profileStop = "停止测量"
    static let profileStopping = "正在停止测量…"
    static let profileNoFake = "用替身时不能测。"
    static let profileSessionRunning = "模拟器在运行。先停下再测。"
    static let profileNoReport = "测量结束了，但没找到报告。"
    static let profileFailed = "测量失败"
    static let profileLast = "上次的结果"
    static let profileThis = "这次的结果"
    static let profileHostLatency = "输入到画面（宿主时钟）"
    static let profileTopSegments = "最慢的几段（每帧中位数）"
    static let profileOpenMd = "打开 report.md"
    static let profileNone = "还没有测过。"
    static let profileUnreliable = "跨时钟，这次不可靠，见 report.md"
    static let profileInvalid = "这次的输入延迟无效：时钟核对没有通过。"
    static let profileWindow = "测量窗口"
    static let profileAppFps = "应用提交"
    static let profileModelIn = "模型收下"
    static let profilePairs = "左右眼"
    static let profileComposed = "Monado 合成"
    static let pairsUnit = "对/秒"

    // desktop
    static let desktopMode = "输入模式"
    static let modeView = "视角"
    static let modeApp = "应用"
    static let toggleMode = "F1 视角/应用"
    static let pointsWith = "指向"
    static let pointsController = "手柄"
    static let pointsHand = "眼睛和手"
    static let togglePoints = "F2 手柄/眼睛和手"
    static let crownKey = "H 旋钮"
    static let functionKey = "J 功能键"
    /// More keys of the input bridge for the shell (simulator/interactive/psl-simdrive.c): the key and what it does.
    static let shellKeys: [(qcode: String, text: String)] = [
        ("left", "← 上一个空间"), ("right", "→ 下一个空间"), ("v", "V 摘下/戴上"), ("x", "X 锁定"),
    ]
    static let shellHint = "按一下旋钮打开主页，按两下看房间，按住半秒窗口归位。功能键打开控制中心。锁定要先在控制中心里设好密码，设好以后摘下 5 秒也会锁。这些键只在视角模式里起作用。"
    static let debugKeysTitle = "按键"
    static let debugKeysHint = "在画面里按 ⌃⌥ 加这个键也一样。滚轮滚动鼠标指着的东西；拿着窗口时滚轮把它拉近推远；空处滚动是转头。"
    /// ⌃⌥ and a key in the debugging mode (simulator/interactive/guest/debug.sh): the key and what it does.
    static let debugKeys: [(qcode: String, text: String)] = [
        ("h", "H 主页"), ("c", "C 控制中心"), ("n", "N 通知中心"), ("t", "T 任务中心"), ("k", "K 屏幕键盘"),
        ("i", "I 中文/英文"), ("w", "W 关窗口"), ("down", "↓ 最小化"), ("r", "R 窗口归位"), ("s", "S 截屏"),
        ("up", "↑ 平行空间"), ("left", "← 上一个空间"), ("right", "→ 下一个空间"), ("x", "X 锁定"),
        ("ret", "回车 旋钮"), ("bracket_left", "[ 往回转"), ("bracket_right", "] 转旋钮"), ("j", "J 功能键"),
        ("e", "E 功能键四下"), ("minus", "- 音量减"), ("equal", "= 音量加"), ("l", "L 看房间"),
        ("v", "V 摘下/戴上"), ("y", "Y 眼睛偏了"), ("u", "U 眼睛准了"), ("b", "B 眼睛丢了"), ("m", "M 手/手柄"),
        ("p", "P 手心按钮"), ("o", "O 画上框"), ("z", "Z 放大"), ("0", "0 头转回来"),
    ]
    static let home = "R 回到起点"
    static let head = "头的位置"
    static let yaw = "偏航"
    static let pitch = "俯仰"
    static let windowsList = "窗口"
    static let noWindows = "没有窗口。"
    static let desktopHint = "按键经工具 QMP 送进客体，和在设备窗口里按一样。"
    static let colId = "名字"
    static let colAnchor = "锚点"
    static let colPos = "位置（米）"
    static let colWidth = "宽（米）"
    static let colPixels = "像素"
    static let colOutput = "输出"
    static let pinned = "（固定）"

    // errors
    static let noErrors = "没有错误。"
    static let openQemuOut = "打开 qemu.out"
    static let openDiag = "打开诊断"
    static let openSerial = "打开串口日志"
    static let openFile = "打开"
    static func errorTime(_ t: Double) -> String { String(format: "（+%.1f 秒）", t) }
    static func errorKind(_ k: SessionError.Kind) -> String {
        switch k {
        case .die: return "启动器出错"
        case .qemuExit: return "QEMU 退出"
        case .guestTimeout: return "客体超时"
        case .readyTimeout: return "就绪超时"
        case .panel: return "面板无输出"
        case .desktopBuild: return "桌面没有构建成"
        case .other: return "其他"
        }
    }
    static let launcherFailed = "启动器退出了，没有写出本次的会话文件。下面是它最后的输出："
    static let syncRefused = "构建副本有自己的修改，工作区拒绝同步。请先比对再启动："
    static let lockBusy = "模拟器正被另一个任务占用。"

    // log
    static let logFilterAll = "全部"
    static let logShowStatus = "显示状态行"
    static let logClear = "清空"
    static let logEmpty = "还没有输出。"
    static func logKind(_ k: LogLine.Kind) -> String {
        switch k {
        case .error: return "错误"
        case .warning: return "警告"
        case .guest: return "客体"
        case .status: return "状态"
        case .model: return "模型"
        case .info: return "信息"
        }
    }

    // messages
    static let cannotStart = "启动不了"
    static let viewFailed = "切换预览失败"
    static let keyFailed = "按键没有送到"
    static let releaseFailed = "按键可能没松开，请重新捕获再释放"
    static let waitingForConsent = "正在等 macOS 的授权：要访问「文稿」里的构建目录，请在弹出的对话框里点「好」"
    static let captureNeedsFront = "没有捕获键鼠：应用不在最前面。先点一下这个窗口，再点画面捕获"
    static func viewDone(_ v: PreviewView, _ reply: String) -> String { "预览：\(viewName(v))（\(reply)）" }
    static func launcherExited(_ code: Int32) -> String { "启动器退出，退出码 \(code)" }
    static func profileExited(_ code: Int32) -> String { "测量任务退出，退出码 \(code)" }
    static func profileFailedCode(_ code: Int32) -> String { "\(profileFailed)（退出码 \(code)）" }
    static let profileLogPrefix = "[测量] "

    // stopping (log lines)
    static let stopPrefix = "[停止] "
    static let ctlStopUnsent = "停止命令发不出去"
    static func stopStageUsed(_ s: StopStage) -> String {
        switch s {
        case .none: return "启动器已经退出了"
        case .ctl: return "发停止命令后退出"
        case .stdin: return "关标准输入后退出"
        case .term: return "发 SIGTERM 后退出"
        case .kill: return "发 SIGKILL 后退出"
        }
    }
}
