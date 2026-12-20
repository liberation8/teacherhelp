"""Markdown 安全渲染与 LaTeX 可读化（输出可交给 QTextBrowser.setHtml 的 HTML 片段）。"""

from __future__ import annotations

import html
import re
from typing import Any

# ---------------------------------------------------------------------------
# LaTeX -> 可读 Unicode/文本
# ---------------------------------------------------------------------------

_SUP_CHARS = {
    "0": "⁰", "1": "¹", "2": "²", "3": "³", "4": "⁴", "5": "⁵", "6": "⁶",
    "7": "⁷", "8": "⁸", "9": "⁹", "+": "⁺", "-": "⁻", "=": "⁼", "(": "⁽",
    ")": "⁾", "n": "ⁿ",
}
_SUB_CHARS = {
    "0": "₀", "1": "₁", "2": "₂", "3": "₃", "4": "₄", "5": "₅", "6": "₆",
    "7": "₇", "8": "₈", "9": "₉", "+": "₊", "-": "₋", "=": "₌", "(": "₍",
    ")": "₎", "n": "ₙ",
}

_LATEX_SYMBOLS = {
    "times": "×", "cdot": "·", "div": "÷", "pm": "±", "mp": "∓",
    "leq": "≤", "le": "≤", "geq": "≥", "ge": "≥", "neq": "≠", "ne": "≠",
    "approx": "≈", "sim": "∼", "simeq": "≃", "equiv": "≡", "propto": "∝",
    "infty": "∞", "infinity": "∞",
    "rightarrow": "→", "to": "→", "longrightarrow": "→", "leftarrow": "←",
    "gets": "←", "leftrightarrow": "↔", "Rightarrow": "⇒", "Leftarrow": "⇐",
    "Leftrightarrow": "⇔", "mapsto": "↦",
    "degree": "°", "circ": "∘", "prime": "′",
    "alpha": "α", "beta": "β", "gamma": "γ", "delta": "δ", "epsilon": "ε",
    "varepsilon": "ε", "zeta": "ζ", "eta": "η", "theta": "θ", "vartheta": "ϑ",
    "iota": "ι", "kappa": "κ", "lambda": "λ", "mu": "μ", "nu": "ν", "xi": "ξ",
    "pi": "π", "rho": "ρ", "sigma": "σ", "tau": "τ", "upsilon": "υ",
    "phi": "φ", "varphi": "φ", "chi": "χ", "psi": "ψ", "omega": "ω",
    "Gamma": "Γ", "Delta": "Δ", "Theta": "Θ", "Lambda": "Λ", "Xi": "Ξ",
    "Pi": "Π", "Sigma": "Σ", "Phi": "Φ", "Psi": "Ψ", "Omega": "Ω",
    "sum": "∑", "prod": "∏", "int": "∫", "oint": "∮", "partial": "∂",
    "nabla": "∇",
    "in": "∈", "notin": "∉", "subset": "⊂", "subseteq": "⊆", "supset": "⊃",
    "supseteq": "⊇", "cup": "∪", "cap": "∩", "emptyset": "∅", "varnothing": "∅",
    "forall": "∀", "exists": "∃", "neg": "¬", "lnot": "¬", "land": "∧", "lor": "∨",
    "angle": "∠", "perp": "⊥", "parallel": "∥", "triangle": "△", "triangleq": "≜",
    "ldots": "…", "dots": "…", "cdots": "⋯", "vdots": "⋮", "ddots": "⋱",
    "sin": "sin", "cos": "cos", "tan": "tan", "cot": "cot", "sec": "sec", "csc": "csc",
    "arcsin": "arcsin", "arccos": "arccos", "arctan": "arctan",
    "log": "log", "ln": "ln", "lg": "lg", "exp": "exp", "lim": "lim",
    "max": "max", "min": "min", "det": "det", "gcd": "gcd",
    "quad": " ", "qquad": "  ", "space": " ",
    "left": "", "right": "", "displaystyle": "", "textstyle": "",
    "limits": "", "nolimits": "", "big": "", "Big": "", "bigg": "", "Bigg": "",
}

