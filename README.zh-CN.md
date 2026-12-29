# fuck-claude-code-statusline

[English](README.md) · [验证记录](docs/validation.md) · [源码与打包方式](docs/internals.md)

在 Windows 上保留 Claude Code 的 **1 秒状态栏刷新**，减少卡顿时反复取消旧渲染进程带来的额外 CPU 开销。整套运行代码都放在用户级 `settings.json` 里，换机器时可以随设置一起同步。

```text
[My Model · HIGH] 75K/200K(38%) | ↑110K ↓3K ⚡60K(80%) $0.50 | +35/-2 | 20m25s ⠸
```

示例显示模型和推理强度、上下文用量、累计输入和输出、当前上下文中命中缓存的占比、费用、增删行数和耗时。用仓库里的[模拟输入](examples/status.json)就能预览，无需启动 Claude。

```powershell
Get-Content -Raw -Encoding utf8 examples/status.json | python -I -S -B -X utf8 source/renderer.py
```

## 为什么需要两个命令

Windows 忙起来时，上一次状态栏可能还没画完，下一次刷新已经到了。我们观察到 Claude Code 会反复启动 `taskkill /T /F` 清理旧进程树。多个窗口同时发生这种情况，会让卡顿更难恢复。

- `SessionStart` 给符合条件的新 Claude 进程启动一对 Watchdog 和控制器。**控制器会以 Windows 调试器身份附加到该 Claude 进程**，观察子进程事件。它也负责常驻渲染。
- `statusLine` 仍然每秒让 Git Bash 发起一次渲染。通常只需要 Bash 内建命令通过本机命名管道收发数据。连接不可用时可以单独启动 Python。
- 当 Claude 要取消已登记的状态栏时，控制器用这个渲染进程专属的 Windows Job Object 结束它的进程树。身份或参数对不上就交回系统处理。其他 Bash 命令、工具和会话不在取消范围内。

这里仍会创建 `taskkill.exe`。保护就绪后，匹配的请求可以省去它遍历进程树的工作。代码没有增加降频或主动跳帧策略。调试事件本身有开销，启动、恢复和系统繁忙时仍可能出现停顿。

在六轮 Windows 隔离测试中，保护就绪后接管了 **97/97** 次状态栏取消，冷启动时另有 **3 次**走了系统原有路径。[查看分组数据与限制](docs/validation.md)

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

**2. 确认目标路径后合并。** 请先结束需要保持旧版保护的会话。修改共享设置可能使原有保护自动退出。安装后新开一个 Claude 会话。

```console
python -I -S -B -X utf8 update_settings.py --apply
```

工具会备份原文件，更新 `statusLine` 的命令、类型和刷新间隔，并在 `SessionStart` 中去重、更新本项目的钩子。其他设置和钩子保留。同一版本重复运行不会再创建备份。请保存首次安装输出的备份路径。

**3. 如需撤销，用安装时同一版本的工具和对应备份。**

```console
python -I -S -B -X utf8 update_settings.py --restore "<安装时打印的备份绝对路径>"
```

回滚也会先备份。如果后来只改了无关设置，工具会保留它们。如果状态栏或本项目的钩子已经被修改，工具会拒绝覆盖冲突。回滚后重新打开会话。

## 从源码构建

[settings.fragment.json](settings.fragment.json) 只含两个配套的设置字段，**不能拿它覆盖完整的用户配置**。安装后运行时不依赖仓库路径。修改样式请编辑 [renderer.py](source/renderer.py)，再在仓库内重新打包和测试。

```console
python -I -S -B -X utf8 build.py --write
python -I -S -B -X utf8 build.py --check
python -I -S -B -X utf8 checks/run_checks.py
```

`--write` 只更新仓库内的片段、安装脚本中的摘要和 `SHA256SUMS.txt`。`--check` 只读，要求逐字节可复现。不同 Python 或 zlib 版本可能产生不同压缩结果。普通使用者直接运行离线检查即可。详情见[构建与校验](docs/internals.md#build-and-verification)。
