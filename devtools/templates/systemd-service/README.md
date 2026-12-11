# @PSL_NAME@

由 PSL 模板 `systemd-service` 生成的**小守护进程**（C11 + CMake）：每隔 N 秒往标准输出写一条心跳；作为 systemd 服务运行时
标准输出就是 journal。附带加固过的单元文件和 PKGBUILD，演示“开发时 `psl run`，发布时打包 + `psl deploy --pkg`”这条路。

## 文件

| 文件 | 作用 |
|---|---|
| `main.c` | 守护进程：`--interval`、`--count`、`--message`；SIGTERM/SIGINT 正常退出（0），SIGHUP 记一行日志 |
| `@PSL_NAME@.service.in` | systemd 单元模板：CMake 的 `configure_file` 填入 `ExecStart` 的 bin 目录 |
| `CMakeLists.txt` | 编译、安装；单元文件只在系统前缀（`/usr`，即打包时）安装，装到 `<前缀>/lib/systemd/system`（systemd 找系统单元的地方；不跟 `CMAKE_INSTALL_LIBDIR` 走，lib64/multiarch 布局下也对） |
| `PKGBUILD` | 打成 pacman 包：`/usr/bin/@PSL_NAME@` + `/usr/lib/systemd/system/@PSL_NAME@.service` |
| `psl.json` | psl 的项目清单；`"service": "@PSL_NAME@.service"` 告诉 `psl deploy --pkg` 装完包后启用并重启哪个单元 |
| `.gitignore` | 忽略 `build-psl/` 和 makepkg 产物 |

## 开发：前台运行

```bash
psl build                                     # SDK 里编译（Debug：-g -O0）→ build-psl/install/bin/@PSL_NAME@
psl run -- --interval 1 --count 3             # （先 build + deploy）在目标上前台跑 3 次心跳
psl gdb --batch -b main -- --count 1          # 调试
```

不带 `--count` 时会一直跑，`psl run` 要按 Ctrl-C 结束（或者给 `psl run --timeout 秒`）。

## 发布：打包、安装、启用

```bash
psl deploy --pkg       # = psl pkg build（makepkg，结果进本地仓库 psl-local）+ 目标上 pacman 安装
                       #   + systemctl daemon-reload、enable、restart @PSL_NAME@.service，再确认它在运行
                       #   （重新部署时进程会换成新的二进制；起不来时打印状态和最近的日志并以非零退出码结束）
psl logs -u @PSL_NAME@.service -f             # 看心跳（journalctl -u）
psl shell -- systemctl status @PSL_NAME@.service
```

也可以分步：`psl pkg build .`、`psl pkg install @PSL_NAME@`，再在目标上 `sudo systemctl enable --now @PSL_NAME@.service`。

## 日志与 journal

- 心跳行：`heartbeat n=<序号> uptime=<秒>s`；启动和退出各有一行。
- systemd 把服务的标准输出接到 journal，并设置 `JOURNAL_STREAM=<设备>:<inode>`。程序发现标准输出正是这个流时，
  在每行前加 `<N>`（syslog 优先级：5 notice、6 info），journald 据此设置消息级别；前台运行时不加。
- 输出是行缓冲的（每行 `fflush`），journal 里不会成批出现。

## 单元文件说明

- `Type=exec`：`ExecStart` 的程序成功启动才算服务启动成功。`Restart=on-failure`。
- `DynamicUser=yes`：以临时的系统用户运行，不需要任何权限；再加上 `ProtectSystem=strict`、`PrivateNetwork=yes`、
  `SystemCallFilter=@system-service` 等加固项。服务需要写文件就加 `StateDirectory=@PSL_NAME@`（得到 `/var/lib/@PSL_NAME@`），
  需要网络就去掉 `PrivateNetwork=yes` 并放宽 `RestrictAddressFamilies`。
- `psl build` 的安装目录（`build-psl/install`）里没有单元文件：那棵树是给 `psl run` / `psl deploy` 用的，
  里面的路径（前缀 = `build-psl/install`）在目标上没有意义；单元文件只随包安装。
- 改了单元文件要在目标上 `sudo systemctl daemon-reload`（`psl deploy --pkg` 会做，并且总是重启服务）。

## 其它

- `psl.json` 各字段的含义见 `openxr-app` 模板的 README（`psl new openxr-app x` 生成一个看看），或 `devtools/psl/project.py` 的说明。
- 新增源文件：加到 `CMakeLists.txt`，并加到 `PKGBUILD` 的 `source=()`（`sha256sums` 加一个 `SKIP`）。
- 版本号在 `psl.json`、`CMakeLists.txt` 和 `PKGBUILD` 里各有一份，改的时候一起改。
- 直接在本目录运行 `makepkg` 时它会用 `./src`、`./pkg` 当工作目录（`makepkg -c` 会删掉它们），所以不要把源码放进 `src/`。