_FORMAT_CMD_RE = re.compile(
    r"\\(?:text|textrm|textbf|textit|texttt|mathrm|mathbf|mathit|mathcal|mathbb|"
    r"mathsf|mathtt|operatorname|overline|underline|widehat|widetilde|mbox)\s*\{([^{}]*)\}"
)
_FRAC_RE = re.compile(r"\\(?:d|t)?frac\s*\{([^{}]*)\}\s*\{([^{}]*)\}")
_FRAC_SIMPLE_RE = re.compile(r"\\(?:d|t)?frac\s*([0-9A-Za-z])\s*([0-9A-Za-z])")
_SQRT_INDEX_RE = re.compile(r"\\sqrt\s*\[([^\]]*)\]\s*\{([^{}]*)\}")
_SQRT_RE = re.compile(r"\\sqrt\s*\{([^{}]*)\}")
_SQRT_ONE_RE = re.compile(r"\\sqrt\s+([A-Za-z0-9])")
_BRACED_SCRIPT_RE = re.compile(r"([\^_])\{([^{}]*)\}")
_COMMAND_RE = re.compile(r"\\([A-Za-z]+)")


def _script_chars(content: str, superscript: bool) -> str | None:
    table = _SUP_CHARS if superscript else _SUB_CHARS
    if not content or not all(ch in table for ch in content):
        return None
    return "".join(table[ch] for ch in content)


def latex_to_readable(expr: str) -> str:
    try:
        s = "" if expr is None else str(expr)
        if not s:
            return ""

        # 转义字符先放占位符，避免后续误当分组/下标
        s = s.replace("\\\\", " ")
        s = s.replace(r"\{", "\ue001").replace(r"\}", "\ue002")
        s = s.replace(r"\_", "\ue003").replace(r"\%", "%").replace(r"\&", "&")
        s = s.replace(r"\#", "#").replace(r"\$", "$")

        # 角度：^\circ / ^{\circ} / ^\degree
        s = re.sub(r"\^\s*\{\s*\\(?:circ|degree)\s*\}", "°", s)
        s = re.sub(r"\^\s*\\(?:circ|degree)(?![A-Za-z])", "°", s)

        # 去掉不影响阅读的排版命令与间距命令
        s = re.sub(r"\\left(?![A-Za-z])\s*\.?", "", s)
        s = re.sub(r"\\right(?![A-Za-z])\s*\.?", "", s)
        s = re.sub(r"\\[,;!:]", "", s)
        s = re.sub(r"\\ ", "", s)

        for _ in range(30):
            before = s
            s = _FRAC_RE.sub(lambda m: "(" + m.group(1) + ")/(" + m.group(2) + ")", s)
            s = _FRAC_SIMPLE_RE.sub(lambda m: "(" + m.group(1) + ")/(" + m.group(2) + ")", s)
            s = _SQRT_INDEX_RE.sub(
                lambda m: (_script_chars(m.group(1), True) or ("^(" + m.group(1) + ")")) + "√(" + m.group(2) + ")",
                s,
            )
            s = _SQRT_RE.sub(lambda m: "√(" + m.group(1) + ")", s)
            s = _SQRT_ONE_RE.sub(lambda m: "√(" + m.group(1) + ")", s)
            s = _FORMAT_CMD_RE.sub(lambda m: m.group(1), s)
            if s == before:
                break

        def _braced_script(match: re.Match) -> str:
            marker = match.group(1)
            content = match.group(2)
            if not content:
                return ""
            mapped = _script_chars(content.replace("\ue003", "_"), marker == "^")
            if mapped is not None:
                return mapped
            return ("^(" if marker == "^" else "_(") + content + ")"

        s = _BRACED_SCRIPT_RE.sub(_braced_script, s)
        s = re.sub(
            r"\^([0-9]+)",
            lambda m: "".join(_SUP_CHARS[ch] for ch in m.group(1)),
            s,
        )
        s = re.sub(
            r"_([0-9]+)",
            lambda m: "".join(_SUB_CHARS[ch] for ch in m.group(1)),
            s,
        )

        s = s.replace("{", "").replace("}", "")

        def _command(match: re.Match) -> str:
            name = match.group(1)
            if name in _LATEX_SYMBOLS:
                return _LATEX_SYMBOLS[name]
            return name

        s = _COMMAND_RE.sub(_command, s)
        s = s.replace("\\", "")
        s = s.replace("\ue001", "{").replace("\ue002", "}").replace("\ue003", "_")
        s = re.sub(r"[ \t]+", " ", s)
        s = re.sub(r"\s*\n\s*", " ", s)
        return s.strip()
    except Exception:  # noqa: BLE001 - 永不抛异常
        try:
            return str(expr)
        except Exception:  # noqa: BLE001
            return ""


# ---------------------------------------------------------------------------
# HTML 白名单清理
# ---------------------------------------------------------------------------

