# 画外声 · AI 视频配音工作台

画外声是一款 Windows 桌面工具，适合为无声录屏、操作教程和演示视频制作字幕与旁白。支持视频输入的千问模型可接收压缩后的无声视频，其他接入使用关键帧生成带时间轴的旁白。你可以逐句修改、试听完整配音，再导出成片。已有字幕的素材也可以直接从 SRT 或 ASS 开始编辑。

## Windows 分享版

从 [GitHub Releases](https://github.com/bikini-patrick/OffVox/releases/latest) 下载 Windows x64 压缩包，全部解压后双击 `OffVox.exe`，请将同目录的 `_internal` 运行文件夹与程序放在一起。运行需要 Microsoft Edge WebView2 Runtime，云端功能需在本机配置相应服务。

GitHub 的 Windows x64 完整包已包含离线模型，只需下载一个 ZIP。v1.3.0 新增小说配音，支持导入文本、分章试听和导出音频。

从 v1.3.0 起，软件通过 [Gitee 发行版](https://gitee.com/happy0314/OffVox/releases) 检查更新。点击左上角版本号可以手动检查或关闭自动检查。更新前会校验 Ed25519 签名和两个附件的 SHA-256。早期版本需先手动安装一次。

## 从源码启动

需要 Windows、Python 3.12 和 Microsoft Edge WebView2 Runtime。在项目根目录打开 PowerShell，运行以下命令。

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe tools/prepare_tts_model.py
.\.venv\Scripts\python.exe desktop_app.py
```

## 制作第一段配音

1. 将视频拖入左侧媒体库。在「AI 引擎」中选择服务，确认服务地址和模型支持图像输入，点击「AI 生成内容字幕」。使用已有台词时，点击「导入字幕」并选择字幕文件。
2. 在「字幕与配音脚本」中校对画面描述和时间。双击片段可修改读音、译文或注释，也可在读法中插入 `[停顿]`。
3. 在「配音音色」中选好声音，点击「一键合成配音」。生成后用播放控件试听全片，使用 A/B 切换原声和混音。
4. 点击「导出视频」，按需选择字幕烧录、是否保留原声、分辨率和格式。支持 MP4/H.264 和 MOV/ProRes。下次需要继续编辑时，可保存为 `.offvox.json` 项目（支持打开旧版 `.shenghua.json`）。

### 切换视频素材

在同一次编辑中，切换素材会保留每段视频的字幕、已合成的配音和波形、音色与语速，以及各自的撤销记录。切走后才完成的字幕和配音会回到原视频。保存项目可保留各素材的字幕，重新打开项目后如需试听全片，请重新合成配音。

### 长视频解析

「AI 生成内容字幕」会把视频均分为最长 60 秒的片段。支持视频输入的千问模型接收无声视频，其他视觉服务根据画面变化约每 2–5 秒取一帧。每段会参考前文，最后分批统一润色，校验每句的配音时长。长视频会增加 API 调用量，超时后客户端会缩小批次并最多重试三次。

可在字幕栏暂停、继续或取消。已发出的请求可能仍在服务端执行。中断后用同一视频、模型、服务地址和语速再次生成，即可自动从已完成的片段或润色批次继续。进度和字幕文本保存在本机 `%LOCALAPPDATA%\ShengHua\caption_resume`，生成成功后清除。当前未完成的片段需重新处理。

如果某句旁白超过可用时长，画外声会尝试精简。仍然超长的字幕会保留在编辑器里，生成完成后会提示行号。建议在合成配音前检查这些行。

## 配音编辑与音频处理

- 「AI 对话」可以结合当前字幕润色台词，选取修改后的字幕应用到脚本，也可以朗读回复。
- 「克隆音色」支持从麦克风录音或导入音频。可选本地 ZipVoice 或阿里云克隆。本地模式首次下载模型，此后可离线使用。
- 「AI 人声分离（保留原 BGM）」使用随附的 Spleeter 模型在本机提取伴奏。保存 WAV 后即可在工作台试听，也可以直接导出仅保留伴奏的视频。
- 修改字幕后可逐句重配并查看时间轴更新。预览画框会根据窗口宽高自动缩放，支持横屏和竖屏。

## 服务与密钥

| 用途 | 可选服务 |
| --- | --- |
| 画面理解与字幕 | Qwen、OpenAI、Gemini、DeepSeek 接口配置，或自行部署的 OpenAI 兼容视觉服务。画面分析需要所选端点和模型支持图像输入。 |
| 语音合成 | 默认使用 Edge TTS，也可手动选择阿里云百炼、OpenAI、内置 MeloTTS 或本机克隆音色。 |

在「AI 引擎」中选中服务并输入 API Key，按 **Enter** 或离开输入框即可保存。看到「已在本机保存」后，下次启动会自动使用。输入新值可替换，点击「清除已存密钥」可删除该服务的记录。

密钥按服务保存在 `%LOCALAPPDATA%\ShengHua\credentials.sqlite3`，使用 Windows 当前用户的 DPAPI 加密。也可以通过环境变量提供密钥：`DASHSCOPE_API_KEY`、`OPENAI_API_KEY`、`GEMINI_API_KEY` 和 `DEEPSEEK_API_KEY`。阿里云和 OpenAI 配音优先读取各自的配音密钥，其次读取对应视觉服务的密钥，再读取环境变量。

## 本地数据与云端请求

- 视频预览、时间轴编辑和视频渲染在本机完成。调用云端画面分析时，客户端会按所选模型发送压缩关键帧或无声视频片段。在线配音会发送待合成的台词，阿里云声音克隆会发送选中的参考音频片段。
- 项目和自动草稿保存素材路径、台词与编辑设置，密钥单独存储。分享项目或提交问题报告前，请检查素材路径、截图与台词中是否含有私人内容。
- 密钥数据库及其 SQLite 日志文件已列入 Git 忽略规则。配音缓存位于本机的 `%LOCALAPPDATA%\ShengHua\tts_cache`。

## 测试与打包

在安装好依赖的虚拟环境中运行以下命令。构建脚本使用当前环境中的 Python。

```powershell
.\.venv\Scripts\Activate.ps1
python -m unittest discover -s tests -q
.\build_exe.ps1
```

构建完成后，可从 `dist/webview/OffVox/OffVox.exe` 启动客户端。`release/` 下生成包含程序和第三方声明的 Windows 压缩包及 SHA-256 校验文件。桌面入口在 `desktop_app.py`，字幕和配音处理在 `app.py`，界面由 `shenghua_studio_redesign.html` 与 `web/` 提供。

## 许可证

画外声项目的自有源码采用 **Mozilla Public License 2.0（MPL-2.0）**，完整条款见 [LICENSE](LICENSE)。

你可以使用、修改和商用画外声。分发客户端或其修改版时，须让接收者能够取得该版本中受 MPL 保护的文件源码（含修改），并告知获取方式。独立新增且不含受保护代码的文件可以采用其他许可证。

第三方组件的来源及许可见 [第三方组件声明](THIRD_PARTY_NOTICES.md) 和 [随附许可证](packaging/licenses/)。

普通本地打包无需私钥。官方维护者使用额外的 -SignRelease 参数生成签名清单。仓库只包含验证公钥，签名私钥由发布者在仓库外单独保管。
