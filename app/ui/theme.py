from __future__ import annotations


def _px(value: float) -> int:
    return max(1, int(round(value)))


def generate_qss(mode: str = "normal", font_scale: float = 1.0) -> str:
    """Return the application stylesheet for normal or classroom mode."""
    classroom = mode == "class"
    scale = max(0.9, min(1.4, float(font_scale or 1.0)))
    if classroom:
        base = max(24, _px(24 * max(1.0, scale)))
        answer = max(28, _px(28 * max(1.0, scale)))
        input_size = max(28, _px(28 * max(1.0, scale)))
        button_size = max(24, _px(26 * max(1.0, scale)))
        button_height = max(64, _px(64 * max(1.0, scale)))
        small = base
        bg = "#0B1020"
        panel = "#111827"
        panel_alt = "#172033"
        text = "#F8FAFC"
        muted = "#CBD5E1"
        border = "#475569"
        accent = "#FDE047"
        accent_text = "#111827"
        field_bg = "#0F172A"
        disabled_bg = "#1F2937"
        disabled_text = "#94A3B8"
    else:
        base = _px(18 * scale)
        answer = _px(20 * scale)
        input_size = _px(21 * scale)
        button_size = max(16, _px(19 * scale))
        button_height = max(52, _px(52 * scale))
        small = max(14, _px(16 * scale))
        bg = "#F3F6FB"
        panel = "#FFFFFF"
        panel_alt = "#F8FAFC"
        text = "#0F172A"
        muted = "#475569"
        border = "#CBD5E1"
        accent = "#2563EB"
        accent_text = "#FFFFFF"
        field_bg = "#FFFFFF"
        disabled_bg = "#E2E8F0"
        disabled_text = "#94A3B8"

    qss = f"""
QWidget {{
    font-size: {base}px;
    color: {text};
}}
QMainWindow, QWidget#homeView, QWidget#settingsView, QWidget#aboutView {{
    background-color: {bg};
}}
QLabel {{
    color: {text};
    background-color: transparent;
}}
QLabel#statusLabel {{
    font-size: {max(base + 2, 26) if classroom else base}px;
    font-weight: 700;
    color: {accent if classroom else "#1E3A8A"};
}}
QLabel#elapsedLabel {{
    font-size: {small}px;
    color: {muted};
    font-weight: 600;
}}
QLabel#talkHintLabel, QLabel#hintLabel {{
    font-size: {small}px;
    color: {muted};
}}
QLabel#configPathLabel, QLabel#pathValueLabel {{
    font-size: {small}px;
    color: {text};
    background-color: {panel_alt};
    border: 1px solid {border};
    border-radius: 8px;
    padding: 6px 8px;
}}
QLabel#saveStatusLabel {{
    font-size: {small}px;
    color: {"#86EFAC" if classroom else "#166534"};
    font-weight: 600;
}}
QLabel#diagnoseProgressLabel {{
    font-size: {small}px;
    color: {muted};
    font-weight: 600;
}}
QFrame#topNav {{
    background-color: {panel};
    border-bottom: 1px solid {border};
}}
QLabel#topNavTitle {{
    font-size: {small}px;
    font-weight: 700;
    color: {muted};
}}
QFrame#pathPanel {{
    background-color: {panel_alt};
    border: 1px solid {border};
    border-radius: 10px;
}}
QGroupBox {{
    font-size: {max(base, 20) if not classroom else base}px;
    font-weight: 700;
    color: {accent if classroom else "#1E3A8A"};
    background-color: {panel};
    border: 1px solid {border};
    border-radius: 12px;
    margin-top: 16px;
    padding: 14px 10px 10px 10px;
}}
QGroupBox::title {{
    subcontrol-origin: margin;
    subcontrol-position: top left;
    left: 14px;
    padding: 0 6px;
    background-color: {panel};
}}
QPlainTextEdit, QTextEdit {{
    font-size: {input_size}px;
    color: {text};
    background-color: {field_bg};
    border: 2px solid {border};
    border-radius: 12px;
    padding: 8px;
    selection-background-color: {accent};
    selection-color: {accent_text};
}}
QPlainTextEdit#questionEdit {{
    min-height: {104 if not classroom else 132}px;
}}
QPlainTextEdit#questionEdit:focus, QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus, QTextEdit:focus {{
    border-color: {accent};
}}
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox {{
    font-size: {max(base, 19) if not classroom else max(input_size - 2, 24)}px;
    min-height: {40 if not classroom else 52}px;
    color: {text};
    background-color: {field_bg};
    border: 1px solid {border};
    border-radius: 8px;
    padding: 4px 8px;
    selection-background-color: {accent};
    selection-color: {accent_text};
}}
QComboBox QAbstractItemView {{
    font-size: {max(base, 18)}px;
    color: {text};
    background-color: {panel};
    selection-background-color: {accent};
    selection-color: {accent_text};
}}
QPushButton {{
    font-size: {button_size}px;
    font-weight: 700;
    min-height: {button_height}px;
    padding: 6px 16px;
    color: {text};
    background-color: {panel_alt};
    border: 1px solid {border};
    border-radius: 12px;
}}
QPushButton:hover {{
    border-color: {accent};
}}
QPushButton:pressed {{
    background-color: {disabled_bg};
}}
QPushButton:disabled {{
    color: {disabled_text};
    background-color: {disabled_bg};
    border-color: {disabled_bg};
}}
QPushButton#sendButton {{
    font-size: {max(button_size, 22 if not classroom else 28)}px;
    color: {accent_text};
    background-color: {accent};
    border: none;
}}
QPushButton#talkButton {{
    color: {"#052E16" if classroom else "#FFFFFF"};
    background-color: {"#86EFAC" if classroom else "#0F766E"};
    border: none;
}}
QPushButton#stopButton {{
    color: {"#450A0A" if classroom else "#FFFFFF"};
    background-color: {"#FCA5A5" if classroom else "#DC2626"};
    border: none;
}}
QPushButton#classModeButton {{
    color: {accent_text if classroom else "#FFFFFF"};
    background-color: {accent if classroom else "#1E293B"};
    border: none;
}}
QPushButton#newChatButton, QPushButton#copyButton {{
    background-color: {panel};
}}
QPushButton[nav="true"] {{
    font-size: {small}px;
    min-height: {34 if not classroom else button_height}px;
    padding: 3px 12px;
    font-weight: 600;
    background-color: {panel_alt};
    border-radius: 8px;
}}
QPushButton#continueButton, QPushButton#retryButton {{
    min-height: {button_height}px;
    padding: 4px 14px;
    background-color: {panel};
}}
QTextBrowser#answerBrowser {{
    font-size: {answer}px;
    color: {text};
    background-color: {panel if not classroom else "#0F172A"};
    border: 1px solid {border};
    border-radius: 14px;
    padding: 8px;
}}
QTextBrowser#sourcesBrowser {{
    font-size: {max(base, 18) if not classroom else 24}px;
    color: {text};
    background-color: {panel if not classroom else "#0F172A"};
    border: 1px solid {border};
    border-radius: 12px;
    padding: 4px;
}}
QLabel#sourcesTitleLabel {{
    font-size: {max(base, 20) if not classroom else base}px;
    font-weight: 700;
    color: {accent if classroom else "#1E3A8A"};
}}
QFrame#continueBar {{
    background-color: {"#422006" if classroom else "#FEF3C7"};
    border: 2px solid {accent};
    border-radius: 10px;
}}
QLabel#continueBarLabel {{
    font-size: {small}px;
    color: {"#FEF08A" if classroom else "#78350F"};
    font-weight: 700;
}}
QFrame#errorBar {{
    background-color: {"#450A0A" if classroom else "#FEE2E2"};
    border: 2px solid {"#FCA5A5" if classroom else "#DC2626"};
    border-radius: 10px;
}}
QLabel#errorBarLabel {{
    font-size: {small}px;
    color: {"#FECACA" if classroom else "#7F1D1D"};
    font-weight: 700;
}}
QScrollArea {{
    border: none;
    background-color: transparent;
}}
QScrollArea > QWidget > QWidget {{
    background-color: transparent;
}}
QSlider::groove:horizontal {{
    height: 8px;
    background: {border};
    border-radius: 4px;
}}
QSlider::handle:horizontal {{
    width: 24px;
    margin: -8px 0;
    border-radius: 12px;
    background: {accent};
}}
QTextEdit#diagnoseOutput {{
    font-family: "Cascadia Mono", Consolas, "Microsoft YaHei", monospace;
    font-size: {small}px;
    background-color: {"#0F172A" if classroom else "#F8FAFC"};
    color: {text};
}}
QToolTip {{
    font-size: {max(base, 16)}px;
    color: {text};
    background-color: {panel};
    border: 1px solid {border};
}}
QMessageBox, QInputDialog, QFileDialog {{
    font-size: {base}px;
}}

QWidget#homeSidebar {{
    background-color: {panel};
    border-right: 1px solid {border};
}}
QWidget#homeMain {{
    background-color: {bg};
}}
QFrame#homeHeader {{
    background-color: {bg};
    border-bottom: 1px solid {border};
}}
QFrame#riskBanner {{
    background-color: {"#422006" if classroom else "#FEF3C7"};
    border: 1px solid {accent if classroom else "#F59E0B"};
    border-radius: 10px;
}}
QLabel#riskNoticeLabel {{
    font-size: {small}px;
    color: {"#FEF08A" if classroom else "#92400E"};
    font-weight: 600;
}}
QLabel#sidebarTitle {{
    font-size: {max(base, 20) if not classroom else base}px;
    font-weight: 800;
    color: {accent if classroom else "#1E3A8A"};
}}
QLabel#sidebarHintLabel, QLabel#filesHintLabel, QLabel#attachHintLabel,
QLabel#workspacePathLabel, QLabel#modelInfoLabel, QLabel#creditsRefreshLabel,
QLabel#modelLabel {{
    font-size: {small}px;
    color: {muted};
}}
QLabel#filesHintLabel, QLabel#sidebarHintLabel {{
    font-weight: 600;
}}
QLabel#attachNoticeLabel {{
    font-size: {small}px;
    color: {"#FCA5A5" if classroom else "#B91C1C"};
    font-weight: 700;
}}
QLabel#conversationTitleLabel {{
    font-size: {answer}px;
    font-weight: 800;
    color: {text};
}}
QLabel#workbuddyFallbackBadge {{
    font-size: {small}px;
    font-weight: 700;
    color: {"#111827" if classroom else "#92400E"};
    background-color: {accent if classroom else "#FEF3C7"};
    border: 1px solid {border};
    border-radius: 8px;
    padding: 4px 10px;
}}
QComboBox#workbuddyModelCombo {{
    min-height: {44 if not classroom else 52}px;
    font-size: {max(base, 17) if not classroom else button_size}px;
}}
QComboBox#workbuddyModelCombo:disabled {{
    color: {disabled_text};
    background-color: {disabled_bg};
    border-color: {disabled_bg};
}}
QPushButton#creditsCapsuleButton {{
    font-size: {max(small, 16) if not classroom else button_size}px;
    font-weight: 800;
    min-height: {44 if not classroom else button_height}px;
    padding: 4px 16px;
    border-radius: 22px;
    color: {accent if classroom else "#1E3A8A"};
    background-color: {panel};
    border: 2px solid {accent if classroom else "#2563EB"};
}}
QPushButton#refreshModelsButton, QPushButton#filesRefreshButton,
QPushButton#sidebarNewChatButton, QPushButton#newWorkspaceButton {{
    min-height: {44 if not classroom else button_height}px;
    padding: 4px 10px;
    font-size: {max(small, 16) if not classroom else button_size}px;
    font-weight: 700;
}}
QPushButton#newWorkspaceButton, QPushButton#sidebarNewChatButton {{
    background-color: {panel_alt};
}}
QFrame#composer {{
    background-color: {panel};
    border: 1px solid {border};
    border-radius: 14px;
}}
QFrame#attachmentBar {{
    background-color: transparent;
}}
QFrame#attachmentChip {{
    background-color: {panel_alt};
    border: 1px solid {border};
    border-radius: 10px;
}}
QLabel#attachmentChipLabel {{
    font-size: {small}px;
    font-weight: 600;
    color: {text};
}}
QPushButton#attachmentRemoveButton {{
    min-height: 44px;
    min-width: 44px;
    padding: 2px 8px;
    font-size: {small}px;
    font-weight: 700;
    border-radius: 10px;
}}
QListWidget {{
    font-size: {max(base, 17) if not classroom else button_size}px;
    color: {text};
    background-color: {panel_alt};
    border: 1px solid {border};
    border-radius: 10px;
    outline: 0;
    padding: 4px;
}}
QListWidget::item {{
    padding: 6px 8px;
    min-height: {34 if not classroom else 44}px;
    border-radius: 8px;
}}
QListWidget::item:hover {{
    background-color: {panel};
}}
QListWidget::item:selected {{
    background-color: {accent};
    color: {accent_text};
}}
QListWidget::item:disabled {{
    color: {disabled_text};
}}
QListWidget::indicator {{
    width: 20px;
    height: 20px;
}}
QFrame#accountRow {{
    background-color: {panel_alt};
    border: 1px solid {border};
    border-radius: 10px;
}}
QFrame#accountRow[current="true"] {{
    background-color: {"#052E16" if classroom else "#F0FDF4"};
    border: 2px solid {"#22C55E" if classroom else "#16A34A"};
}}
QLabel#accountDot {{
    color: #22C55E;
    font-size: {small}px;
    font-weight: 800;
}}
QLabel#accountNameLabel {{
    font-size: {max(base, 17) if not classroom else base}px;
    font-weight: 600;
    color: {text};
}}
QLabel#accountBalanceLabel {{
    font-size: {max(base, 18) if not classroom else base}px;
    font-weight: 800;
    color: {accent if classroom else "#166534"};
}}
QLabel#accountCurrentBadge {{
    font-size: {small}px;
    font-weight: 700;
    color: {"#86EFAC" if classroom else "#166534"};
}}
QLabel#creditsSectionLabel {{
    font-size: {max(base, 18) if not classroom else base}px;
    font-weight: 700;
    color: {accent if classroom else "#1E3A8A"};
}}
QLabel#creditsPackagesLabel, QLabel#creditsGuideLabel {{
    font-size: {max(base, 17) if not classroom else base}px;
    color: {text};
}}
QDialog#creditsPopover {{
    background-color: {bg};
}}
QLabel#creditsTitleLabel {{
    font-size: {max(base + 4, 24) if not classroom else base}px;
    font-weight: 800;
    color: {accent if classroom else "#1E3A8A"};
}}
QLabel#creditsRiskLabel {{
    font-size: {small}px;
    color: {"#FDE68A" if classroom else "#92400E"};
    background-color: {"#422006" if classroom else "#FEF3C7"};
    border: 1px solid {"#F59E0B" if classroom else "#FBBF24"};
    border-radius: 8px;
    padding: 6px 8px;
}}
QPushButton#creditsRefreshButton, QPushButton#creditsManageButton,
QPushButton#creditsLoginButton, QPushButton#creditsGoSettingsButton {{
    min-height: {44 if not classroom else button_height}px;
    padding: 4px 12px;
    font-size: {max(small, 16) if not classroom else button_size}px;
}}
QDialog#wbLoginDialog {{
    background-color: {bg};
}}
QLabel#wbLoginTitleLabel {{
    font-size: {max(base + 4, 24) if not classroom else base}px;
    font-weight: 800;
    color: {accent if classroom else "#1E3A8A"};
}}
QLabel#wbLoginGuideLabel {{
    font-size: {max(base, 17) if not classroom else base}px;
    color: {text};
}}
QLabel#wbLoginQrLabel {{
    background-color: #FFFFFF;
    color: {"#334155" if not classroom else "#0F172A"};
    border: 1px solid {border};
    border-radius: 8px;
    padding: 6px;
}}
QLineEdit#wbLoginLinkEdit {{
    font-size: {max(base, 17) if not classroom else base}px;
    min-height: {40 if not classroom else 52}px;
    color: {text};
    background-color: {field_bg};
    border: 1px solid {border};
    border-radius: 8px;
    padding: 4px 8px;
}}
QLabel#wbLoginStatusLabel {{
    font-size: {max(small, 16) if not classroom else small}px;
    font-weight: 600;
    color: {accent if classroom else "#1E3A8A"};
}}
QLabel#wbLoginRiskLabel {{
    font-size: {small}px;
    color: {"#FDE68A" if classroom else "#92400E"};
    background-color: {"#422006" if classroom else "#FEF3C7"};
    border: 1px solid {"#F59E0B" if classroom else "#FBBF24"};
    border-radius: 8px;
    padding: 6px 8px;
}}
QPushButton#wbLoginCopyButton, QPushButton#wbLoginOpenButton,
QPushButton#wbLoginRetryButton, QPushButton#wbLoginCancelButton {{
    min-height: {44 if not classroom else button_height}px;
    padding: 4px 12px;
    font-size: {max(small, 16) if not classroom else button_size}px;
}}
"""
    return qss.strip() + "\n"


