# TeacherHelper 内部实现契约（v1 历史 + v2 索引 + v3 增补 + v4 当前）

> **v1 历史声明**：§0–§5 为并行实现阶段（v1，仅 OpenAI 兼容通道）的原始契约，仅作历史参考；其中“仅 OpenAI”“无 WorkBuddy/工作区”“6 组设置”“5 条验收”等表述**已被 v2 实现覆盖**，不再代表当前代码。当前生效的契约与模块接口以下方追加的 **§6 v2 契约与模块接口索引**、**§7 v3 增补（1.1.0 扫码登录）**、**§8 v4 增补（1.2.0 WorkBuddy 快路径联网搜索）** 及源码为准（实现语义与验收数值见 `docs/ARCHITECTURE.md`、`docs/ACCEPTANCE.md`）。
>
> v1 原文保留说明：若旧文与 v2/v3/v4 冲突，以 v2/v3/v4 为准（尤其在模型通道、设置分组、工作区/会话持久化、来源渲染方式、导出口令语义、WorkBuddy 账号添加方式、vault 可选语义、联网搜索默认与迁移行为方面）。当前版本号 `1.2.0`。

## 0. 产品与硬约束
- 名称：老师授课 AI 助手（包名 TeacherHelper），界面语言：简体中文。
- 运行：Windows 10/11 x64，触摸一体机，性能一般，可能无独显；桌面窗口 1440x900 默认，兼容 1920x1080。
- 数据目录默认 D:\TeacherAgent；不可写时由用户选择目录；指针写到 exe 同级 storage_path.txt 与 %LOCALAPPDATA%\TeacherHelper\storage_path.txt（两者都尽力写，读取时 exe 同级优先）。
- 配置、日志、缓存、离线模型全部在数据目录下，绝不写系统盘固定路径（除指针文件）。
- API Key 只允许存 DPAPI 密文；导出时只有用户提供口令才以 AES-256-GCM/PBKDF2 加密导出；日志、诊断、异常信息中禁止出现明文 Key 或完整 Authorization。
- 外部调用（LLM、搜索、在线 ASR、模型下载）必须有超时、有限重试（LLM 首 token/网络/5xx 完全无响应重试 1 次；搜索 1 次；在线 ASR 1 次）、可读中文错误，且不得阻塞 UI 线程。
- LLM 总硬超时默认 40s；首 token 目标 8s；到总超时仍有输出时保留部分回答、标记 timed_out 并允许「继续」。完全无响应时重试 1 次后报错并提供「重试」。
- 来源规则：配置搜索 API 且成功 -> 最多 4 条真实结果，baike.baidu.com 优先，其次 wikipedia / gov / edu / org；无搜索能力或失败 -> 仅返回 1 条百度百科搜索入口，verified=False，snippet="搜索入口，未核实条目"，严禁编造条目链接。若搜索成功但没有百度百科条目，可在真实结果后追加 1 条未核实搜索入口并给出 notice。
- UI 禁止假进度条；只显示真实状态：就绪 / 识别中 / 思考中 / 正在生成 / 已停止 / 已超时 / 错误，并显示真实耗时。
- 不引入 GPL 代码；不复用 NextChat/LobeChat 等应用源码（全部自研），库依赖见 THIRD_PARTY_NOTICES.md。

