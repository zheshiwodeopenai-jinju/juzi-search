# 桔子搜索 · Juzi Search

**给图文店和设计工作室用的 Windows 本地搜稿工具。** 客户发来一张旧海报的截图，把它拖进桔子搜索，就能在已收录的 PDF、CDR、AI 和 PSD 里找相似的页面和分稿。只记得海报上的几个字也能搜。

Local search for print shops and design studios. Find artwork by text, OCR or a reference image, with optional MCP access for desktop AI clients.

## 下载 Windows 版

**[下载安装包（推荐）](https://github.com/zheshiwodeopenai-jinju/juzi-search/releases/latest/download/JuziSearch-Setup-x64.exe)**　·　**[下载便携版 ZIP](https://github.com/zheshiwodeopenai-jinju/juzi-search/releases/latest/download/JuziSearch-Portable-x64.zip)**　·　[发布记录与 SHA-256](https://github.com/zheshiwodeopenai-jinju/juzi-search/releases)

适用于 Windows 10 / 11 x64，无需编译或安装 Python。安装包双击后按向导操作。便携版请完整解压，保留 `_internal` 文件夹，再运行 `桔子搜索.exe`。读取 CDR 全文需要兼容的 CorelDRAW 或 VDR。

### 让豆包帮你安装

在能操作本机并获准安装软件的 **豆包工作** 或其他电脑助手里，复制发送下面这句话。

```text
请从 https://github.com/zheshiwodeopenai-jinju/juzi-search/releases/latest 下载桔子搜索的 Windows 安装包，核对发布页的 SHA-256 后用 --install --desktop --launch 在本机安装、创建桌面快捷方式并打开，遇到系统安全提示请让我确认。
```

普通聊天或云端环境无法直接安装到你的电脑。这时点上方的安装包链接，下载后双击即可。[查看安装参数、退出码和升级说明](installer/README.md)

## 界面预览

![桔子搜索界面，输入春日市集后同时显示不同格式的稿件和命中页预览](docs/juzi-search.png)

*截图使用虚构客户和示例稿件。*

[使用说明](使用说明.md) · [接入 AI](MCP使用说明.txt) · [参与开发](CONTRIBUTING.md) · [AGPL-3.0](LICENSE)

## 第一次找稿

1. 点击 **新建客户**，选择一个或多个文件夹。先用一个小目录试试。程序只遍历你选定的目录及其子目录。
2. 识别完成后，输入稿件里的文字，例如 `春日市集 手作`。勾选 **仅搜正文**，可排除只在路径和文件名中出现的词。
3. 有参考图时，拖入图片或按 **Ctrl+V** 粘贴截图。结果按相似度排列，可以再按客户、文件格式和关键词筛选。
4. 点击预览核对对应页面。多张设计放在一页时，选择分稿放大，或切回整幅查看上下文。点击 **打开所在文件夹** 定位原稿。

默认每 12 小时增量同步。新增或修改的文件重新识别，未变化的沿用索引。按 **F5** 可立即同步。定时同步使用当前用户的 Windows 计划任务，可在左下角关闭。

## 从源码运行

使用 **Windows 10 或 11、64 位 Python 3.13**。下载源码后，在包含 `main.py` 的目录打开 PowerShell，依次执行以下命令。

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe main.py
```

第一次安装依赖需要联网。搜索、OCR 和图片比对在本机运行，无需填写 AI 密钥。运行源码版和安装版时，同一 Windows 用户会共用客户库和计划任务。请先关闭另一版本。开启自动同步时，最近启动的版本会接管计划任务。

## 格式支持

| 格式 | 可以查什么 | 需要注意什么 |
| --- | --- | --- |
| PDF | 多页正文、扫描件、页面图像 | 加密文件需先解锁，复杂排版可能影响 OCR |
| CDR | 原生文字、转曲文字、整页和页外设计 | 完整解析需要兼容的 CorelDRAW 桌面版或 VDR |
| AI | PDF 兼容画板的文字与画面 | 旧版 AI 会尝试提取文字或交给 CorelDRAW 导入 |
| PSD | 合成图、可见文字图层、独立画板 | 通常无需 Photoshop。开启“最大兼容性”有助于还原复杂效果 |

**只有 CorelDRAW 的电脑**，请先正常启动一次并完成首次设置。桔子搜索会尝试使用独立的后台实例读取临时副本。如果该版本不能独立启动，保存工作并退出 CorelDRAW 后再试。部分版本可能保留空闲后台进程。

**已有兼容的 Vectra Draw（VDR）**，可把环境变量 `VDR_EXE` 设为可信程序的绝对路径。程序要求它提供相应的 MCP 文档读取和导出接口。未设置时自动尝试 CorelDRAW。仓库不包含这两个软件。两者都不可用时，仍可按文件名和目录查找 CDR。

相似度用于排序，无法证明两张图完全相同。字体缺失、裁切、重排、内容重叠或原文件损坏都可能影响识别。正式印刷前请用设计软件核对原稿。

## 在聊天窗口找文件

点击底栏 **AI 接入**，复制通用 JSON 或 Codex TOML，合并到支持本机 MCP 标准输入输出（stdio）的客户端设置。客户端会启动 `main.py --mcp` 或 `桔子搜索.exe --mcp`，无需保持搜索窗口打开。

可以试着说「用桔子搜索在橘子公园里找和这张截图最像的三份设计稿」，再说「定位第二份文件」。搜图需要客户端能传入本地图片路径或图片数据。

| 工具 | 用途 |
| --- | --- |
| `list_customers` | 读取客户名和文件数 |
| `search_files` | 按关键词、客户和格式查找 |
| `search_image` | 对整页和分稿按相似度排序 |
| `open_file` | 用本次连接返回的文件引用打开原稿或定位文件夹 |

详见 [MCP 参数、示例与权限](MCP使用说明.txt)。

## 客户资料

索引和预览缓存在 `%LOCALAPPDATA%\JinjuDesignSearch`，其中含文件路径、识别文字和画面。请像保管客户原稿一样保管这个目录。只把 MCP 接入可信的客户端。客户端能够看到返回的文件名、路径和文字片段，也能请求打开搜索结果。

欢迎提交问题和改进。反馈时请用自行制作的示例文件，隐去客户名、联系电话和共享盘路径。开发环境、测试及打包步骤见 [参与开发](CONTRIBUTING.md)。

## 许可

桔子搜索的项目代码采用 [GNU Affero General Public License v3.0](LICENSE)（`AGPL-3.0-only`）。第三方组件遵循各自的许可证。使用的 PDF 组件为 [PyMuPDF](https://pymupdf.readthedocs.io/en/latest/about.html)。