def answer_document_css(mode: str = "normal", font_scale: float = 1.0) -> str:
    classroom = mode == "class"
    scale = max(0.9, min(1.4, float(font_scale or 1.0)))
    if classroom:
        base = max(28, _px(28 * max(1.0, scale)))
        text = "#F8FAFC"
        muted = "#CBD5E1"
        heading = "#FDE047"
        code_bg = "#1F2937"
        code_text = "#F8FAFC"
        quote_bg = "#172033"
        quote_border = "#FDE047"
        table_border = "#64748B"
        user_bg = "#1E3A8A"
        user_text = "#FFFFFF"
        math_bg = "#1F2937"
        math_text = "#FDE047"
    else:
        base = _px(20 * scale)
        text = "#0F172A"
        muted = "#475569"
        heading = "#1E3A8A"
        code_bg = "#F1F5F9"
        code_text = "#0F172A"
        quote_bg = "#EFF6FF"
        quote_border = "#2563EB"
        table_border = "#94A3B8"
        user_bg = "#EFF6FF"
        user_text = "#0F172A"
        math_bg = "#EEF2FF"
        math_text = "#1E3A8A"
    min_doc = 24 if classroom else 1
    code_size = max(min_doc, _px(base * 0.92)) if classroom else _px(base * 0.92)
    role_size = max(min_doc, _px(base * 0.9)) if classroom else _px(base * 0.9)
    meta_size = max(min_doc, _px(base * 0.82)) if classroom else _px(base * 0.82)
    snippet_size = max(min_doc, _px(base * 0.9)) if classroom else _px(base * 0.9)
    return f"""
body {{ color: {text}; font-size: {base}px; }}
p, li, td, th {{ color: {text}; font-size: {base}px; }}
h1 {{ color: {heading}; font-size: {_px(base * 1.45)}px; font-weight: 700; }}
h2 {{ color: {heading}; font-size: {_px(base * 1.3)}px; font-weight: 700; }}
h3 {{ color: {heading}; font-size: {_px(base * 1.18)}px; font-weight: 700; }}
h4 {{ color: {heading}; font-size: {_px(base * 1.08)}px; font-weight: 700; }}
code {{ font-family: "Cascadia Mono", Consolas, monospace; font-size: {code_size}px; background-color: {code_bg}; color: {code_text}; }}
pre {{ font-family: "Cascadia Mono", Consolas, monospace; font-size: {code_size}px; background-color: {code_bg}; color: {code_text}; padding: 8px; }}
pre code {{ background-color: transparent; }}
blockquote {{ background-color: {quote_bg}; border-left: 4px solid {quote_border}; color: {muted}; margin-left: 6px; padding-left: 10px; }}
table {{ border-collapse: collapse; }}
th, td {{ border: 1px solid {table_border}; padding: 4px 8px; }}
a {{ color: {"#93C5FD" if classroom else "#1D4ED8"}; text-decoration: underline; }}
.user-bubble {{ background-color: {user_bg}; color: {user_text}; padding: 8px; margin-top: 8px; margin-bottom: 4px; }}
.user-bubble p, .user-bubble div {{ color: {user_text}; }}
.assistant-bubble {{ padding: 2px; margin-bottom: 12px; }}
.role {{ font-weight: 700; color: {heading}; font-size: {role_size}px; }}
.placeholder {{ color: {muted}; font-style: italic; }}
.math {{ font-family: "Cambria Math", Consolas, monospace; background-color: {math_bg}; color: {math_text}; }}
hr {{ color: {table_border}; }}
.sources-empty {{ color: {muted}; font-style: italic; }}
.source-notice {{ color: {heading}; font-weight: 700; background-color: {quote_bg}; padding: 2px; }}
.source-card {{ background-color: {quote_bg}; border: 1px solid {table_border}; margin-top: 4px; margin-bottom: 4px; padding: 4px; }}
.source-meta {{ color: {muted}; font-size: {meta_size}px; }}
.source-snippet {{ color: {text}; font-size: {snippet_size}px; }}
.answer-meta {{ color: {muted}; font-size: {meta_size}px; }}
.model-badge {{ color: {heading}; font-weight: 700; }}
.usage-badge {{ color: {muted}; font-weight: 700; }}
.status-note {{ color: {muted}; font-style: italic; }}
.attachment-line {{ color: {muted}; font-size: {meta_size}px; }}
.sources-block {{ background-color: {quote_bg}; border: 1px solid {table_border}; border-radius: 8px; margin-top: 10px; padding: 8px; }}
.sources-title {{ color: {heading}; font-weight: 800; font-size: {role_size}px; }}
.sources-status {{ color: {muted}; font-size: {meta_size}px; }}
.welcome-title {{ color: {heading}; font-weight: 800; font-size: {_px(base * 1.3)}px; }}
.welcome-text {{ color: {text}; font-size: {base}px; }}
""".strip() + "\n"