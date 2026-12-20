# 一起改进桔子搜索

如果你在图文店或设计工作室遇到了漏搜、找错稿或预览慢的问题，欢迎提交 Issue。提供一份能复现问题的最小样本，通常比上传整个项目文件夹更有用。

## 怎样报告问题

- 写明 Windows、Python 或打包版本。涉及 CDR 时，请写明用的是 CorelDRAW 还是 VDR，以及版本号。
- 说明文件类型、页数、大小、文字是否转曲、是否有页外设计或多个画板。
- 写出操作步骤、期望结果和实际结果。以图搜图的问题可以说明参考图是否经过裁切、旋转或重新排版。
- 请使用自制样本。不要附上真实客户原稿、客户名单、索引、预览缓存、共享盘地址、完整日志或登录凭据。检查截图中的标题栏和路径。

## 本地开发

在 Windows 上用 64 位 Python 3.13 建立独立环境。从仓库根目录运行以下 PowerShell 命令。

```powershell
py -3.13 -m venv .venv
$python = ".\.venv\Scripts\python.exe"
& $python -m pip install -r requirements-dev.txt
& $python -m pip check
& $python main.py
```

源码版和安装版默认使用同一套本地数据与计划任务。日常开发可以只运行下面的自动化测试，测试用临时目录和自制样本。手工测试请使用演示资料。不要用真实客户数据测试批量删除或迁移操作。

### 运行测试

```powershell
$env:QT_QPA_PLATFORM = "offscreen"
try {
    & $python -B -m unittest discover -s tests -v
} finally {
    Remove-Item Env:QT_QPA_PLATFORM -ErrorAction SilentlyContinue
}
```

没有设置 `VDR_EXE` 时，依赖真实 VDR 程序的集成测试会跳过。CorelDRAW 自动化通过模拟对象测试。排查显示效果时请使用普通桌面模式，离屏平台上的字体可能与桌面不同。

### 代码入口

| 想改的功能 | 从这里开始 |
| --- | --- |
| 窗口、客户管理、大图预览 | `ui.py`、`customer_dialog.py`、`viewer.py` |
| 文件扫描、索引、增量更新 | `library.py`、`worker.py`、`sync_schedule.py` |
| PDF、AI、PSD 的解析 | `pdf_reader.py`、`ai_reader.py`、`psd_reader.py` |
| CDR 解析和页外设计 | `cdr_reader.py`、`corel_reader.py`、`full_art.py` |
| 分稿、相似度、预览缓存 | `regions.py`、`visual.py`、`preview_cache.py` |
| MCP 服务和工具权限 | `mcp_server.py`、`mcp_tools.py`、`mcp_dialog.py` |

### 在本机打包

确保已关闭从当前源码目录打包的程序。以下命令使用 PowerShell 7，在 `发行版` 下生成程序目录和便携版压缩包。

```powershell
.\build.ps1 -Python $python
& $python -B package_release.py
```

如果还需要安装程序，请根据 [安装器说明](installer/README.md) 构建并验证。请勿把构建产物、虚拟环境或个人配置提交进源代码库。

## 提交改动

1. Fork 后建立一个小分支，每个拉取请求尽量只解决一个问题。
2. 增加相应的自动化测试。涉及文件解析时，请验证原稿保持不变，无法完整读取时能给出提示。
3. 运行测试并检查 `git diff --cached`，确认没有带入私有文件。
4. 在拉取请求中描述改动、测试环境和已知限制。请只提交有权按本项目许可证公开的代码和素材。
