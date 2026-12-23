# AGENTS.md

只写本项目特有、不说就容易踩坑的约定。通用做法不写在这里。

如果主目录（`git worktree list` 列出的第一个目录）下有 `.agents/AGENTS.local.md`，也要读。那是本机私有的补充规则，不进仓库，新建的 worktree 里没有它。

## 协作

- 讨论阶段不改代码，等用户明确说开始再动手。
- 汇报改动或结果时少讲底层代码细节，多讲设计、外在行为和用户可感知的变化；涉及界面改动时，优先用前后对比截图展示差异。用户明确追问细节，或改动本身主要关注底层实现而非设计和可见行为时，再重点汇报代码细节。
- push 到 `main` 会触发 `.github/workflows/build-and-release.yml`，自动打包并发布 GitHub 预发布版。push `main` 之前要先得到用户同意。
- 修 bug 或改通用代码时，放到所有用得上它的分支里最上游的那个（都用得上就放 `main`），再往下合并。新功能照常单独开分支，做完再合进 `main`。
- relay WS、和 Yakutan 之间的 IPC 这类跨端协议，改动要兼容旧版的另一端，除非用户明确说放弃旧版兼容。
- 程序运行时尽量不依赖外部资源，比如从 CDN 加载脚本或字体、调用第三方服务；确实要用时，要向用户明确说明。打包进程序的库可以按需合理使用。

## 版本与打包

- 版本号只改 `realtime_subtitle/core/config.py` 里的 `CLIENT_VERSION`。`packaging/RealtimeSubtitle.spec` 从这里读取版本号。

## 测试

- Python 用项目的 `.venv`：`.venv\Scripts\python.exe -m pytest`。不要用 `.venv\Scripts\pytest.exe`，也不要先 activate，PowerShell 的执行策略会拦。`.venv` 不在仓库里，新建的 worktree 里没有，要用主目录下的 `.venv`。依赖用 uv 同步：`uv pip install --python .venv -r requirements-dev.txt`。
- 前端：`npm test`（会先跑 `scripts/check-i18n.js`，再跑 vitest），不要用 `node --test`。新建的 worktree 里要先 `npm ci`。
- 需要 Playwright 时用 Python 版，Node 这边没有装。
- 测试里不加载真实的本地 ASR/MT 模型，也不占显存：用户平时同时开着 VRChat 等程序。
- 提交的测试夹具里不能放 `logs/` 里的真实语音转写，要用合成或脱敏的数据。
- 截图验证 UI 时，默认用程序启动时的窗口大小 350×600（逻辑像素，见 `server.py`），并考虑 DPI 缩放（`devicePixelRatio`），让截图和实际显示一致。

## 代码结构

- 字幕有三处渲染：`static/`（主窗口和 OBS 源）、`realtime_subtitle/outputs/overlay_window.py`（Qt 桌面悬浮窗）、`realtime_subtitle/outputs/vr_overlay.py`（SteamVR）。改显示逻辑时三处都要考虑。Qt 悬浮窗的文案在自己的 `_I18N_DATA` 里，不在 `check-i18n.js` 的检查范围内，要手动同步。
- 前端没有打包器：`static/js` 里的模块同时挂到 `window` 上并用 `module.exports` 导出，这样 `<script>` 和 vitest 都能直接加载。第三方库以 UMD 文件形式放进 `static/`，并在 `THIRD_PARTY_NOTICES.md` 和 `ACKNOWLEDGMENTS.md` 里登记。
- 断句规则有两份：`sentence_segmentation.py` 和 `static/js/segmentation.js`，共用 `tests/fixtures/segmentation-cases.json`，改断句时两边要一起改。做不改变行为的重构时，用 `tools/segmentation_replay.py` 逐字节对比重构前后的输出。
- 本地翻译模型（`streaming_translation/api/hymt2.py`）的提示词必须和训练模板逐字一致，不能自己新增段落。
- 字幕配对：译文显示的及时性、原文译文匹配的准确性、译文位置的稳定性，三者冲突时优先牺牲匹配准确性。也不要用"颜色变淡"之类的临时预览。`SentencePairer` 的时间常数已经用回放验证过，没有新的回放证据不要调。
- `realtime_subtitle/shared/vrchat_bridge.py` 是和 Yakutan 仓库共用的协议文件，要和 Yakutan 同名分支上的那份保持一致。
