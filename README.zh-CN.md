# fuck-claude-code-statusline

[English](README.md) · [验证记录](docs/validation.md) · [源码与打包方式](docs/internals.md) · [MITNC-1.0](#许可证)

在 Windows 上保留 Claude Code 的 **1 秒状态栏刷新**，减少系统卡顿时反复取消旧渲染进程带来的 CPU 开销。只想复用下面的样式，可以单独使用 [renderer.py](source/renderer.py)。

```text
[My Model · HIGH] 75K/200K(38%) | ↑110K ↓3K ⚡60K(80%) $0.50 | +35/-2 | 20m25s ⠸
```

Windows 上，看耗时后面的动画就能判断[这次刷新是否受保护](docs/internals.md#checking-a-new-session)。**青色**表示调试器已登记本次刷新，控制器已核验会话并返回结果。**暗显**表示本次由命令独立渲染。macOS 上的动画始终保持青色，不表示保护状态。

示例显示模型和推理强度、上下文用量、累计输入和输出、当前上下文中命中缓存的占比、费用、增删行数和耗时。用仓库里的[模拟输入](examples/status.json)就能预览，无需启动 Claude。

```powershell
Get-Content -Raw -Encoding utf8 examples/status.json | python -I -S -B -X utf8 source/renderer.py
```

## CPU 风暴是怎么触发的

**下一次刷新到来时，上一条 `statusLine` 命令还没结束，就可能触发取消。** 我们在 Windows 上把刷新间隔设为 1 秒，给部分渲染额外加上 2.4 秒延迟，复现了这种情况。

1. Claude Code 启动 `taskkill /PID <进程号> /T /F`，结束上一次渲染的进程及其子进程。
2. 查找和清理子进程也要消耗 CPU。多个窗口同时取消时，这些开销会叠加。
3. 如果额外负载又拖慢了下一次 Bash 启动或渲染，下一轮刷新就可能再次触发取消。这样，一次短暂的卡顿就可能演变成持续的高负载。

偶尔一次取消未必会形成风暴。我们[最初排查时](docs/validation.md#what-triggered-the-investigation)运行了 5 次 `bash -c true`，其中 4 次超过 1 秒。即使省去全部渲染逻辑，光是启动和退出 Bash 就可能耗尽一个刷新间隔。

## 为什么用调试器接管取消

我们希望状态栏上的耗时按秒更新，所以保留 1 秒刷新，不主动降频或跳帧。系统忙时画面仍可能暂停。我们要避免的是每次清理旧渲染都让卡顿更严重。

| 你的需求 | 可以怎么做 |
| --- | --- |
| 只想用这个样式 | 用 Python 单独运行 `source/renderer.py`。它从标准输入读取 JSON，不会启动调试器，也不提供取消保护。 |
| 可以接受更慢的刷新 | 先延长现有状态栏的刷新间隔，减少两次调用重叠的机会。本项目的保护要求 `refreshInterval` 为 `1`。 |
| 需要每秒刷新，且卡顿时频繁取消 | 使用下文的完整方案。常驻渲染器减少重复启动 Python 的开销，控制器降低取消成本。 |

Claude 决定何时取消旧渲染、如何清理进程。渲染脚本无法控制这一步。`SessionStart` 为每个符合条件的新 Claude 进程启动一个控制器和一个 Watchdog。**控制器以 Windows 调试器身份附加到该 Claude 进程**，观察子进程的创建。控制器崩溃时，Watchdog 会尝试将它重新启动。

每次刷新仍会启动 Git Bash，通常通过本机管道请求控制器渲染。控制器为每次核实过的渲染创建独立的 Windows Job Object。取消时 Claude 仍会启动 `taskkill.exe`。如果目标和参数都匹配，控制器就能直接结束这一组进程，省去遍历进程树的工作。其他请求仍由系统处理。

即使没有取消，常驻进程和调试事件也有[额外开销](docs/internals.md#why-observe-the-cli)。在[六轮隔离测试](docs/validation.md#slow-renders)中，针对保护就绪后启动的渲染，控制器接管了全部 **97 次**取消请求。另有 3 次请求针对冷启动时已开始的渲染，由系统处理。

## 为什么把运行代码放进 `settings.json`

我们在多台设备之间只同步 Claude Code 的 `settings.json`。如果配置里写的是脚本路径，换机后只有路径，没有脚本，而且各台机器的安装目录还可能不同。把运行代码放进设置后，只要本机装好依赖，配套的 `SessionStart` 和 `statusLine` 两条命令就能随设置一起迁移。

**取消保护也可以用外部脚本实现。** 本仓库目前只提供内嵌版的完整保护。为了缩短每条命令，构建器把源码压缩后用 Base85 编码，再分到两个字段里。审阅或修改时请看[源码](source/)，修改后[重新构建](#从源码构建)并一起更新两条命令。

## 使用前检查

| 平台 | 条件与行为 |
| --- | --- |
| Windows | 原生 `claude.exe`、Git for Windows、64 位 CPython 3.10+。Git Bash 中要能调用 `python` 或 `py -3`。实测 Claude Code 2.1.358。 |
| macOS | 用 `python3` 执行同一份渲染代码，启动钩子直接退出。每次刷新会启动 Python。非 Windows 分支已在 Git sh 下验证，尚未在 macOS 真机验证。 |

仅使用 Python 标准库。请先审阅[源码](source/)和[工作原理](docs/internals.md)。如果设备策略不允许调试、已有调试器附加或 CLI 的内部行为发生变化，Windows 保护可能无法工作。即使只走独立渲染，状态栏也能正常显示。可在单独的测试终端中启用[诊断日志](docs/internals.md#checking-a-new-session)，查看是否有 `ready` 和连续的 `served` 事件。

Windows 下无需填写 `env.CLAUDE_CODE_GIT_BASH_PATH`。保护启动时会核对 Git Bash 的实际路径、父进程和命令，支持直接启动以及通过 Git 自带的 `bin/bash.exe` 启动。请确保 `git.exe` 在钩子环境的 `PATH` 中，且和 `usr/bin/bash.exe` 来自同一套 Git for Windows。无法确认身份时，Claude 保留原有的取消逻辑。

各设备只需同步两条命令并安装本机依赖。安装器会保留已存在的环境变量。若以前手动指定过 Bash，Claude 自身仍可能使用该路径，跨设备同步前请检查旧路径是否适用。不要公开完整设置或备份，其中可能包含凭据。

## 安装和回滚

在仓库根目录或解压后的目录运行。macOS 将命令中的 `python` 换成 `python3`。

**1. 离线检查并预览目标文件。** 检查使用临时配置和测试进程。第二条命令只读，会显示目标路径。

```console
python -I -S -B -X utf8 checks/run_checks.py
python -I -S -B -X utf8 update_settings.py
```

默认读取 `~/.claude/settings.json`。如果设置了 `CLAUDE_CONFIG_DIR`，则使用该绝对目录下的 `settings.json`。也可在每次预览、安装和回滚时给 `update_settings.py` 加 `--file "完整的 settings.json 路径"`，优先级最高。文件须已存在，为未链接的普通 UTF-8 JSON 文件。Windows 下请传完整长路径，安装器会拒绝含有 8.3 短文件名的路径。

**2. 确认目标路径后合并。** 首次安装或从不支持热更的版本升级后，请新开 Claude 会话。安装器不会给已打开的窗口补装 Watchdog。旧版保护可能在发现共享设置变化后自行退出。

```console
python -I -S -B -X utf8 update_settings.py --apply
```

工具会备份原文件，更新 `statusLine` 的命令、类型和刷新间隔，并在 `SessionStart` 中去重、更新本项目的钩子。其他设置和钩子保留。同一版本重复运行不会再创建备份。请保存首次安装输出的备份路径。

**以后怎样热更？** 对已经使用本版保护的 Windows 会话，运行新版安装器的 `--apply`，或把配套的两条命令一起同步到用户设置。只执行 `build.py --write` 不会更新现用设置。无需手动调用钩子，也无需重启兼容的会话。

旧控制器会接管新版命令的取消，过渡期间仍用旧渲染器。等最新一次新版命令成功退出、已登记的渲染全部结束，原 Watchdog 才会换上新版控制器和渲染器。持续取消会推迟交接。切换时末尾动画可能短暂变暗。若 Watchdog、引导程序或管道协议改变，请新开会话。详见[交接条件](docs/internals.md#live-package-updates)和[多窗口实测](docs/validation.md#live-package-updates)。

只同步来自可信来源的代码。设置中包含可执行程序，摘要能发现损坏和错配，无法验证发布者身份。

**3. 如需撤销，用安装时同一版本的工具和对应备份。**

```console
python -I -S -B -X utf8 update_settings.py --restore "<安装时打印的备份绝对路径>"
```

回滚也会先备份。如果后来只改了无关设置，工具会保留它们。如果状态栏或本项目的钩子已经被修改，工具会拒绝覆盖冲突。回到兼容版本可按相同流程热更。撤销钩子会结束保护，回到旧协议时请新开会话。

## 从源码构建

[settings.fragment.json](settings.fragment.json) 只含两个配套的设置字段，**不能拿它覆盖完整的用户配置**。安装后运行时不依赖仓库路径。修改样式请编辑 [renderer.py](source/renderer.py)，再在仓库内重新打包和测试。

构建器只在打包时[缩短内部 Python 名称](docs/internals.md#name-compaction)，范围包括控制器、渲染器和管道服务。仓库源码保留可读名称。这次构建的两条命令[合计节省 979 字节](docs/validation.md#spinner-handoff)。Watchdog 和引导程序保持原样，便于[已有兼容会话直接热更](docs/validation.md#upgrading-to-shorter-names)。

```console
python -I -S -B -X utf8 build.py --write
python -I -S -B -X utf8 build.py --check
python -I -S -B -X utf8 checks/run_checks.py
```

`--write` 只更新仓库内的片段、安装脚本中的摘要和 `SHA256SUMS.txt`。`--check` 只读，要求逐字节可复现。不同 Python 或 zlib 版本可能产生不同压缩结果。普通使用者直接运行离线检查即可。详情见[构建与校验](docs/internals.md#build-and-verification)。

`--write` 和 `--check` 都会在任一命令[达到 8,000 个 UTF-8 字节](docs/internals.md#command-size-warnings)时预警。在 Windows 上，构建器还会把新生成的两条命令作为数据传给本机 Git Bash，逐字节核对。每个 Bash 入口显示 `2/2 commands intact` 就表示两条命令都完整。单独用于探测的 12,000 字节样本可能会被截断。

本机截断、无法探测或启动长度估算超限只会触发预警。跨设备同步时，请在安装前[用目标机器实测](docs/validation.md#build-time-checks)。如果单条命令自身已超过 [Windows 的 32,766 个 UTF-16 代码单元上限](docs/internals.md#windows-command-line-limit)，两个模式都会在写入文件前报错退出。

## 许可证

本项目采用源码可用许可证 [MIT + NO CLAUDE（MITNC-1.0）](LICENSE)。第 2 条将 Anthropic 等主体排除在授权范围外。根据第 2(c) 条，独立用户仍可在 Claude Code 中使用这套状态栏处理自己的事务，前提是用途与 Anthropic 无关。

`settings.fragment.json` 中的两条命令包含运行时代码。分发仓库、单独分享配置片段或这两条命令时，请一并附上 `LICENSE`，以保留第 1 条要求的声明和限制。