_ALLOWED_TAGS = {
    "p", "br", "h1", "h2", "h3", "h4", "ul", "ol", "li", "strong", "em",
    "code", "pre", "span", "blockquote", "table", "thead", "tbody", "tr",
    "th", "td", "hr", "a", "div",
}
_VOID_ALLOWED = {"br", "hr"}
_STYLE_CAPABLE = {"span", "code", "pre", "div"}
_DROP_CONTENT_TAGS = {
    "script", "style", "iframe", "object", "svg", "math", "form", "button",
    "textarea", "select", "option", "noscript", "template", "canvas", "audio",
    "video", "applet", "title", "head", "frameset", "frame",
}
_IGNORE_VOID_TAGS = {
    "input", "link", "meta", "base", "source", "embed", "track", "param",
    "area", "col", "wbr",
}

_COLOR_RE = re.compile(
    r"^(?:#[0-9a-fA-F]{3,8}|[a-zA-Z]{3,20}|"
    r"rgba?\(\s*\d{1,3}\s*,\s*\d{1,3}\s*,\s*\d{1,3}"
    r"(?:\s*,\s*(?:0(?:\.\d+)?|1(?:\.0+)?))?\s*\))$"
)
_FONT_WEIGHT_RE = re.compile(r"^(?:normal|bold|bolder|lighter|[1-9]00)$", re.IGNORECASE)
_FONT_STYLE_RE = re.compile(r"^(?:normal|italic|oblique)$", re.IGNORECASE)
_SAFE_HREF_RE = re.compile(r"^https?://[^\s]+$", re.IGNORECASE)
_CLASS_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]+$")


def _filter_style(value: Any) -> str:
    result: list[str] = []
    try:
        text = str(value or "")
    except Exception:  # noqa: BLE001
        return ""
    for declaration in text.split(";"):
        if ":" not in declaration:
            continue
        prop, raw_value = declaration.split(":", 1)
        prop = prop.strip().lower()
        val = raw_value.strip()
        if not val:
            continue
        if prop in ("color", "background", "background-color"):
            if _COLOR_RE.match(val):
                result.append(f"{prop}: {val}")
        elif prop == "font-weight":
            if _FONT_WEIGHT_RE.match(val):
                result.append(f"font-weight: {val}")
        elif prop == "font-style":
            if _FONT_STYLE_RE.match(val):
                result.append(f"font-style: {val}")
    return "; ".join(result)


class _HTMLSanitizer:
    def __init__(self) -> None:
        self.out: list[str] = []
        self.stack: list[tuple[str, bool]] = []
        self._drop_tag: str | None = None
        self._drop_depth = 0
        self.parser: Any = None

    def _escape_text(self, value: str) -> str:
        return html.escape(value, quote=False)

    def _alt_text(self, attrs: list[tuple[str, str | None]]) -> str:
        for key, value in attrs:
            if (key or "").lower() == "alt" and value:
                return self._escape_text(value)
        return ""

    def _build_start(self, tag: str, attrs: list[tuple[str, str | None]]) -> str | None:
        if tag in _VOID_ALLOWED:
            return f"<{tag}>"
        if tag == "a":
            href = ""
            for key, value in attrs:
                if (key or "").lower() == "href" and value is not None:
                    href = str(value).strip()
                    break
            if not href or not _SAFE_HREF_RE.match(href) or any(ord(ch) < 32 for ch in href):
                return None
            return f'<a href="{html.escape(href, quote=True)}" rel="noopener noreferrer" target="_blank">'
        if tag in _STYLE_CAPABLE:
            classes = ""
            styles = ""
            for key, value in attrs:
                key_lower = (key or "").lower()
                if value is None:
                    continue
                if key_lower == "class" and not classes:
                    tokens = [tok for tok in str(value).split() if _CLASS_TOKEN_RE.match(tok)]
                    classes = " ".join(tokens)
                elif key_lower == "style" and not styles:
                    styles = _filter_style(value)
            extra = ""
            if classes:
                extra += f' class="{html.escape(classes, quote=True)}"'
            if styles:
                extra += f' style="{html.escape(styles, quote=True)}"'
            return f"<{tag}{extra}>"
        return f"<{tag}>"

    def handle_starttag(self, tag, attrs):
        tag = (tag or "").lower()
        if self._drop_tag is not None:
            if tag == self._drop_tag:
                self._drop_depth += 1
            return
        if tag in _DROP_CONTENT_TAGS:
            self._drop_tag = tag
            self._drop_depth = 1
            return
        if tag == "img":
            self.out.append(self._alt_text(attrs))
            return
        if tag in _IGNORE_VOID_TAGS:
            return
        if tag in _ALLOWED_TAGS:
            start = self._build_start(tag, attrs)
            if start is None:
                self.stack.append((tag, False))
                return
            self.out.append(start)
            if tag not in _VOID_ALLOWED:
                self.stack.append((tag, True))
            return
        raw_text = self.parser.get_starttag_text() if self.parser is not None else None
        raw = raw_text or f"<{tag}>"
        self.out.append(self._escape_text(raw))

    def handle_startendtag(self, tag, attrs):
        tag = (tag or "").lower()
        if self._drop_tag is not None:
            if tag == self._drop_tag:
                self._drop_depth += 1
            return
        if tag in _DROP_CONTENT_TAGS:
            return
        if tag == "img":
            self.out.append(self._alt_text(attrs))
            return
        if tag in _IGNORE_VOID_TAGS:
            return
        if tag in _ALLOWED_TAGS:
            start = self._build_start(tag, attrs)
            if start is None:
                return
            self.out.append(start)
            if tag not in _VOID_ALLOWED:
                self.out.append(f"</{tag}>")
            return
        raw_text = self.parser.get_starttag_text() if self.parser is not None else None
        raw = raw_text or f"<{tag}/>"
        self.out.append(self._escape_text(raw))

    def handle_endtag(self, tag):
        tag = (tag or "").lower()
        if self._drop_tag is not None:
            if tag == self._drop_tag:
                self._drop_depth -= 1
                if self._drop_depth <= 0:
                    self._drop_tag = None
                    self._drop_depth = 0
            return
        if tag in _IGNORE_VOID_TAGS or tag == "img" or tag in _DROP_CONTENT_TAGS:
            return
        if tag in _ALLOWED_TAGS:
            if tag in _VOID_ALLOWED:
                return
            index = -1
            for i in range(len(self.stack) - 1, -1, -1):
                if self.stack[i][0] == tag:
                    index = i
                    break
            if index < 0:
                return
            for j in range(len(self.stack) - 1, index - 1, -1):
                open_tag, emitted = self.stack[j]
                if emitted and open_tag not in _VOID_ALLOWED:
                    self.out.append(f"</{open_tag}>")
            del self.stack[index:]
            return
        self.out.append(self._escape_text(f"</{tag}>"))

    def handle_data(self, data):
        if self._drop_tag is not None:
            return
        if data:
            self.out.append(self._escape_text(data))

    def handle_comment(self, data):
        return

    def handle_decl(self, decl):
        return

    def handle_pi(self, data):
        return

    def unknown_decl(self, data):
        return

    def finish(self) -> str:
        if self._drop_tag is None:
            for open_tag, emitted in reversed(self.stack):
                if emitted and open_tag not in _VOID_ALLOWED:
                    self.out.append(f"</{open_tag}>")
        self.stack.clear()
        return "".join(self.out)


