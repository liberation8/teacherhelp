"""markdown_render.py 契约测试：LaTeX 可读化、Markdown 渲染、代码围栏、数学占位与 HTML 安全清理。"""

from __future__ import annotations

import re

import pytest

from app.core.markdown_render import latex_to_readable, render_markdown


# ---------------------------------------------------------------------------
# latex_to_readable
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("expr", "expected"),
    [
        (r"a \times b \cdot c \pm d", "a × b · c ± d"),
        (r"x \le y \ge z \neq w \approx 1", "x ≤ y ≥ z ≠ w ≈ 1"),
        (r"x \leq y \geq z", "x ≤ y ≥ z"),
        (r"A \rightarrow B \to C", "A → B → C"),
        (r"\infty + \degree + 30^\circ + 50\%", "∞ + ° + 30° + 50%"),
        (r"\frac{a}{b}", "(a)/(b)"),
        (r"\frac{a+b}{c}", "(a+b)/(c)"),
        (r"\sqrt{x}", "√(x)"),
        (r"\sqrt[3]{y}", "³√(y)"),
        (r"H_2O + x^2", "H₂O + x²"),
        (r"e^{10} + a_{12}", "e¹⁰ + a₁₂"),
        (r"\left( x \right)", "( x )"),
        (r"a\,b\;c\!d\:e", "abcde"),
    ],
)
def test_latex_symbols_and_structures(expr, expected):
    assert latex_to_readable(expr) == expected


def test_latex_unknown_command_removes_backslash_and_keeps_name():
    out = latex_to_readable(r"\unknowncmd{x} + \frac{a}{b}")
    assert "unknowncmd" in out
    assert "x" in out
    assert "\\" not in out
    assert "frac" not in out
    assert "(a)/(b)" in out


@pytest.mark.parametrize(
    "expr",
    [r"\frac{", r"\sqrt[", r"{{{{", r"\left(", r"\right)", r"\\", r"\^", ""],
)
def test_latex_malformed_never_raises(expr):
    result = latex_to_readable(expr)
    assert isinstance(result, str)


def test_latex_non_string_input_returns_string():
    assert isinstance(latex_to_readable(None), str)
    assert isinstance(latex_to_readable(123), str)


# ---------------------------------------------------------------------------
# Markdown 基础渲染
# ---------------------------------------------------------------------------


def test_render_basic_elements_and_table_and_link():
    text = "\n".join(
        [
            "# 标题一",
            "",
            "## 标题二",
            "",
            "### 标题三",
            "",
            "#### 标题四",
            "",
            "**粗体** 和 *斜体* 以及 `行内`",
            "",
            "- 项目一",
            "- 项目二",
            "",
            "> 引用",
            "",
            "---",
            "",
            "| 列A | 列B |",
            "| --- | --- |",
            "| 1 | 2 |",
            "",
            "[官网](https://example.com/path?s=1&t=2)",
            "",
            "换行一",
            "换行二",
        ]
    )
    out = render_markdown(text)
    assert "<h1>标题一</h1>" in out
    assert "<h2>标题二</h2>" in out
    assert "<h3>标题三</h3>" in out
    assert "<h4>标题四</h4>" in out
    assert "<strong>粗体</strong>" in out
    assert "<em>斜体</em>" in out
    assert "<code>行内</code>" in out
    assert "<ul>" in out and "<li>项目一</li>" in out and "<li>项目二</li>" in out
    assert "<blockquote>" in out and "<p>引用</p>" in out
    assert "<hr>" in out
    assert "<table>" in out and "<thead>" in out and "<tbody>" in out
    assert "<th>列A</th>" in out and "<td>1</td>" in out
    assert (
        '<a href="https://example.com/path?s=1&amp;t=2" rel="noopener noreferrer" target="_blank">官网</a>'
        in out
    )
    assert "换行一<br>" in out
    assert "换行二" in out


def test_render_plain_text_escapes_html_entities():
    out = render_markdown("1 < 2 & 3 > 2")
    assert "1 &lt; 2 &amp; 3 &gt; 2" in out


def test_render_empty_and_none():
    assert render_markdown("") == ""
    assert render_markdown(None) == ""