## 1. 目录与归属
- 后端（subagent core）：app/__init__.py、app/core/**、tests/conftest.py、tests/mock_openai.py、tests/test_core_*.py
- 界面（subagent ui）：app/main.py、app/__main__.py、app/ui/**、tests/test_ui.py、docs/screenshots/**
- 打包/文档（subagent pkg）：scripts/**、packaging/**、assets/**、README.md、docs/ARCHITECTURE.md、docs/DEPLOYMENT.md、docs/USER_GUIDE.md、THIRD_PARTY_NOTICES.md、.gitignore
- 协调者保留：docs/CONTRACTS.md、docs/ACCEPTANCE.md、最终验收与修订；任何一方不得修改别人的文件。

## 2. app/core 接口

### app/__init__.py
```python
__version__ = "1.0.0"   # v1 历史值；v2/v3/v4 当前值见源码与页首
APP_NAME = "TeacherHelper"
APP_DISPLAY_NAME = "老师授课 AI 助手"
```

### app/core/errors.py
```python
class AppError(Exception):
    def __init__(self, message: str, *, code: str = "app_error", detail: str = ""): ...
class ConfigError(AppError): ...
class SecretError(AppError): ...
class StorageError(AppError): ...
class LLMError(AppError):
    def __init__(self, message: str, *, code: str = "llm_error", retryable: bool = False,
                 partial_text: str = "", first_token_seconds: float | None = None,
                 elapsed_seconds: float = 0.0, attempts: int = 1): ...
class SearchError(AppError): ...
class ASRError(AppError):
    def __init__(self, message: str, *, code: str = "asr_error"): ...
```

### app/core/paths.py
```python
DEFAULT_STORAGE_ROOT = Path("D:/TeacherAgent")
@dataclass(frozen=True)
class StoragePaths:
    root: Path
    config_file: Path      # root/config.json
    logs_dir: Path         # root/logs
    cache_dir: Path        # root/cache
    models_dir: Path       # root/models
    @classmethod
    def from_root(cls, root: str | Path) -> "StoragePaths": ...
    def ensure(self) -> None: ...   # 创建全部目录，失败抛 StorageError
def app_dir() -> Path: ...          # frozen: exe 所在目录；源码: 项目根
def system_drive() -> str: ...      # 如 "C:"
def is_on_system_drive(path: str | Path) -> bool: ...
def probe_writable(directory: str | Path) -> tuple[bool, str]: ...  # 实际写删临时文件
def load_pointer(app_dir: Path) -> Path | None: ...
def save_pointer(app_dir: Path, root: Path) -> None: ...  # 写 exe 同级和 LOCALAPPDATA，失败不抛
def bootstrap_storage(app_dir: Path, *, explicit: str | None = None, env: Mapping[str, str] | None = None,
                      interactive: Callable[[str], str | None] | None = None) -> StoragePaths: ...
# 顺序：explicit -> TEACHER_AGENT_HOME -> pointer -> 各盘已有 TeacherAgent/config.json -> D:\TeacherAgent 可写
#       -> interactive(prompt_reason) 选择（要求非系统盘可写，必要时允许同盘但提示）；取消抛 StorageError("未选择可写的数据目录")
def switch_storage_root(old: StoragePaths, new_root: str | Path, app_dir: Path) -> StoragePaths: ...
# 校验可写、建目录、复制旧 config.json（若新目录没有）、保存指针；返回新 paths
```

### app/core/security.py
```python
def dpapi_available() -> bool: ...
def protect_secret(plaintext: str) -> str: ...   # 空串返回 ""；否则返回 "dpapi:v1:<base64>"；失败抛 SecretError
def unprotect_secret(token: str) -> str: ...     # 空串返回 ""；支持 "dpapi:v1:" 前缀；失败抛 SecretError
def is_protected_secret(value: str) -> bool: ...
def encrypt_export_secret(plaintext: str, passphrase: str) -> dict:
    # {"alg": "AES-256-GCM", "kdf": "PBKDF2-SHA256", "iterations": 600000, "salt": b64, "nonce": b64, "ciphertext": b64}
def decrypt_export_secret(payload: Mapping, passphrase: str) -> str: ...  # 错口令/损坏抛 SecretError("导出密码错误或文件已损坏")
```

### app/core/config.py
```python
DEFAULT_SYSTEM_PROMPT = ("你是一位面向中小学与大学课堂的 AI 助教...")  # 含：准确、口语化、分点、不过度冗长、不确定要说明、禁止输出 URL/参考资料列表
DEFAULT_LLM_BASE_URL = "https://api.deepseek.com/v1"
DEFAULT_LLM_MODEL = "deepseek-chat"

@dataclass class LLMConfig:
    base_url: str = DEFAULT_LLM_BASE_URL
    model: str = DEFAULT_LLM_MODEL
    api_key_enc: str = ""
    temperature: float = 0.3
    max_tokens: int = 1024
    system_prompt: str = DEFAULT_SYSTEM_PROMPT
    first_token_timeout: float = 8.0
    total_timeout: float = 40.0
    max_history_messages: int = 12

@dataclass class SearchConfig:
    provider: str = "none"            # none | tavily | bocha | searxng | wikipedia
    api_key_enc: str = ""
    base_url: str = ""                # searxng 必填；其它可空
    timeout: float = 8.0
    max_results: int = 4

@dataclass class ASRConfig:
    mode: str = "offline"             # offline | online | disabled
    offline_model_path: str = "models/vosk-model-small-cn-0.22"  # 相对数据目录或绝对路径
    online_base_url: str = "https://api.openai.com/v1"
    online_model: str = "whisper-1"
    online_api_key_enc: str = ""
    silence_seconds: float = 1.5
    max_record_seconds: float = 15.0
    recognize_timeout: float = 5.0

@dataclass class UIConfig:
    font_scale: float = 1.0           # 0.9 ~ 1.4

@dataclass class AppConfig:
    version: int = 1
    llm: LLMConfig = field(default_factory=LLMConfig)
    search: SearchConfig = field(default_factory=SearchConfig)
    asr: ASRConfig = field(default_factory=ASRConfig)
    ui: UIConfig = field(default_factory=UIConfig)
    def sanitize(self) -> "AppConfig": ...   # 数值限幅、非法枚举措默认、字符串 trim，返回自身或新对象
    def to_dict(self) -> dict: ...           # asdict，含 *_enc 字段
    @classmethod
    def from_dict(cls, data: Mapping) -> "AppConfig": ...  # 缺失字段补默认；未知字段忽略；绝不接受明文 api_key 字段

class ConfigManager:
    def __init__(self, paths: StoragePaths): ...
    @property def config(self) -> AppConfig: ...
    @property def config_path(self) -> Path: ...
    def load(self) -> AppConfig: ...   # 不存在则生成默认并保存；损坏则备份为 config.json.corrupt-<ts> 并生成默认
    def save(self, config: AppConfig | None = None) -> None: ...  # 校验/写临时文件/os.replace + config.json.bak
    def get_llm_api_key(self) -> str: ...
    def get_search_api_key(self) -> str: ...
    def get_asr_online_api_key(self) -> str: ...
    def set_llm_api_key(self, plaintext: str) -> None: ...   # 空串清除；否则 DPAPI
    def export_config(self, target: Path, *, passphrase: str | None = None) -> None: ...
    # 格式 {"format":"teacher-helper-config","version":1,"exported_at":iso,"config":{...无 *_enc...},"secrets":{...可选}}
    # passphrase 为空/None 不导出 Key；否则 secrets 各项为 encrypt_export_secret 结果；空 Key 不写
    def import_config(self, source: Path, *, passphrase: str | None = None) -> AppConfig: ...
    # 校验 format/version；文件有 secrets 而无口令 -> ConfigError("该配置文件包含加密的 API Key，请输入导出密码")
    # 解密失败 -> ConfigError（保留中文原因）；无 secrets 时保留本机现有 *_enc Key；导入后立即保存并返回新配置
    def export_has_secrets(self, source: Path) -> bool: ...   # 供 UI 判断是否需要询问口令
```

### app/core/logging_setup.py
```python
def setup_logging(logs_dir: Path, level: int = logging.INFO) -> logging.Logger: ...  # 幂等；RotatingFileHandler 2MB x 3；UTF-8；logger 名 "teacherhelper"
def get_logger(name: str = "teacherhelper") -> logging.Logger: ...
```

### app/core/llm.py
```python
@dataclass class LLMResult:
    text: str
    finish_reason: str                 # stop | length | timeout | cancelled
    timed_out: bool = False
    first_token_seconds: float | None = None
    elapsed_seconds: float = 0.0
    attempts: int = 1
    cancelled: bool = False

class LLMStreamHandle:
    def cancel(self) -> None: ...      # 线程安全；0.3s 内让流退出
    @property def cancelled(self) -> bool: ...

def build_chat_url(base_url: str) -> str: ...
# "https://x/v1" -> ".../v1/chat/completions"; 已以 /chat/completions 结尾则原样；去尾部 /
def build_messages(system_prompt: str, history: Sequence[Mapping[str, str]], user_text: str) -> list[dict]: ...
# 返回 [{"role":"system",...}, *history 中 role in (user, assistant) 的条目, {"role":"user","content":user_text}]
def stream_chat(config: LLMConfig, api_key: str, messages: Sequence[Mapping[str, str]], *,
                on_first_token: Callable[[], None] | None = None,
                on_delta: Callable[[str], None] | None = None,
                handle: LLMStreamHandle | None = None,
                sleep: Callable[[float], None] = time.sleep,
                deadline_seconds: float | None = None) -> LLMResult: ...
```
要点：
- 使用 http.client（stdlib）+ socket 0.2s 轮询 read1(4096)，支持 HTTPS，自行解析 SSE；不得用会阻塞取消的整段 read。
- 无内容（首 token 超时/连接失败/网络错误/HTTP 429/5xx）且未取消且剩余总时间 > 1s 时重试 1 次，退避 0.4s；401/403/404/400 不重试。
- 总超时先于任何事触发：若已有部分内容则返回 LLMResult(text=已收到, finish_reason="timeout", timed_out=True, ...)；若完全无内容则抛 LLMError(code="timeout_no_content", retryable=True, ...)。
- 流中途断网：抛 LLMError(code="network", partial_text=..., ...)；流中途主动取消：返回 finish_reason="cancelled", cancelled=True, text=partial.
- 首 token 超时且重试后仍无内容：抛 LLMError(code="first_token_timeout", message 可读, retryable=True).
- 非 2xx：读取错误体（最多 4KB，解析 error.message），映射中文文案（401 Key 无效/403 无权限/404 地址或模型不存在/429 频繁或额度/5xx 服务不可用）。
- 支持非流式 JSON 兜底（服务端忽略 stream 返回 application/json 时解析 choices[0].message.content）。
- 忽略 reasoning_content；只把 delta.content 当正文。finish_reason=="length" 透传。
- 支持 `deadline_seconds` 覆盖本次总超时（诊断/测试用）；默认取 config.total_timeout。
- 不得记录 API Key。

### app/core/search.py
```python
@dataclass class SourceItem:
    title: str
    url: str
    source_name: str
    snippet: str = ""
    verified: bool = True
    is_search_entry: bool = False
    def to_dict(self) -> dict: ...

@dataclass class SearchOutcome:
    sources: list[SourceItem]
    used_fallback: bool
    notice: str = ""
    provider: str = "none"
    elapsed_seconds: float = 0.0

def extract_keyword(question: str) -> str: ...
def baike_search_url(keyword: str) -> str: ...   # https://baike.baidu.com/item/{quote(keyword, safe="")}
def fallback_sources(question: str) -> list[SourceItem]: ...
# 有且仅有 1 条：title=f"百度百科：{keyword}（搜索入口）", url=baike_search_url(keyword), source_name="百度百科",
# snippet="搜索入口，未核实条目", verified=False, is_search_entry=True
def search_sources(cfg: SearchConfig, api_key: str, question: str, *, timeout: float | None = None) -> SearchOutcome: ...
```
要点：
- provider == "none" 或空：直接 fallback；notice="未配置联网搜索，以下为搜索入口，未核实条目。"
- 支持 tavily（POST https://api.tavily.com/search，body 含 api_key/query/max_results/search_depth=basic/include_answer=false）、
  bocha（POST https://api.bochaai.com/v1/web-search，Bearer，body {query,summary:true,count}，解析 data.webPages.value[] 的 name/url/snippet/summary/siteName）、
  searxng（GET {base_url}/search?q=...&format=json，解析 results[]）、
  wikipedia（GET https://zh.wikipedia.org/w/api.php?action=query&list=search&srsearch=...&format=json&utf-8=1&srlimit=3，User-Agent "TeacherHelper/1.0"）。
- 每次外部搜索最多尝试 1 次重试（总时间受 timeout 限制）；失败或 0 条真实结果 -> fallback + notice="联网搜索不可用或没有结果（原因），以下为搜索入口，未核实条目。"（原因简洁、不含 Key）。
- 真实结果过滤：仅 http/https、有主机名；去重；摘要去 HTML、压空白、截 120 字；最多 cfg.max_results 条；排序：baike.baidu.com 优先，其次 wikipedia，其次 .gov/.edu/.org，再其余。
- 若真实结果非空但无百度百科：在末尾追加 1 条 fallback 搜索入口（verified=False），notice="未找到百度百科条目，附百度百科搜索入口（未核实）。"
- 不得在无真实结果时返回任何其它链接。

### app/core/asr.py
```python
SAMPLE_RATE = 16000
def normalize_asr_text(text: str) -> str: ...  # 去掉汉字之间的空格，保留英文/数字间空格，strip
def pcm_to_wav(pcm: bytes, samplerate: int = SAMPLE_RATE) -> bytes: ...
def resolve_model_path(cfg: ASRConfig, storage_root: Path) -> Path: ...
def list_input_devices() -> list[dict]: ...   # [{"index","name","max_input_channels","default_samplerate"}]；失败返回 []
def warm_up_offline_model(model_path: str | Path) -> None: ...  # 失败静默（记录日志），供录音开始时后台预热
class AudioRecorder:
    def __init__(self, *, samplerate: int = 16000, silence_seconds: float = 1.5,
                 max_seconds: float = 15.0, speech_rms: int = 500, silence_rms: int = 400,
                 device: int | None = None): ...
    def start(self) -> None: ...   # 无麦克风/权限失败抛 ASRError(code="no_microphone", 中文说明+设置路径提示)
    def stop(self) -> bytes: ...   # 线程安全，返回 s16le PCM；未在录音返回 b""
    def cancel(self) -> None: ...  # 丢弃并停止
    @property def elapsed(self) -> float: ...
    @property def is_recording(self) -> bool: ...
    @property def finished(self) -> bool: ...       # 静音/超时自动结束或已 stop
    @property def stop_reason(self) -> str: ...     # "manual" | "silence" | "max_duration" | "cancelled" | ""
    @property def speech_detected(self) -> bool: ...
# 静音自动结束：仅在检测到说话后连续静音 silence_seconds（0 表示关闭）；未说话则到 max_seconds 结束。
def transcribe_offline(pcm: bytes, model_path: str | Path, *, timeout: float = 5.0) -> str: ...
# 校验模型目录（含 am/final.mdl 或 conf/model.conf 等）；vosk 导入失败/模型缺失/超时/无语音 -> ASRError 可读中文；
# 识别耗时超过 timeout 抛 ASRError(code="asr_timeout")；模型加载+识别总时长都受限；缓存已加载模型减少二次延迟。
def transcribe_online(pcm: bytes, cfg: ASRConfig, api_key: str, *, timeout: float | None = None) -> str: ...
# POST {online_base_url}/audio/transcriptions，multipart，file=audio.wav(16k mono)，model，language=zh，response_format=json
# 超时/网络/401/5xx 重试 1 次后抛 ASRError；错误中文可读，不含 Key。
def recognize(pcm: bytes, cfg: ASRConfig, storage_root: Path, *, online_api_key: str = "") -> str: ...
# mode offline -> transcribe_offline；online -> transcribe_online；disabled -> ASRError("语音识别已关闭，请使用键盘输入。")
```

### app/core/diagnostics.py
```python
@dataclass class CheckResult:
    name: str
    status: str          # ok | warn | fail | skip
    detail: str
    elapsed_ms: int = 0

def run_self_check(*, config: AppConfig, paths: StoragePaths, app_version: str,
                   llm_api_key: str = "", search_api_key: str = "", asr_online_api_key: str = "",
                   on_progress: Callable[[CheckResult], None] | None = None) -> list[CheckResult]: ...
# 依次检查：存储路径（写测试 + 是否系统盘警告 + 列出 config/logs/models 路径）、
# 麦克风（设备列表 + 尝试打开 0.2s 输入流，失败给 Windows 隐私设置提示）、
# 语音识别（offline: vosk 可导入 + 模型目录存在；online: 配置完整；disabled: skip）、
# 模型 API 连通性与首 token（用最小请求 "请只回复：你好"，max_tokens=8，超时 min(配置, 首token 15s/总 20s)，报告耗时或中文错误）、
# 搜索服务（none: 说明将回退百科搜索入口；其它：真实调用 search_sources("光合作用") 报告结果数与耗时/错误）。
# 每项异常都捕获成 fail/warn，绝不抛出；结果顺序固定。
def format_report(results: Sequence[CheckResult], *, app_version: str, paths: StoragePaths, config_path: Path) -> str: ...
# 纯文本，多行：[通过]/[警告]/[失败]/[跳过] 名称（耗时）
  详情；顶部含时间、版本、配置路径。
```

### app/core/markdown_render.py
```python
def latex_to_readable(expr: str) -> str: ...
# 常见 LaTeX -> 可读 Unicode/文本：\times ×, \cdot ·, \pm ±, \le/\leq ≤, \ge/\geq ≥, \neq ≠, \approx ≈,
# \rightarrow/\to →, \infty ∞, \degree/^\circ °, \% %, \frac{a}{b} -> (a)/(b), \sqrt{x} -> √(x),
# _2/^2 -> 下标/上标（数字），去掉 \left \right \, \; \!；未知命令保留可读文本（去反斜杠），不抛异常。
def render_markdown(text: str) -> str: ...
# 返回可安全交给 QTextBrowser.setHtml 的 HTML 片段：
# - Python-Markdown（extensions: fenced_code, codehilite, tables, sane_lists, nl2br），codehilite noclasses=True 并设置 pygments_style="friendly"
# - 预处理 $...$ / $$...$$ 为可读数学代码片段（占位符方案，避免被 Markdown 破坏）
# - 流式半截代码块：围栏数为奇数时临时补一个 closing fence
# - 白名单 sanitize：去掉 script/style/iframe/object/embed/img/svg/math/form/input 等；去掉事件属性和 javascript: 链接；
#   允许标签：p br h1..h4 ul ol li strong em code pre span blockquote table thead tbody tr th td hr a div；
#   允许属性：a[href] 仅 http/https（加 rel="noopener noreferrer" target="_blank"）；span[class,style 仅颜色/背景/字重/斜体]；code/pre/div[class,style 同上]；
#   未知标签转义为文本；移除图片（保留 alt 文本，不发任何网络请求）。
# - 不得保留 <img>、<script>、onerror=、javascript:。
```

## 3. UI 接口与行为（app/ui）
- 入口 app/main.py: `main(argv: list[str] | None = None) -> int`；支持 `--storage-dir PATH`；创建 QApplication、设置应用名/图标、bootstrap_storage（若返回需交互则 QFileDialog.getExistingDirectory；取消则 QMessageBox 后退出）、ConfigManager.load、setup_logging、MainWindow.show、exec。安装 sys.excepthook：写日志 + QMessageBox，不静默崩溃。
- app/__main__.py: `from app.main import main; raise SystemExit(main())`。
- MainWindow(QMainWindow)：
  - 中央 QStackedWidget 三视图：HomeView(0) / SettingsView(1) / AboutView(2)；顶部细导航（仅主页显示，设置/关于不喧宾夺主；设置页与关于页提供「返回授课」按钮）。
  - 状态栏或主页头部显示版本/就绪状态；窗口标题「老师授课 AI 助手」。
  - 关闭窗口时：停止正在进行的 LLM（handle.cancel）、停止录音、等待后台线程（有界 join <1s），不崩溃。
- HomeView：
  - 顶部提问区：大号多行输入框（Enter 发送，Shift+Enter 换行；可编程测试 setPlainText + send 按钮）；大按钮「发送」「🎤 说话」（点击开始/再点结束；按住 >=400ms 释放结束；提示「静音 1.5 秒自动结束」）；「新对话」。录音中按钮显示「⏹ 结束说话（3.2s）」，状态「识别中 0.5s」并实时计时（QTimer 100ms）。识别期间禁止再次发送/录音；识别完成只把文本填入输入框并聚焦，绝不自动发送；识别失败/无麦克风/模型缺失 -> 状态区可读中文提示并自动降级为键盘输入，不弹模态阻塞（可选 toast/状态标签）。
  - 发送前取输入框文本并清空？流式开始后清空输入框（保留到请求成功启动更友好）；追加 user 消息到对话；组装 messages（system + 最近 max_history_messages 条历史 + 新 user），历史只含已完成/部分 assistant；清空输入框。
  - 流式线程：LLM 在工作线程（QThread 或 threading.Thread + Qt Signal）；on_first_token -> 状态「正在生成」；on_delta -> 累积文本并节流（约 50ms）调用 render_markdown 更新回答区与耗时；QTimer 每 100ms 更新真实 elapsed。状态顺序：思考中（0s↔首 token）→ 正在生成（首 token 后）→ 就绪/已超时/已停止/错误。
  - 回答区：QTextBrowser（只读、可选文本、链接外部打开：anchorClicked -> webbrowser.open；禁止远程资源；开启触控滚动 QScroller）。展示多轮对话（用户问题 + 助手回答），流式当前回答以 Markdown 渲染；流式期间保持滚动到底部（若用户上翻不强制？可简单保证最新）。欢迎语为空对话占位。
  - 结束处理：
    - 正常：把 assistant 完整文本加入历史；状态「就绪 · 用时 X.Xs」；隐藏继续/重试横幅。
    - timed_out（有部分文本）：保留部分文本进历史；显示黄色横幅「已超时，以上为部分回答」+「继续」按钮；点继续 -> 把 continuation 指令作为新 user 追加（messages 含部分回答），状态重新「思考中」，新流式内容追加到同一回答（可用空行分隔）或新助手气泡；再次超时仍可继续。
    - 错误（LLMError）：若 partial_text 非空保留并加入历史；显示红色错误横幅（消息 + 已重试次数）+「重试」按钮（重发同一最新问题，不重复添加用户气泡）；完全无响应：自动重试已在后端完成 1 次后显示错误。401/403 等可给「打开设置」快捷按钮（可选）。
    - 停止：调用 handle.cancel()；保留已输出内容，状态「已停止」，不显示错误横幅；按钮恢复。
  - 底部固定参考资料区：标题「参考资料」；有真实来源时显示卡片/列表：标题（可点击打开系统浏览器）、来源名徽标、URL 可读缩写、一句话摘要（有则显示）；未核实搜索入口用醒目样式并标「未核实」；notice 以提示行显示；搜索进行中显示「正在检索参考资料…」；搜索失败/无搜索配置时仍展示 fallback 条目。点击任何来源必须调用系统浏览器（webbrowser.open 或 QDesktopServices.openUrl），不是内嵌浏览。搜索与 LLM 并发（各自后台线程），不互相阻塞；搜索线程结束独立更新来源区；新对话开始后忽略旧线程结果（代次 token 比较）。
  - 工具栏：新对话（清空历史/回答/来源/停止当前请求，输入聚焦）、停止（生成中才可用）、复制回答（复制当前最后一条 assistant 原始 Markdown，按钮短暂显示「已复制」）、全屏/上课模式（切换：全屏 + 字号>=24px + 高对比暗色 + 隐藏设置/关于/复制等多余按钮；按钮文字「退出上课模式」；Esc/F11 退出）。上课模式必须仍可输入/说话/发送/停止/查看来源。
  - 无假进度条。
- SettingsView（QScrollArea，分组 QGroupBox）：
  - 顶部/底部显著显示当前配置文件完整路径（只读可选中文本）。
  - 分组：模型 API（Base URL、API Key QLineEdit Password + 显示切换、状态标签「已保存 Key（留空保持不变）」、Model、Temperature、最大输出长度、系统提示词多行）、联网搜索（provider 下拉：关闭/Tavily/博查/SearXNG/维基百科；API Key；Base URL 仅 SearXNG 显示/可编辑；超时；结果数）、语音识别（模式：离线 Vosk/在线 OpenAI 兼容/关闭；离线模型目录 + 浏览；在线 Base URL/模型/API Key；静音自动结束秒；最长录音秒；识别超时秒）、响应超时（首 token 目标秒、整体硬超时秒、历史消息条数，tooltip 说明 1–60 / 5–180 / 0–40）、存储路径（当前数据目录只读、配置路径、更改数据目录…（QFileDialog + switch_storage_root，成功后更新应用 paths/config manager/日志）、打开数据目录、导出配置…、导入配置…）、界面字号（滑块/下拉 90%–140%，说明上课模式自动 >=24px）。
  - 导出：QFileDialog.getSaveFileName，默认 exports/teacher-helper-config-YYYYMMDD.json；询问是否包含 API Key：QMessageBox/自定义对话框 Yes/No/Cancel；Yes -> 输入导出密码（两次确认，至少 6 位）-> ConfigManager.export_config(passphrase)；No -> 无 Key 导出。成功提示路径。
  - 导入：QFileDialog 选择；ConfigManager.export_has_secrets 为真 -> QInputDialog 密码；调用 import_config；失败 QMessageBox 中文错误；成功刷新全部控件、应用新配置、重建日志目录、提示「已导入并生效」。
  - 「保存设置」大按钮：写回配置（处理 Key 留空保持/新值覆盖；清空 Key 可用单独「清除已保存 Key」按钮或输入清除），ConfigManager.save；立即应用字号/超时等（下次请求生效，无需重启）；校验失败给出中文提示并聚焦；成功后状态「已保存并生效 · HH:MM:SS」并刷新本页路径；不弹出冗长模态。
  - 离开设置页若有未保存改动：可保留控件值或提示，不强制；简单为先不自动保存。
- AboutView：
  - 应用名/版本、技术栈说明、当前数据目录/配置路径、离线模型状态、开源许可摘要（PySide6 LGPLv3、Vosk Apache-2.0、模型 Apache-2.0 等，指向 THIRD_PARTY_NOTICES.md）。
  - 「一键自检」大按钮：后台线程调用 run_self_check（传入当前配置与解密后的 keys、paths、version），实时显示「正在检查…」；完成后 QTextEdit 只读显示 format_report；「复制自检结果」到 QApplication.clipboard；期间禁止重复触发；不阻塞 UI。
  - 已知限制简述（离线小模型准确率、无搜索 Key 时只显示未核实入口、公式用可读文本替换 LaTeX 等）。
- Theme（app/ui/theme.py）：
  - 生成 QSS；普通模式浅色高对比（白/深蓝灰/蓝 accent），字号基准 18px、回答 20px、输入 21px、按钮最小高度 52px；上课模式暗底(#0B1020)白字(#F8FAFC)+黄 accent(#FDE047)，基准 >=24px、回答 28px、输入 28px、按钮最小高度 64px、隐藏次要控件；font_scale 设置缩放普通模式（class 模式不低于 24px）。
  - 主要控件 objectName 供 QSS 与测试定位：homeView、settingsView、aboutView、questionEdit、sendButton、talkButton、stopButton、newChatButton、copyButton、classModeButton、statusLabel、elapsedLabel、answerBrowser、sourcesBrowser、continueBar、errorBar、settingsSaveButton、configPathLabel、diagnoseButton、diagnoseOutput 等（可补充）。
- 测试：tests/test_ui.py 用 pytest-qt + QT_QPA_PLATFORM=offscreen + 本地 mock server；覆盖：发送打字问题流式显示、来源 fallback 标注、错误 Key 显示错误且可重试、超时部分回答 + 继续、停止、清空新对话、设置保存后配置生效/Key 不落明文、字号/上课模式 QSS、诊断按钮结果复制、导出/导入（可绕过对话框直接调 ConfigManager 或 monkeypatch QFileDialog）。测试结束等待所有线程退出。

## 4. 打包/运维/文档（subagent pkg）
- requirements.txt（运行+构建）：PySide6-Essentials==6.12.1, vosk==0.3.45, sounddevice==0.5.6, cryptography（实际安装版本）, httpx（实际）, Markdown（实际）, Pygments（实际）；requirements-dev.txt：pytest, pytest-qt, pyinstaller, pillow。
- scripts/download_models.ps1：-Destination 默认 D:\TeacherAgent\models；下载 vosk-model-small-cn-0.22.zip（URL 与 SHA256 实际值）、解压、校验、输出放置路径与体积；支持 -Force；不要把模型打进安装包。另可在 docs 写明大模型 vosk-model-cn-0.22（1.3G）手动替换方法。
- scripts/run_dev.ps1：无 .venv 时用 python -m venv + pip install -r requirements-dev.txt；运行 .venv\Scripts\python.exe -m app。
- scripts/build_portable.ps1：调用 PyInstaller 生成 dist\TeacherHelper（onedir, windowed, name TeacherHelper, icon assets\icon.ico, 包含 certifi 数据/必要的 PySide6 与 vosk 收集），生成 zip dist\TeacherHelper-portable-win64.zip，并复制启动说明；不得要求管理员权限。
- packaging/teacher_helper.spec、assets/icon.ico+icon.png（Pillow 生成，简洁黑板/发光灯泡/对话气泡风格，256px 多尺寸 ico）、可选 packaging/installer.iss（Inno Setup，仅文档/脚本，不强制构建）、scripts/start_portable.bat（可选）。
- scripts/mock_openai_server.py：可独立运行的本地 OpenAI 兼容模拟服务（--port、模式 normal/slow/stall/partial/401/500/disconnect），用于验收；normal 返回关于「光合作用」的中文流式 Markdown（分点、公式、代码块）；不要写死任何真实 Key。
- README.md：概览、亮点、快速开始（模型下载、API 设置）、打包命令、测试命令、目录结构、5 条验收摘要指向 docs/ACCEPTANCE.md、已知限制/假设。
- docs/ARCHITECTURE.md：Mermaid 架构图 + 数据流；Electron+Vue3 与 Python+PySide6 对比表（打包体积、离线语音接入难度、触摸屏适配、Markdown/公式、依赖精简、冰点环境）并说明选型；模块说明；超时/重试状态机；来源防幻觉策略；安全与隐私；配置字段表；未复用 NextChat/LobeChat 等源码的声明与依赖许可。
- docs/DEPLOYMENT.md：绿色版部署到 D:\ 或 U 盘、首次配置、D:\TeacherAgent 数据目录、离线模型放置、冰点还原下的持久化步骤、导出/导入（含 Key 加密）1 分钟恢复流程、触摸/全屏/麦克风隐私权限、常见问题（SmartScreen、无麦克风、模型目录、网络代理、API 兼容）。不要声称已实际在冰点还原机器上测试；明确是操作流程。
- docs/USER_GUIDE.md：老师使用说明（点击/按住说话、改字后发送、切换模型、上课模式、来源未核实含义、复制、继续/重试）。
- THIRD_PARTY_NOTICES.md：逐项列出库、许可证、用途；模型 LICENSE；PySide6 LGPLv3 合规说明（动态链接、不修改 Qt、提供许可文本链接）；声明未复制第三方应用源码。
- 真实测试结果由协调者在 docs/ACCEPTANCE.md 写，subagent pkg 不得编造。
- 注意：scripts、docs 中的文件路径/类名/按钮名必须与上述契约一致；Powershell 脚本为 UTF-8（中文优先用英文提示或确保 pwsh 7 读取 UTF-8）；.ps1 中不要依赖 bash。

## 5. 依赖版本（以 .venv 实际安装为准）
提交时由 pkg subagent 运行 `.venv\Scripts\python.exe -m pip freeze` 取运行所需包的精确版本，写入 requirements.txt / requirements-dev.txt；不要列无关包。

---

## 6. v2 契约与模块接口索引（2026-12-19，以源码为准）

> 本节为 v2 实现签名的索引，签名/默认值以实际源码为准；未列出的私有辅助函数不属于对外契约。v1.1.0 的增量见 §7（若与本节冲突以 §7 为准；例如 `workbuddy.vault_dir` 显式空串的语义、账号来源新增 `oauth`）。

### 6.1 模型通道与配置（`app/core/config.py`）

- 新增 `WorkBuddyConfig` 与 `WorkspaceConfig` 两个配置数据类，挂在 `AppConfig` 下；默认 `provider="workbuddy"`（可切回 `"openai"` 作为 OpenAI 兼容回退）。
- `WorkBuddyConfig` 字段与默认值：`provider="workbuddy"`、`vault_dir=DEFAULT_WORKBUDDY_VAULT_DIR`（`"D:/dsh/workbuddy-vault"`）、`region="cn"`（`cn|global`）、`account_id=""`（空=自动选择第一个可用）、`model=""`、`reasoning_effort=""`（`""|low|medium|high|max`）、`credits_refresh_minutes=5`（1–60）、`catalog_refresh_hours=6.0`（1.0–24.0）。
- `WorkspaceConfig` 字段：`active_workspace_id=""`、`last_conversation_id=""`。
- `LLMConfig` 保留原有字段（`base_url`、`model`、`api_key_enc`、`temperature=0.3`、`max_tokens=1024`、`system_prompt`、`first_token_timeout=8.0`、`total_timeout=40.0`、`max_history_messages=12`）；`SearchConfig.provider` 增加 `wikipedia` 到既有 `none/tavily/bocha/searxng`；`ASRConfig.mode` 为 `offline/online/disabled`。
- 导出/导入（`ConfigManager.export_config(target, *, passphrase=None)` / `import_config(source, *, passphrase=None)` / `export_has_secrets(source)`）：
  - 导出载荷 `format="teacher-helper-config"`、`version=1`、`config`（去密钥后的配置）。
  - 提供口令时，`secrets` 含 `llm_api_key` / `search_api_key` / `asr_online_api_key`（各自 `encrypt_export_secret`）与 `workbuddy_accounts`（`export_accounts_payload` 后 JSON 再加密）；不提供口令时不含 `secrets` 段、不含任何 Key 与 WorkBuddy 账号。`export_accounts_payload` 不输出本机专属的 `vault_path`/`source`。
  - 导入时解密 secrets；`workbuddy_accounts` 经 `validate_accounts_payload` 校验后由 `import_accounts_payload` 重建本地账号库（账号强制游离化：忽略/剥离 `source` 与 `vault_path`，一律 `source="copy"`、`vault_path=""`，合并同 key 时也不继承旧 vault 绑定）；所有密钥重新 DPAPI `protect`（不信任导入文件中的 DPAPI 字段）。
  - WorkBuddy 刷新纵深防御：`_refresh_session` 仅对 `source=="vault"` 且 `vault_path` 非空的账号读取 vault；采用磁盘令牌或 CAS 写回前校验 region、account_id 与双方均非空时的 uid 一致；不一致则警告（不含 token）、跳过采用/写回、按本机 refresh 结果保存 DPAPI 并把遗留记录降级为 `source="copy"`、`vault_path=""`。
- 加密参数以 `app/core/security.py` 为准：`_DPAPI_PREFIX="dpapi:v1:"`；导出 `AES-256-GCM` + `PBKDF2-SHA256`，`_EXPORT_ITERATIONS=600000`（解密端接受 1..5,000,000）。

### 6.2 WorkBuddy 原生反代（`app/core/workbuddy.py`）

导出常量：`CN_CHAT_BASE="https://copilot.tencent.com"`、`CN_BILLING_BASE="https://www.codebuddy.cn"`、`GLOBAL_BASE="https://www.workbuddy.ai"`、`PRODUCT_UA`、`CLIENT_UA`、`APP_VERSION`（协议常量源自 MIT 项目 dsh-connect-workbuddy 5.41.0，见 THIRD_PARTY_NOTICES.md）。

路径常量：`GLOBAL_CONFIG_PATH="/v3/config"`、`MODELS_CATALOG_PATH="/v2/enterprises/personal/models"`、`CHAT_PATH="/v2/chat/completions"`、`REFRESH_PATH="/v2/plugin/auth/token/refresh"`、`BILLING_PATH="/v2/billing/meter/get-user-resource"`。

数据类：
- `WorkBuddyModel(id, name, region, description, credit_multiplier, is_free, promo_label, raw)`；`is_free` 仅在 `credit_multiplier == 0` 时为真（缺失为 `None`，不等于免费）。
- `WorkBuddyCreditPackage(name, remain, size, monthly, expires_at_ms, refresh_at_ms)`。
- `WorkBuddyCredits(region, account_id, total, packages, expiring_soon, nearest_expiry_ms, resetting_soon, nearest_reset_ms, fetched_at_ms, expiring_amount, resetting_amount)`。
- `WorkBuddyChatResult(text, finish_reason, timed_out, first_token_seconds, elapsed_seconds, attempts, cancelled, reasoning_text, usage_credit, usage, model, wrote_back_vault=False)`。
- `WorkBuddyAccountInfo(region, account_id, uid, nickname, display_name, domain, expires_at, refresh_expires_at, source, vault_path)`（`label` 属性按 nickname/display_name/account_id 前 8 位回退）。

账号库与导入：
- `WorkBuddyAccountStore(storage_root)`：文件 `<storage_root>/workbuddy_accounts.json`（version 1），每账号 `secret` 仅 DPAPI 密文；方法 `load()` / `save(accounts)` / `list_accounts(vault_dir="", auto_import=True)` / `delete_account(region, account_id)`。
- 模块函数：`list_accounts(storage_root, vault_dir, *, auto_import=True) -> list[WorkBuddyAccountInfo]`；`import_vault_accounts(storage_root, vault_dir) -> int`；`import_account_file(storage_root, file_path) -> list[WorkBuddyAccountInfo]`；`delete_account(storage_root, region, account_id) -> bool`；`export_accounts_payload(storage_root) -> dict`；`import_accounts_payload(storage_root, payload) -> int`；`validate_accounts_payload(payload) -> None`。
- 首次使用自动从 vault 导入（`list_accounts` 的 `auto_import`）到 DPAPI 副本；设备随机 id 存 `<storage_root>/workbuddy_device.json`（`version`、`salt`、`conversation_id`），经 `sha256("dsh-connect-workbuddy/device/v1\0salt\0purpose\0uid")[:36]` 派生；模型目录缓存 `<storage_root>/cache/workbuddy_catalog_<region>.json`。
- 令牌刷新：`_refresh_session` 请求 `REFRESH_PATH`；仅当 vault 原文件仍存在且磁盘 `refreshToken` 未变（CAS）时，`_write_vault_update` 原子回写 `auth`/`refreshedAtMs` 并置 `wrote_back=True`；默认导入/查询不写 vault。

目录、积分与对话：
- `fetch_catalog(storage_root, wb_config, llm_config, *, region, account_id, force, timeout) -> list[WorkBuddyModel]`（按 `catalog_refresh_hours` 判新鲜；网络可重试错误可回退旧缓存）。
- `fetch_credits(storage_root, wb_config, llm_config, *, region, account_id, timeout) -> WorkBuddyCredits`：个人只读 `BILLING_PATH`（企业账号返回 `LLMError code="workbuddy_enterprise_unsupported"`）；`expiring_amount`/`resetting_amount` 统计 3 天内到期/重置。
- `stream_chat(storage_root, wb_config, llm_config, messages, *, region, account_id, model, on_first_token, on_delta, handle, deadline_seconds) -> WorkBuddyChatResult`：SSE 流式；401/403 最多刷新一次；总重试 1 次；部分内容超时返回 `timed_out=True` 的结果；`_map_error` 映射 14018/402→`credits_exhausted`（不重试）、14003→`model_busy`（可重试）、11140→`content_policy`、11133→`invalid_request`、401/403→`workbuddy_auth`、429/408/5xx 可重试。
- `quick_check(storage_root, wb_config, llm_config) -> dict`：供诊断使用；provider 非 workbuddy 时 `warn`，无账号时 `warn`，成功给出模型数/积分/套餐/到期提示。

### 6.3 工作区、会话与附件（`app/core/workspaces.py`）

- 异常：`WorkspaceError`、`AttachmentError`（继承 `AppError`）。
- 常量：`_REGISTRY_VERSION=1`、`_REGISTRY_FILENAME="workspaces.json"`、`_CONVERSATIONS_DIRNAME="conversations"`、`DEFAULT_CONVERSATION_TITLE="新对话"`、`ENGINEERING_LIST_MAX_SUBDIR_DEPTH=2`、`_TEXT_MAX_BYTES=5MB`、`_OOXML_MAX_BYTES=20MB`、`_ZIP_MEMBER_MAX_BYTES=50MB`、`_ZIP_TOTAL_MAX_BYTES=80MB`、`_XLSX_MAX_SHEETS=30`、`_XLSX_MAX_CELLS=50000`、`_PREVIEW_MAX_CHARS=80`、`_PDF_UNSUPPORTED_MESSAGE="PDF 暂不支持，请转换为 txt/docx 或直接粘贴文本"`、`_CONTEXT_HEADER="【工作区附件资料（仅供本次提问参考，非用户正文）】"`、`_CONTEXT_TRUNCATED_NOTICE="[附件内容因长度限制已截断]"`、`_TEXT_EXTENSIONS`（36 种）、`_OOXML_EXTENSIONS={docx,pptx,xlsx}`。
- 数据类：`Workspace`、`Conversation`、`ConversationSummary`、`WorkspaceFile`、`Attachment`。
- 函数：`list_workspace_files(folder, limit=200) -> list[WorkspaceFile]`（递归深度≤2、跳过隐藏/忽略目录、符号链接/junction、`thumbs.db`/`desktop.ini`/`.ds_store`）；`extract_attachment(folder, rel_path, max_chars=8000) -> Attachment`；`build_context_block(attachments, total_limit=16000) -> str`。
- `WorkspaceStore(storage_root)`：`list_workspaces()`、`get_workspace(id)`、`create_workspace(name, folder_path)`、`rename_workspace(id, name)`、`delete_workspace(id, delete_conversations=False)`、`list_conversations(workspace_id)`、`load_conversation(workspace_id, conversation_id)`、`save_conversation(conversation)`、`delete_conversation(workspace_id, conversation_id)`、`new_conversation(workspace_id, title="新对话")`。
- 持久化位置：`<storage_root>/workspaces.json` 与 `<storage_root>/conversations/<workspace_id>/<conversation_id>.json`（含消息、来源、`usage_credit`、`model`）；无工作区可聊天但不持久化；不修改/删除用户文件夹。
- UI 范围（v2）：仅新建/选择工作区、会话切换/新对话；无重命名/删除 UI。
- 附件上下文仅拼入发往模型的当前 user 消息（`_build_messages`/`api_content`），界面与持久化保留原问题 + 附件名。

### 6.4 Worker 类（`app/ui/workers.py`）

- `WorkBuddyChatWorker(generation, storage_root, wb_config, llm_config, messages, *, region="", account_id="", model="", parent=None)`：信号 `first_token(int)`、`delta(int, str)`、`result_ready(int, object)`、`error_ready(int, object)`；取消句柄 `_WorkBuddyCancelHandle`。
- `WorkBuddyCatalogWorker(generation, storage_root, wb_config, llm_config, region="", account_id="", force=False, parent=None)`：信号 `result_ready`、`error_ready`。
- `WorkBuddyCreditsWorker(generation, storage_root, wb_config, llm_config, region="", account_ids=None, parent=None)`：信号 `result_ready`、`error_ready`。
- 既有 OpenAI 兼容 `ChatWorker` 保留用于回退通道；UI 线程只做信号渲染，网络全部在 worker 线程。

### 6.5 诊断（`app/core/diagnostics.py`）

- `run_self_check(*, config, paths, app_version, llm_api_key="", search_api_key="", asr_online_api_key="", on_progress=None, deadline_seconds=None) -> list[CheckResult]`。
- 固定 6 项及顺序：`存储路径`、`麦克风`、`语音识别`、`模型 API`、`WorkBuddy 反代`（调 `workbuddy.quick_check`）、`搜索服务`（`provider=none` 时跳过并说明回退百度百科搜索入口）。
- `format_report(...)` 输出中文自检报告；关于页提供「一键自检」「复制自检结果」「打开数据目录」。

### 6.6 UI 新增控件（`app/ui/agent_widgets.py` 与 `app/ui/home_view.py`）

- `agent_widgets.py`：辅助函数 `format_credit`、`format_epoch_ms`、`normalize_region`、`region_short`、`region_display`、`short_text`、`mask_account_id`、`model_multiplier`、`model_is_free`、`model_id`、`model_name`、`model_display_text`、`model_info_text`、`account_label`、`account_id_of`、`account_region_of`、`packages_html`；控件 `AccountRow(QFrame)`、`CreditsPopover(QDialog)`。
- `home_view.py`：模型下拉 `workbuddyModelCombo`（WorkBuddy 目录显示 名称 · 倍率 · 免费/活动，OpenAI 回退时仅显示禁用项）；积分胶囊 `creditsCapsuleButton`（如 `WB CN · 积分 --`，点击弹出只读积分弹窗）；提供商提示条（WorkBuddy 风险提示 / OpenAI 回退徽标，上课模式隐藏）；`sourcesBrowser` 保留对象但 `setVisible(False)`（来源以回答区 Markdown 内联「来源：」区呈现）；状态行只显示真实状态与耗时。
- `settings_view.py` 七组：模型 API → WorkBuddy 反代（主页）→ 联网搜索 → 语音识别 → 响应超时 → 存储路径 → 界面字号。


---

## 7. v3 契约与模块接口索引（v1.1.0，WorkBuddy CN 扫码登录）

> 以当前源码（`app/core/workbuddy.py`、`app/ui/oauth_dialog.py`、`app/ui/workers.py`、`app/ui/home_view.py`、`app/ui/settings_view.py`、`app/ui/main_window.py`、`app/core/config.py`）为准。扫码登录只支持 CN；不依赖 DSH/Node/WorkBuddy 客户端，运行时不访问 vault。

### 7.1 core：OAuth 常量与数据类（`app/core/workbuddy.py`）

- 路径常量：`OAUTH_AUTH_STATE_PATH="/v2/plugin/auth/state"`、`OAUTH_AUTH_TOKEN_PATH="/v2/plugin/auth/token"`、`OAUTH_ACCOUNT_PATH="/v2/plugin/account"`、`OAUTH_LEGACY_ACCOUNT_PATH="/v2/plugin/login/account"`。基址为 `CN_BILLING_BASE="https://www.codebuddy.cn"`（测试下可为 loopback）。
- 进程内会话：`_OAUTH_SESSIONS: dict[str, dict[str, Any]]`、`_OAUTH_LOCK = threading.Lock()`、`_OAUTH_EXPIRES_IN = 600`（秒）。
- `@dataclass WorkBuddyOAuthStart`：`login_id: str`、`auth_url: str`、`expires_at_ms: int`、`expires_in: int`、`region: str = "cn"`。
- `@dataclass WorkBuddyOAuthPoll`：`done: bool`、`account_id: str = ""`、`account_name: str = ""`、`account: WorkBuddyAccountInfo | None = None`。

### 7.2 core：OAuth 函数

- `oauth_start(*, timeout: float = 30.0) -> WorkBuddyOAuthStart`：`POST {CN_BILLING_BASE}/v2/plugin/auth/state?platform=workbuddy`，body `{}`，`Content-Type/Accept: application/json`；读取 envelope（`data` 或顶层）的 `state` 与 `authUrl/auth_url/url/Url`；缺 `authUrl` 时回退 `{CN_BILLING_BASE}/login?state=<quote(state)>`；校验后生成 `login_id="wbo_"+uuid4().hex`，TTL 600s 并存入 `_OAUTH_SESSIONS`。
  - 错误：网络失败 `LLMError(code="network", retryable=True)`；非 2xx 走 `_map_error(status, code, "")`；响应非 JSON/缺 state/URL 非法 → `LLMError(code="invalid_response", retryable=False)`；envelope code 非 0/200 → `LLMError(code="oauth_error", retryable=False)`（固定文案，不拼接上游 detail）。
- `oauth_poll(storage_root: str | Path, login_id: str, *, timeout: float = 15.0) -> WorkBuddyOAuthPoll`：未知/过期/已取消 `login_id` → `LLMError("登录二维码已过期或已取消，请重新开始。", code="oauth_expired", retryable=False)`；请求 `GET {CN_BILLING_BASE}/v2/plugin/auth/token?state=<state>`；网络异常/429/5xx → `LLMError(code="network", retryable=True)`。
  - 待扫码（含 envelope code 0/200 但无 token 的形态）返回 `WorkBuddyOAuthPoll(done=False)`，不消费会话。
  - 成功后消费会话，取 access token，依次用 `/v2/plugin/account`、`/v2/plugin/login/account` 读取资料，失败/缺身份时回退解析 JWT payload；身份字段 `uin/uid/nickname/sub/preferred_username`；仍无身份 → `LLMError("无法识别这个账号：上游没有返回账号资料，登录令牌里也没有可用的身份信息。", code="oauth_identity", retryable=False)`，不保存。
  - `stable` 依次取 uin、uid、nickname，否则 `"unknown"`；`account_id = sha256(("workbuddy\0" + stable).encode("utf-8")).hexdigest()[:24]`。账号以 `region="cn"`、`source="oauth"`、`vault_path=""` 保存进 DPAPI 账号库（同 `(region, account_id)` 替换旧条目），返回 `WorkBuddyOAuthPoll(done=True, account_id=…, account_name=…, account=WorkBuddyAccountInfo(…))`。
- `oauth_cancel(login_id: str) -> bool`：从 `_OAUTH_SESSIONS` 弹出会话；存在返回 `True`。
- 私有校验 `_oauth_validate_auth_url(auth_url, state)`：拒绝空白/控制字符、非 http(s)、无 host、userinfo、非法端口；非 loopback 要求 https 且 host 为 `codebuddy.cn` 或其子域（或与 `CN_BILLING_BASE` 相同/子域）；仅 `CN_BILLING_BASE` 为 loopback 时允许 loopback http/https；`state` 查询参数必须与返回值完全一致。
- 刷新/回写：`oauth` 与 `copy` 账号刷新时只更新本机 DPAPI 副本并保留 `source`，不读取也不写回 vault；仅 `source="vault"` 账号按 §6.1 的 CAS 规则回写。导出/导入仍按 §6.1：不带口令无 `secrets`；带口令时 `workbuddy_accounts` 为加密 bundle，不含 `source`/`vault_path`，导入后统一游离为 `source="copy"`、`vault_path=""`。
- 错误/日志脱敏：登录链接、state、access/refresh token 不写入日志，不出现在错误文案中；`oauth_start` 错误响应不回显上游 detail。

### 7.3 配置：vault 可选（`app/core/config.py`）

- `WorkBuddyConfig.vault_dir` 默认仍为 `DEFAULT_WORKBUDDY_VAULT_DIR="D:/dsh/workbuddy-vault"`。
- `sanitize()`：仅 `wb.vault_dir is None` 时回默认；其余转字符串并保留，因此 `""` 是合法值，表示**禁用 vault**（不自动导入、不手动导入；仍可使用 DPAPI 账号库中的 `vault` 遗留副本、`copy` 与 `oauth` 账号）。
- 设置页 `wbVaultDirEdit` 可为空并保存；空 vault 时账号下拉仍列出 DPAPI 账号（包括 `oauth`）并可选中保存；点「从 vault 导入账号」且 vault 为空时提示先填写目录。
- `source` 枚举扩展：`"vault"`（本机 vault 导入，绑定 `vault_path`）、`"copy"`（账号 JSON / 带口令导入，游离）、`"oauth"`（CN 扫码登录，游离，`vault_path=""`）。账号库 `workbuddy_accounts.json` 结构不变（`version=1`，条目含 `secret=DPAPI 密文`）。

### 7.4 Worker 类（`app/ui/workers.py`）

- `WorkBuddyOAuthStartWorker(timeout: float = 30.0, parent: QObject | None = None)`：`_run` 调 `workbuddy.oauth_start(timeout=self._timeout)`；信号 `started_ready(object)`（`WorkBuddyOAuthStart`）、`error_ready(object)`（`LLMError`/`AppError`；非预期异常包装为 `LLMError(code="oauth_start_failed", retryable=True)`）；取消后不发射。
- `WorkBuddyOAuthPollWorker(storage_root, login_id, expires_at_ms, poll_interval: float = 2.0, request_timeout: float = 15.0, parent=None)`：`cancel()` 置内部停止事件；信号 `completed(object)`（`WorkBuddyOAuthPoll`）、`waiting(object)`（已等待秒数）、`transient_error(str)`、`failed(str)`。
  - 循环约每 `poll_interval` 调 `oauth_poll(storage_root, login_id, timeout=request_timeout)`；本地到期直接 `failed("登录二维码已过期，请重新开始。")` 且不再请求上游；`LLMError.retryable` → `transient_error(message)` 后等待继续；不可重试错误/`AppError` → `failed(message)`；`result.done` → `completed(result)`；`finally` 中若未成功则尽力调用 `oauth_cancel(login_id)`。

### 7.5 UI 契约

- `app/ui/oauth_dialog.py` `WorkBuddyLoginDialog(QDialog)`：非模态；构造 `WorkBuddyLoginDialog(storage_root: str | Path, parent=None, *, poll_interval: float = DEFAULT_POLL_INTERVAL)`；常量 `QR_LABEL_SIZE=280`、`DEFAULT_POLL_INTERVAL=2.0`、`SUCCESS_CLOSE_DELAY_MS=800`、`COPY_HINT_SECONDS=2.5`；信号 `accountAdded(object)`（`WorkBuddyAccountInfo`）。
  - objectName：`wbLoginDialog`（窗口标题「扫码登录 WorkBuddy」）、`wbLoginTitleLabel`、`wbLoginGuideLabel`、`wbLoginQrLabel`（280x280 二维码；缺失 segno 或生成失败时给占位文案）、`wbLoginLinkEdit`（只读登录链接）、`wbLoginCopyButton`（「复制链接」）、`wbLoginOpenButton`（「在浏览器打开」）、`wbLoginStatusLabel`、`wbLoginRiskLabel`、`wbLoginRetryButton`（「重新生成二维码」）、`wbLoginCancelButton`（「取消」）。
  - 「在浏览器打开」/复制仅对 `http(s)` 且（https 或 loopback host：`127.0.0.1` / `localhost` / `::1`）启用；打开走系统浏览器，失败给文案。
  - 槽函数校验 sender 与当前 worker/会话身份（`sender() is None` 的迟到调用被忽略）；关闭、取消、重新生成时停止旧 worker；成功后发 `accountAdded` 并 800ms 自动关闭。
- `app/ui/home_view.py`：信号 `loginDialogOpened = Signal()`、`workbuddyAccountLoggedIn = Signal(str, str)`（region, account_id）；积分胶囊 `creditsCapsuleButton` 打开 `CreditsPopover`；Home 扫码成功后保存 `region="cn"` 与 `account_id`（不改 `provider`），并发射 `workbuddyAccountLoggedIn`；提供 `close_wb_login_dialog()`、`_on_wb_login_account_added(account)`。
- `app/ui/agent_widgets.py`：`CreditsPopover` 信号新增 `loginRequested = Signal()`；按钮 `creditsLoginButton`（「扫码登录」，tooltip 说明仅 CN；区域非 CN 时只提示不弹窗，文案「扫码登录目前仅支持国内 CN 账号；请先在积分面板切换到 CN，或到设置中使用 vault/JSON 导入。」）；空态文案提示可用扫码并保留原有 `creditsGoSettingsButton` / `creditsRefreshButton` / `creditsManageButton`。
- `app/ui/settings_view.py`：信号新增 `loginDialogOpened = Signal()`；按钮 `wbLoginButton`（「扫码登录 / 添加账号」）；`sync_workbuddy_account(self, region, account_id)` 只同步 WorkBuddy 下拉选中，不覆盖未保存草稿；`close_wb_login_dialog()`；`_on_wb_login_account_added(account)` 校验 sender、设置 `wb.region="cn"` / `wb.account_id=account_id`、保存并 `configSaved.emit(cfg 深拷贝)`；区域非 CN 时只提示「扫码登录目前仅支持国内 CN 账号；请先把账号区域切换为国内 CN，或使用 vault/JSON 导入。」。vault 提示文案：「vault 目录为可选项，仅「从 vault 导入」时使用；OAuth 扫码登录和账号 JSON 导入无需填写。」
- `app/ui/main_window.py`：连接 `home.workbuddyAccountLoggedIn → settings.sync_workbuddy_account`、`home.loginDialogOpened ↔ settings.close_wb_login_dialog`、`settings.loginDialogOpened ↔ home.close_wb_login_dialog`；`_set_page`（主页/设置/关于/上课模式切换）与 `closeEvent` 调用 `_close_active_login_dialogs()`，停止活动登录框 worker 并取消上游会话。
- 通知/隐私：`accountAdded` 中昵称仅用于界面下拉显示；token 不进入界面文本、日志或配置 JSON 明文。

### 7.6 依赖与测试入口

- 新依赖：`segno==1.6.6`（BSD-3-Clause，纯 Python，二维码 PNG 生成；懒加载，缺失时对话框给「未安装二维码组件，请使用下方链接或『在浏览器打开』」占位而不崩溃）。许可全文见 `THIRD_PARTY_NOTICES.md` §1.2。
- 测试：`tests/test_core_workbuddy.py`（OAuth start/poll/cancel、URL/身份校验、不泄漏、刷新回写边界、空 vault 语义）、`tests/test_ui_oauth.py`（对话框、workers、Home/Settings/MainWindow 集成与 loopback e2e，共 33 项）；`tests/mock_workbuddy.py` 与 `scripts/mock_workbuddy_oauth.py`（387 行，loopback OAuth mock）；`scripts/acceptance_check.py` v3 案例 11（主页/设置扫码入口、自动关闭、DPAPI 保存与选中保存）与 12（区域守卫、失败/重试/取消、资料回退、瞬态恢复）。
- 文档同步：`docs/ARCHITECTURE.md` §2/§3/§5.3/§8.2/§10/§11、`docs/USER_GUIDE.md` §1/§2/§3.2/§4/§10/§11、`docs/DEPLOYMENT.md` §1/§2/§3/§5/§9/§10、`docs/ACCEPTANCE.md` §2–§9。

---

## 8. v4 增补（1.2.0：WorkBuddy 快路径联网搜索）

> 本节是 1.2.0 新增/变更的契约索引，以 `app/core/workbuddy.py`、`app/core/search.py`、`app/core/config.py`、`app/core/diagnostics.py`、`app/ui/settings_view.py`、`app/ui/about_view.py`、`app/ui/workers.py`、`app/ui/home_view.py` 实际签名为准；未列出的 v2/v3 契约保持不变。无新增第三方依赖（仍为 segno 1.6.6、dsh-connect-workbuddy 5.41.0 MIT 协议参考）。

### 8.1 WorkBuddy core（联网搜索）

- 常量：`workbuddy.SEARCH_PATH = "/agenttool/v1/search"`。仅快路径：`POST {chatBase}/agenttool/v1/search`，请求体 `{"query": str, "max_results": int}`，三头 `Accept`、`Content-Type`、`Authorization: Bearer <token>`；不复用聊天请求头（不带 `X-User-Id` / `X-Domain` / `model` / `stream`）。CN chatBase `https://copilot.tencent.com`，Global `https://www.workbuddy.ai`（沿既有 `_chat_base` 区域切换）。不调用 `agentic_search`、不做综述、不抓取网页全文、不新增积分/扣费展示，不读写 `workbuddy_device.json`、目录缓存、积分缓存或聊天会话。
- `web_search(storage_root: str | Path, wb_config: Any, query: str, *, max_results: int = 4, timeout: float = 8.0) -> list[dict]`：返回结构化摘要条目（含 `title` / `url` / `snippet` / `source_name`，可带日期），不返回 `SearchOutcome`；账号沿用 `wb_config.region` 与 `wb_config.account_id`（空=该区域第一个可用账号），与模型供应商 `workbuddy.provider` 相互独立。
- `has_available_accounts(storage_root: str | Path, vault_dir: str | Path = "") -> bool`：只读检查（账号库或 vault 扫描），不写文件、不联网、不导入 vault、不刷新令牌；用于 `ConfigManager.load()` 的自动迁移判断。
- 会话失效条件：HTTP 401；或非 2xx 响应原文含 `12153` / `"Offline user session not found"`；或 2xx 信封 `code == 12153` / 信封级 `msg`、`message`、`detail`、`error.message`、`error.msg` 含上述标记。2xx 正常结果的 `title` / `snippet` 文本不参与判断。
- 刷新与重试：首次失效且存在 refresh_token 且刷新预算允许时刷新一次并重试搜索一次（最多 `search, refresh, search`）；第二次仍失效 → `LLMError(code="workbuddy_auth")`，固定文案「WorkBuddy 登录会话已失效，请重新扫码登录或导入账号。」，不可重试。刷新错误绝不携带上游 `msg`/`detail` 或原始网络异常文本，经 `_mark_search_refresh_failure` 标记并映射为搜索层固定原因；刷新失败后不再触发外层整轮重试。
- 错误映射（搜索层）：刷新 429 → 固定原因「WorkBuddy 搜索请求过于频繁」；`model_busy` →「WorkBuddy 搜索服务繁忙」；其余刷新失败 →「WorkBuddy 搜索请求失败」，全部不可重试。直接搜索 429/服务繁忙/网络失败可重试一次（最多 2 次尝试）；14018/402 → 积分不足、不可重试；401/403、无可用账号、账号不存在、登录失效不可重试。
- 超时预算：`timeout` 为整次搜索的共享预算，`web_search` 内使用单调 deadline 贯穿预刷新、首次搜索、刷新与重试；剩余预算耗尽 → `LLMError(code="workbuddy_search_timeout")`，固定文案「WorkBuddy 搜索请求超时，请稍后重试。」，不可重试；搜索层原因为「WorkBuddy 搜索请求超时」。内部辅助 `_search_remaining_timeout(deadline, budget)`、`_search_valid_url`（含 `_SEARCH_CLOCK_TOLERANCE` 计时容差）；均为私有实现细节。
- URL 过滤：仅 http(s)、host 非空、端口合法；拒绝 userinfo（`user:pass@` / netloc 含 `@`）、任意空白、C0（`ord < 0x20`）、DEL（`0x7f`）、C1（`0x80–0x9f`）；保留中文路径。`workbuddy._search_valid_url` 与 `search._parse_source_url` 两处统一实现，后者对所有 provider 生效（经 `_normalize_sources`）；保留 URL 去重、title/snippet 去空白、`max_results` 截断与既有 host 排序（baike.baidu.com 优先）。
- 回退：无真实结果或搜索失败 → 既有 1 条未核实百度百科搜索入口 + notice「联网搜索不可用或没有结果（{原因}），以下为搜索入口，未核实条目。」；有真实结果但无百度百科条目 → 追加未核实入口与既有 `_BAIKE_NOTICE`。

### 8.2 search.py 与 SearchWorker

- `search._PROVIDERS = ("none", "tavily", "bocha", "searxng", "wikipedia", "workbuddy")`。
- `search_sources(cfg, api_key: str, question: str, *, timeout: float | None = None, workbuddy_config: Any = None, storage_root: str | Path | None = None) -> SearchOutcome`：`cfg.provider == "workbuddy"` 时无需 API Key/Base URL，直接走 WorkBuddy 快路径（不因 `api_key` 为空回退）；`timeout` 缺省取 `cfg.timeout`，作为整次 `SearchOutcome` 预算。缺数据根/缺 `workbuddy_config` 的固定回退原因「未配置 WorkBuddy 数据目录」。
- `SearchWorker(generation: int, config: Any, api_key: str, question: str, parent: QObject | None = None, *, workbuddy_config: Any = None, storage_root: Any = None)`：深拷贝 `config`/`workbuddy_config`，`cancel()` 置停止事件；信号 `outcome_ready(int, object)`（`SearchOutcome`）、`failed(int, str)`；`HomeView` 派发时传入 `workbuddy` 配置副本与 `storage_root`。

### 8.3 配置与迁移（config.py）

- `SearchConfig.provider: str = "workbuddy"`（新配置默认）；字段 `provider` / `api_key_enc` / `base_url` / `timeout`（默认 8.0，sanitize 夹取 1.0–60.0）/ `max_results`（默认 4，sanitize 夹取 1–4）。
- `AppConfig.sanitize()`：provider 小写后不在 `_SEARCH_PROVIDERS` 中则回退 `"none"`；不改变显式 `wikipedia` / `tavily` / `bocha` / `searxng`。
- 迁移只在 `ConfigManager.load()`：已保存配置 `provider == "none"` 且 `workbuddy.has_available_accounts(root, cfg.workbuddy.vault_dir)` 为 `True` 时，将内存配置改为 `"workbuddy"` 并 best-effort 写回配置（保存失败仅 warning，内存仍为 `workbuddy`）；该检查只读，不导入 vault、不写账号库、不联网。`from_dict` / `export_config` / `import_config` 不做迁移；显式空 `vault_dir` 禁用 vault 自动导入与可用账号扫描。`api_key_enc` 为密文且 `_clean_enc` 会拒绝非 DPAPI 保护的字符串。

### 8.4 设置 / 关于 / 诊断

- `app/ui/settings_view.py`：`searchProviderCombo` 在「无（不联网搜索）」之后新增条目「WorkBuddy（复用 WorkBuddy 账号）」（userData `"workbuddy"`）；新增 `searchWorkBuddyHintLabel`（objectName 同名，仅 provider == `"workbuddy"` 时可见：无需 API Key、复用 WorkBuddy 账号、失败回退未核实百科入口）。选 `workbuddy` 时 API Key 不可用、Base URL 行隐藏、保存清空 `base_url`，不要求 Key/Base；OpenAI 回退模型 + WorkBuddy 搜索可同时工作。
- `app/ui/about_view.py`：摘要显示「联网搜索：WorkBuddy（复用上述账号）」（其它 provider 显示各自名称）；`_LIMITS_TEXT` 包含「WorkBuddy 联网搜索只返回搜索摘要，不抓取网页全文；没有可用账号、登录失效或请求失败时回退未核实的百度百科搜索入口」。
- `app/core/diagnostics.py`：仍为 6 项，顺序 存储路径 / 麦克风 / 语音识别 / 模型 API / WorkBuddy 反代 / 搜索服务；`_check_search(config, search_api_key: str, paths: StoragePaths | None = None)`，`run_self_check(...)` 将 `paths` 传入；provider `workbuddy` 时调用 `search_sources(cfg, key, "光合作用", workbuddy_config=config.workbuddy, storage_root=str(paths.root))`；搜索回退/无结果记 `warn`，异常记 `fail`（固定文案，不泄漏上游错误）；不回退原因/成功文案细节以源码为准。

### 8.5 依赖、许可与测试入口（1.2.0）

- 依赖：无新增第三方包；`segno==1.6.6`（BSD-3-Clause）与 `dsh-connect-workbuddy` 5.41.0（MIT，Copyright (c) 2026 LaoDing）声明保留。WorkBuddy 搜索协议仅参考该 MIT 项目并做最小化 Python 重写（不依赖 DSH/Node/常驻服务）；无 GPL 代码；许可全文见 `THIRD_PARTY_NOTICES.md`。
- 测试：`tests/test_core_workbuddy.py`（新增快路径请求头/体、失效条件、刷新脱敏、共享超时、URL 过滤等）、`tests/test_core_search.py`（WorkBuddy provider、`search_sources`、迁移/回退）、`tests/test_core_security_config.py`、`tests/test_ui_search.py`（10 项 UI 搜索设置/提示/关于/Home 流程）；`tests/mock_workbuddy.py` 新增 `/agenttool/v1/search` mock；`tests/conftest.py` 提供 vault 隔离。`scripts/acceptance_check.py` v4（3861 行）新增案例 13、14；`scripts/mock_workbuddy.py`（473 行）。
- 文档同步：`README.md`、`docs/ARCHITECTURE.md`、`docs/USER_GUIDE.md`、`docs/DEPLOYMENT.md`、`docs/ACCEPTANCE.md`、`THIRD_PARTY_NOTICES.md`。