def _sanitize_html(fragment: str) -> str:
    from html.parser import HTMLParser

    class _Parser(HTMLParser):
        def __init__(self) -> None:
            super().__init__(convert_charrefs=True)
            self.sanitizer = _HTMLSanitizer()
            self.sanitizer.parser = self

        def handle_starttag(self, tag, attrs):
            self.sanitizer.handle_starttag(tag, attrs)

        def handle_startendtag(self, tag, attrs):
            self.sanitizer.handle_startendtag(tag, attrs)

        def handle_endtag(self, tag):
            self.sanitizer.handle_endtag(tag)

        def handle_data(self, data):
            self.sanitizer.handle_data(data)

        def handle_comment(self, data):
            self.sanitizer.handle_comment(data)

        def handle_decl(self, decl):
            self.sanitizer.handle_decl(decl)

        def handle_pi(self, data):
            self.sanitizer.handle_pi(data)

        def unknown_decl(self, data):
            self.sanitizer.unknown_decl(data)

    parser = _Parser()
    parser.feed(fragment or "")
    parser.close()
    return parser.sanitizer.finish()


# ---------------------------------------------------------------------------
# Markdown 渲染
# ---------------------------------------------------------------------------

_FENCE_LINE_RE = re.compile(r"^[ \t]*(`{3,}|~{3,})(.*)$")
_INLINE_CODE_RE = re.compile(r"(`+)(.+?)\1", re.DOTALL)
_DISPLAY_MATH_RE = re.compile(r"\$\$(.+?)\$\$", re.DOTALL)
_INLINE_MATH_RE = re.compile(r"(?<!\$)\$(?!\$)([^$\n]+?)(?<!\$)\$(?!\$)")


def _close_unclosed_fence(text: str) -> str:
    lines = text.split("\n")
    open_char: str | None = None
    open_len = 0
    for line in lines:
        match = _FENCE_LINE_RE.match(line)
        if not match:
            continue
        fence = match.group(1)
        rest = match.group(2)
        char = fence[0]
        if open_char is None:
            open_char = char
            open_len = len(fence)
        elif char == open_char and len(fence) >= open_len and rest.strip() == "":
            open_char = None
            open_len = 0
    if open_char is not None:
        closing = open_char * max(3, open_len)
        if text.endswith("\n"):
            return text + closing
        return text + "\n" + closing
    return text