def test_inline_code_escapes_html_and_protects_math():
    out = render_markdown("用 `a < b && c` 和 `$x$` 表示。")
    assert "<code>a &lt; b &amp;&amp; c</code>" in out
    assert "<code>$x$</code>" in out
    assert "math-inline" not in out


def test_render_table_cell_html_is_sanitized():
    text = "| A |\n|---|\n| <script>x</script>ok |"
    out = render_markdown(text)
    assert "<td>ok</td>" in out
    assert "script" not in out.lower()


# ---------------------------------------------------------------------------
# 代码块与流式半截围栏
# ---------------------------------------------------------------------------


def test_fenced_code_is_highlighted_and_preserved():
    text = "```python\nprint('hello')\n```"
    out = render_markdown(text)
    assert "codehilite" in out
    assert "<pre>" in out and "</pre>" in out
    assert "<code>" in out
    assert "print" in out and "hello" in out
    # 语法高亮只输出白名单内的 inline 颜色样式
    assert "<span style=\"color: #" in out


def test_fenced_html_code_cannot_inject_script():
    text = "```html\n<script>alert(1)</script>\n```"
    out = render_markdown(text)
    assert "<script>" not in out.lower()
    assert "&lt;" in out
    assert "script" in out and "alert" in out
    assert "&lt;/" in out or "&lt;/" in out.replace('<span style', '') or "&lt;/" in out


def test_unclosed_fence_is_temporarily_closed():
    text = "```python\nprint('half')"
    out = render_markdown(text)
    assert "half" in out
    assert "<pre>" in out and "</pre>" in out
    assert "```" not in out
    assert "print" in out


def test_fenced_code_keeps_dollar_signs_and_braces():
    text = "```bash\necho $HOME {USER}\n```"
    out = render_markdown(text)
    assert "math-inline" not in out and "math-block" not in out
    assert "HOME" in out and "USER" in out


# ---------------------------------------------------------------------------
# 数学占位符
# ---------------------------------------------------------------------------


def test_inline_math_becomes_readable_code():
    out = render_markdown("质能方程 $E = mc^2$，质量关系 $a \\le b$。")
    assert '<code class="math math-inline">E = mc²</code>' in out
    assert "mc²" in out
    assert "a ≤ b" in out
    assert "$E" not in out and "mc^2" not in out


def test_block_math_becomes_readable_pre():
    out = render_markdown("公式：\n\n$$\\frac{a}{b} \\times \\sqrt{x} \\le \\infty$$\n\n结束")
    assert '<pre class="math-block"><code>' in out
    assert "(a)/(b) × √(x) ≤ ∞" in out
    assert "<p><pre" not in out
    assert "结束" in out


def test_math_escapes_html_inside_code():
    out = render_markdown("$a < b$")
    assert "&lt;" in out
    assert "a &lt; b" in out
    assert "<code class=\"math math-inline\">" in out


def test_escaped_dollar_is_not_math():
    out = render_markdown("价格 \\$5 元")
    assert "math-inline" not in out
    assert "$5" in out


# ---------------------------------------------------------------------------
# 安全清理：脚本、事件属性、危险协议、图片移除
# ---------------------------------------------------------------------------


def test_script_and_style_tags_removed_with_content():
    out = render_markdown("你好 <script>alert('x')</script> 世界<style>body{color:red}</style>结束")
    assert "<script" not in out.lower()
    assert "alert" not in out
    assert "<style" not in out.lower()
    assert "body{" not in out
    assert "你好" in out and "世界" in out and "结束" in out


def test_raw_img_removed_but_alt_kept_and_onerror_gone():
    out = render_markdown("前 <img src=\"https://evil.example/x.png\" onerror=\"alert(1)\" alt=\"示意图\"> 后")
    assert "<img" not in out.lower()
    assert "onerror" not in out.lower()
    assert "evil.example" not in out
    assert "示意图" in out
    assert "前" in out and "后" in out


def test_markdown_image_is_removed_with_alt_text():
    out = render_markdown("![替代文字](https://example.com/pic.png)")
    assert "替代文字" in out
    assert "<img" not in out.lower()
    assert "pic.png" not in out