def _protect_fenced_blocks(text: str, token_for) -> tuple[str, dict[str, str]]:
    lines = text.split("\n")
    out: list[str] = []
    blocks: dict[str, str] = {}
    i = 0
    while i < len(lines):
        match = _FENCE_LINE_RE.match(lines[i])
        if not match:
            out.append(lines[i])
            i += 1
            continue
        fence = match.group(1)
        char = fence[0]
        min_len = len(fence)
        j = i + 1
        while j < len(lines):
            close_match = _FENCE_LINE_RE.match(lines[j])
            if close_match:
                close_fence = close_match.group(1)
                if (
                    close_fence[0] == char
                    and len(close_fence) >= min_len
                    and close_match.group(2).strip() == ""
                ):
                    break
            j += 1
        end = j if j < len(lines) else len(lines) - 1
        block = "\n".join(lines[i : end + 1])
        token = token_for()
        blocks[token] = block
        out.append("")
        out.append(token)
        out.append("")
        i = end + 1
    return "\n".join(out), blocks


def render_markdown(text: str) -> str:
    try:
        raw = "" if text is None else str(text)
    except Exception:  # noqa: BLE001
        return ""
    raw = raw.replace("\r\n", "\n").replace("\r", "\n")
    raw = _close_unclosed_fence(raw)

    # 选择不会与原文冲突的占位符前缀（仅字母数字，避免被 Markdown 改写）
    prefix = "THXMATH"
    while prefix in raw:
        prefix += "X"
    counter = 0

    def math_token() -> str:
        nonlocal counter
        counter += 1
        return f"{prefix}{counter:05d}END"

    code_counter = 0

    def code_token() -> str:
        nonlocal code_counter
        code_counter += 1
        return f"\x00C{code_counter:05d}\x00"

    # 1) 保护围栏代码块
    s, fenced = _protect_fenced_blocks(raw, code_token)
    # 2) 保护行内代码
    inline_code: dict[str, str] = {}

    def _protect_inline(match: re.Match) -> str:
        token = code_token()
        inline_code[token] = match.group(0)
        return token

    s = _INLINE_CODE_RE.sub(_protect_inline, s)

    # 3) 数学占位符
    math_tokens: dict[str, str] = {}
    block_tokens: set[str] = set()

    def _block_math(match: re.Match) -> str:
        token = math_token()
        readable = latex_to_readable(match.group(1))
        math_tokens[token] = '<pre class="math-block"><code>' + html.escape(readable, quote=False) + "</code></pre>"
        block_tokens.add(token)
        return "\n\n" + token + "\n\n"

    s = _DISPLAY_MATH_RE.sub(_block_math, s)

    s = s.replace(r"\$", "&#36;")

    def _inline_math(match: re.Match) -> str:
        inner = match.group(1)
        if not inner.strip():
            return match.group(0)
        token = math_token()
        readable = latex_to_readable(inner)
        math_tokens[token] = '<code class="math math-inline">' + html.escape(readable, quote=False) + "</code>"
        return token

    s = _INLINE_MATH_RE.sub(_inline_math, s)

    # 4) 还原代码占位符（其中的 $...$ 不参与数学转换）
    for token, block in fenced.items():
        s = s.replace(token, block)
    for token, code in inline_code.items():
        s = s.replace(token, code)

    # 5) Python-Markdown 渲染
    try:
        import markdown  # type: ignore

        md = markdown.Markdown(
            extensions=["fenced_code", "codehilite", "tables", "sane_lists", "nl2br"],
            extension_configs={
                "codehilite": {
                    "noclasses": True,
                    "pygments_style": "friendly",
                    "guess_lang": False,
                }
            },
        )
        rendered = md.convert(s)
    except Exception:  # noqa: BLE001
        rendered = "<pre>" + html.escape(s, quote=False) + "</pre>"

    # 6) 还原数学占位符
    for token in block_tokens:
        block_html = math_tokens[token]
        pattern = re.compile(r"<p>\s*" + re.escape(token) + r"\s*(?:<br\s*/?>)?\s*</p>", re.IGNORECASE)
        rendered = pattern.sub(lambda _m, value=block_html: value, rendered)
        rendered = rendered.replace(token, block_html)
    for token, value in math_tokens.items():
        if token in block_tokens:
            continue
        rendered = rendered.replace(token, value)

    # 7) 白名单清理
    return _sanitize_html(rendered)