def test_javascript_links_markdown_and_raw_are_stripped():
    out = render_markdown("[点击](javascript:alert(1)) 与 [另一个](JAVASCRIPT:alert(2))")
    assert "javascript" not in out.lower()
    assert "<a " not in out
    assert "点击" in out and "另一个" in out

    raw = '<a href="JavaScript:alert(1)" onclick="evil()">链接</a>'
    out2 = render_markdown(raw)
    assert "javascript" not in out2.lower()
    assert "onclick" not in out2.lower()
    assert "<a " not in out2
    assert "链接" in out2


def test_dangerous_schemes_and_relative_links_are_not_anchors():
    text = "[ftp](ftp://example.com) [相对](/relative) [data](data:text/html,x) [mail](mailto:a@b.com)"
    out = render_markdown(text)
    assert "<a " not in out
    for label in ("ftp", "相对", "data", "mail"):
        assert label in out


def test_valid_http_and_https_anchors_only():
    text = "[安全](https://example.com/a) 和 [明文](http://example.com/b)"
    out = render_markdown(text)
    assert '<a href="https://example.com/a" rel="noopener noreferrer" target="_blank">安全</a>' in out
    assert '<a href="http://example.com/b" rel="noopener noreferrer" target="_blank">明文</a>' in out

    raw = '<a href="https://example.com/c" target="_self" onclick="x">原始</a>'
    out2 = render_markdown(raw)
    assert '<a href="https://example.com/c" rel="noopener noreferrer" target="_blank">原始</a>' in out2
    assert "_self" not in out2
    assert "onclick" not in out2


def test_event_attributes_removed_and_color_styles_kept():
    raw = '<span onclick="evil()" style="font-weight: bold; color: red; background-image:url(javascript:alert(1)); position: fixed">重点</span>'
    out = render_markdown(raw)
    assert "onclick" not in out.lower()
    assert "javascript" not in out.lower()
    assert "url(" not in out.lower()
    assert "position" not in out.lower()
    assert "重点" in out
    assert "font-weight: bold" in out
    assert "color: red" in out


def test_style_capable_tags_keep_filtered_class_and_style():
    raw = (
        '<div class="box highlight" style="color: blue; position: absolute; font-style: italic">内容</div>'
        '<code style="background-color: #eef">code</code>'
    )
    out = render_markdown(raw)
    assert '<div class="box highlight" style="color: blue; font-style: italic">内容</div>' in out
    assert '<code style="background-color: #eef">code</code>' in out
    assert "position" not in out
    assert "absolute" not in out


def test_other_allowed_tags_drop_attributes():
    out = render_markdown('<p onclick="evil()" style="color: red">段落</p>')
    assert out == "<p>段落</p>"


@pytest.mark.parametrize(
    "tag",
    ["script", "style", "iframe", "object", "embed", "svg", "math", "form", "input", "button"],
)
def test_dangerous_tags_are_removed(tag):
    if tag in ("input", "embed"):
        payload = f'<{tag} src="https://evil.example/x">安全文本'
    elif tag in ("script", "style", "svg", "math", "button"):
        payload = f'<{tag}>危险内容</{tag}>安全文本'
    else:
        payload = f'<{tag} data="x">危险内容</{tag}>安全文本'
    out = render_markdown(payload)
    assert f"<{tag}" not in out.lower()
    assert "evil.example" not in out
    assert "安全文本" in out


def test_unknown_tags_are_escaped_as_text():
    out = render_markdown("正文 <custom-tag data-x=\"1\">内容</custom-tag>")
    assert "&lt;custom-tag" in out
    assert "&lt;/custom-tag&gt;" in out
    assert "<custom-tag" not in out
    assert "内容" in out


def test_h5_not_allowed_and_escaped():
    out = render_markdown("##### 五级标题")
    assert "<h5>" not in out
    assert "&lt;h5&gt;五级标题&lt;/h5&gt;" in out


def test_comments_are_removed():
    out = render_markdown("前<!-- 隐藏注释 -->后")
    assert "隐藏注释" not in out
    assert "前" in out and "后" in out


def test_final_output_never_contains_forbidden_fragments():
    nasty = (
        "<script>alert(1)</script>"
        '<img src=x onerror=alert(2)>'
        "[x](javascript:alert(3))"
        "<iframe src=\"javascript:alert(4)\"></iframe>"
    )
    out = render_markdown(nasty)
    lowered = out.lower()
    for token in ("<script", "<img", "onerror=", "javascript:"):
        assert token not in lowered
    assert "<iframe" not in lowered
