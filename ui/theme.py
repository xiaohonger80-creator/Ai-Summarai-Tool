"""
Ai Summarai Studio — Modern CapCut-Inspired Visual Design System
================================================================
Theme Tokens & QSS Engine supporting:
- Obsidian Neon (Primary Default Studio Theme)
- Midnight Lime (Cyberpunk Dark Variant)
- Studio Daylight (Clean Editorial Light Theme)
"""

THEMES = {
    "obsidian": {
        "name_en": "Studio Slate (3-Color Clean)",
        "name_kh": "Studio Slate (៣ ពណ៌ស្អាត)",
        "bg_canvas": "#111318",
        "bg_surface": "#181B21",
        "bg_elevated": "#20242C",
        "bg_hover": "#282D37",
        "border_subtle": "#2C323C",
        "border_focus": "#3B82F6",
        "text_primary": "#F1F5F9",
        "text_secondary": "#94A3B8",
        "accent_primary": "#3B82F6",      # Studio Blue (Only Accent)
        "accent_primary_hover": "#2563EB",
        "accent_ai": "#3B82F6",
        "accent_ai_hover": "#2563EB",
        "accent_success": "#3B82F6",
        "accent_success_hover": "#2563EB",
        "accent_warning": "#94A3B8",
        "accent_danger": "#94A3B8",
        "selection": "rgba(59, 130, 246, 0.16)",
        "glass_btn": "#20242C",
        "glass_btn_hover": "#282D37",
    },
    "midnight": {
        "name_en": "Midnight Monochrome",
        "name_kh": "Midnight Monochrome",
        "bg_canvas": "#0E1015",
        "bg_surface": "#161920",
        "bg_elevated": "#1E222B",
        "bg_hover": "#262B36",
        "border_subtle": "#2C323C",
        "border_focus": "#60A5FA",
        "text_primary": "#F1F5F9",
        "text_secondary": "#94A3B8",
        "accent_primary": "#60A5FA",
        "accent_primary_hover": "#3B82F6",
        "accent_ai": "#60A5FA",
        "accent_ai_hover": "#3B82F6",
        "accent_success": "#60A5FA",
        "accent_success_hover": "#3B82F6",
        "accent_warning": "#94A3B8",
        "accent_danger": "#94A3B8",
        "selection": "rgba(96, 165, 250, 0.16)",
        "glass_btn": "#1E222B",
        "glass_btn_hover": "#262B36",
    },
    "daylight": {
        "name_en": "Studio Daylight",
        "name_kh": "Studio Daylight (ពន្លឺថ្ងៃ)",
        "bg_canvas": "#F1F5F9",
        "bg_surface": "#FFFFFF",
        "bg_elevated": "#F8FAFC",
        "bg_hover": "#E2E8F0",
        "border_subtle": "#CBD5E1",
        "border_focus": "#2563EB",
        "text_primary": "#0F172A",
        "text_secondary": "#475569",
        "accent_primary": "#2563EB",
        "accent_primary_hover": "#1D4ED8",
        "accent_ai": "#2563EB",
        "accent_ai_hover": "#1D4ED8",
        "accent_success": "#2563EB",
        "accent_success_hover": "#1D4ED8",
        "accent_warning": "#475569",
        "accent_danger": "#475569",
        "selection": "rgba(37, 99, 235, 0.14)",
        "glass_btn": "#F1F5F9",
        "glass_btn_hover": "#E2E8F0",
    },
}

# Alias for backwards compatibility with existing user configs
THEMES["capcut"] = THEMES["obsidian"]


def apply_app_palette(app, theme_key: str = "obsidian"):
    """Applies matching QPalette so Qt 6 popup QListViews (QComboBox) NEVER render white-on-white on Windows."""
    if app is None:
        return
    from PySide6.QtGui import QPalette, QColor
    t = THEMES.get(theme_key, THEMES["obsidian"])
    is_light = theme_key == "daylight"
    pal = QPalette()
    pal.setColor(QPalette.Window, QColor(t["bg_canvas"]))
    pal.setColor(QPalette.WindowText, QColor(t["text_primary"]))
    pal.setColor(QPalette.Base, QColor(t["bg_surface"]))
    pal.setColor(QPalette.AlternateBase, QColor(t["bg_elevated"]))
    pal.setColor(QPalette.ToolTipBase, QColor(t["bg_surface"]))
    pal.setColor(QPalette.ToolTipText, QColor(t["text_primary"]))
    pal.setColor(QPalette.Text, QColor(t["text_primary"]))
    pal.setColor(QPalette.Button, QColor(t["bg_elevated"]))
    pal.setColor(QPalette.ButtonText, QColor(t["text_primary"]))
    pal.setColor(QPalette.BrightText, QColor("#000000" if is_light else "#FFFFFF"))
    pal.setColor(QPalette.Highlight, QColor(t["accent_primary"]))
    pal.setColor(QPalette.HighlightedText, QColor("#FFFFFF" if is_light else "#0B0D10"))
    pal.setColor(QPalette.PlaceholderText, QColor(t["text_secondary"]))
    app.setPalette(pal)


def build_stylesheet(theme_key: str = "obsidian") -> str:
    t = THEMES.get(theme_key, THEMES["obsidian"])
    is_light = theme_key == "daylight"

    return f"""
    /* =========================================================================
       1. GLOBAL APPLICATION CANVAS & TYPOGRAPHY
       ========================================================================= */
    QMainWindow {{
        background-color: transparent;
        color: {t['text_primary']};
        font-family: "Inter", "Kantumruy Pro", "Noto Sans Khmer", "Khmer OS Battambang", "Segoe UI", sans-serif;
        font-size: 12.5px;
        font-weight: 500;
    }}

    QWidget#centralWidget {{
        background-color: transparent;
    }}

    QDialog {{
        background-color: {t['bg_canvas']};
        color: {t['text_primary']};
        font-family: "Inter", "Kantumruy Pro", "Noto Sans Khmer", "Khmer OS Battambang", "Segoe UI", sans-serif;
        font-size: 12.5px;
        font-weight: 500;
    }}

    QWidget {{
        color: {t['text_primary']};
        font-family: "Inter", "Kantumruy Pro", "Noto Sans Khmer", "Khmer OS Battambang", "Segoe UI", sans-serif;
        outline: none;
    }}

    QLabel {{
        background-color: transparent;
        color: {t['text_primary']};
    }}

    /* =========================================================================
       2. TOP NAVIGATION BAR & SURFACE PANELS
       ========================================================================= */
    QFrame#TopBar {{
        background-color: {t['bg_surface']};
        border: 1px solid {t['border_subtle']};
        border-radius: 8px;
    }}

    QFrame#StepBar {{
        background-color: {t['bg_surface']};
        border: 1px solid {t['border_subtle']};
        border-radius: 8px;
    }}

    QLabel#AppTitle {{
        font-size: 15px;
        font-weight: 800;
        letter-spacing: 0.5px;
        color: {t['accent_primary']};
    }}

    QLabel#SubTitle {{
        font-size: 11.5px;
        font-weight: 600;
        color: {t['text_secondary']};
    }}

    QLabel#FilePill {{
        background-color: {t['bg_elevated']};
        color: {t['text_primary']};
        border: 1px solid {t['border_subtle']};
        border-radius: 6px;
        padding: 4px 10px;
        font-family: "JetBrains Mono", "Consolas", monospace;
        font-size: 11.5px;
        font-weight: 600;
    }}

    QLabel#DropTitle {{
        font-size: 17px;
        font-weight: 800;
        color: {t['text_primary']};
    }}

    QLabel#DropHint, QLabel#StatusLbl {{
        font-size: 12px;
        font-weight: 500;
        color: {t['text_secondary']};
    }}

    QLabel#BgmLbl {{
        color: {t['text_secondary']};
        font-size: 11.5px;
        font-weight: 600;
    }}

    QLabel#BgmValLbl {{
        color: {t['accent_primary']};
        font-family: "JetBrains Mono", "Consolas", monospace;
        font-weight: 700;
        font-size: 11.5px;
    }}

    /* =========================================================================
       3. BUTTON SYSTEM & GRADIENT ACCENTS (Interactive Tactile Scale + Pointer)
       ========================================================================= */
    QPushButton, QToolButton {{
        cursor: pointer;
        background-color: {t['bg_elevated']};
        color: {t['text_primary']};
        border: 1px solid {t['border_subtle']};
        border-radius: 6px;
        padding: 5px 12px;
        font-size: 12px;
        font-weight: 600;
    }}

    QPushButton:hover, QToolButton:hover {{
        background-color: {t['bg_hover']};
        border-color: {t['accent_primary']};
        color: #FFFFFF;
        padding: 4px 13px 6px 11px;
    }}

    QPushButton:pressed, QToolButton:pressed {{
        background-color: {t['border_subtle']};
        padding: 6px 11px 4px 13px;
    }}

    QPushButton:disabled, QToolButton:disabled {{
        background-color: {t['bg_surface']};
        color: {t['text_secondary']};
        border-color: {t['border_subtle']};
        opacity: 0.5;
        padding: 5px 12px;
    }}

    /* Consolidated Tools Menu Button */
    QPushButton#BtnTools {{
        cursor: pointer;
        background-color: {t['glass_btn']};
        color: {t['text_primary']};
        border: 1px solid {t['border_subtle']};
        border-radius: 6px;
        font-weight: 700;
        padding: 5px 12px;
    }}
    QPushButton#BtnTools:hover {{
        background-color: {t['bg_hover']};
        border-color: {t['accent_primary']};
        color: {t['accent_primary']};
        padding: 4px 13px 6px 11px;
    }}
    QPushButton#BtnTools:pressed {{
        padding: 6px 11px 4px 13px;
    }}

    /* Primary CTA Button (Studio Blue Accent) */
    QPushButton#BtnGreen, QPushButton#BtnBlue {{
        cursor: pointer;
        background-color: {t['accent_primary']};
        color: #FFFFFF;
        border: 1px solid {t['accent_primary']};
        border-radius: 6px;
        font-weight: 700;
        font-size: 12px;
        padding: 5px 14px;
    }}
    QPushButton#BtnGreen:hover, QPushButton#BtnBlue:hover {{
        background-color: {t['accent_primary_hover']};
        border-color: {t['accent_primary_hover']};
        color: #FFFFFF;
        padding: 4px 15px 6px 13px;
    }}
    QPushButton#BtnGreen:pressed, QPushButton#BtnBlue:pressed {{
        padding: 6px 13px 4px 15px;
    }}
    QPushButton#BtnGreen:disabled, QPushButton#BtnBlue:disabled {{
        background-color: {t['bg_elevated']};
        color: {t['text_secondary']};
        border: 1px solid {t['border_subtle']};
        padding: 5px 14px;
    }}

    /* Unified Secondary Step & Utility Buttons (Clean Slate + Border + Accent Hover) */
    QPushButton#BtnCyan, QPushButton#BtnViolet, QPushButton#BtnAmber, QPushButton#BtnPurple, QPushButton#BtnRose {{
        cursor: pointer;
        background-color: {t['bg_elevated']};
        color: {t['text_primary']};
        border: 1px solid {t['border_subtle']};
        border-radius: 6px;
        font-weight: 700;
        padding: 5px 12px;
    }}
    QPushButton#BtnCyan:hover, QPushButton#BtnViolet:hover, QPushButton#BtnAmber:hover, QPushButton#BtnPurple:hover, QPushButton#BtnRose:hover {{
        background-color: {t['bg_hover']};
        border-color: {t['accent_primary']};
        color: #FFFFFF;
        padding: 4px 13px 6px 11px;
    }}
    QPushButton#BtnCyan:pressed, QPushButton#BtnViolet:pressed, QPushButton#BtnAmber:pressed, QPushButton#BtnPurple:pressed, QPushButton#BtnRose:pressed {{
        padding: 6px 11px 4px 13px;
    }}
    QPushButton#BtnCyan:disabled, QPushButton#BtnViolet:disabled, QPushButton#BtnAmber:disabled, QPushButton#BtnPurple:disabled, QPushButton#BtnRose:disabled {{
        background-color: {t['bg_surface']};
        color: {t['text_secondary']};
        border-color: {t['border_subtle']};
        padding: 5px 12px;
    }}

    QPushButton#BtnGlass {{
        cursor: pointer;
        background-color: {t['glass_btn']};
        color: {t['text_primary']};
        border: 1px solid {t['border_subtle']};
        border-radius: 6px;
        font-weight: 600;
        padding: 4px 8px;
    }}
    QPushButton#BtnGlass:hover {{
        background-color: {t['glass_btn_hover']};
        border-color: {t['accent_primary']};
        color: #FFFFFF;
        padding: 3px 9px 5px 7px;
    }}
    QPushButton#BtnGlass:pressed {{
        padding: 5px 7px 3px 9px;
    }}
    QPushButton#BtnGlass::menu-indicator {{
        image: none;
        width: 0px;
    }}

    /* Row Play Button (26px Circular) */
    QPushButton#RowPlayBtn {{
        cursor: pointer;
        background-color: {t['bg_elevated']};
        color: {t['accent_primary']};
        border: 1px solid {t['border_subtle']};
        border-radius: 13px;
        padding: 0px;
        font-weight: 800;
        font-size: 11px;
    }}
    QPushButton#RowPlayBtn:hover {{
        background-color: {t['accent_primary']};
        color: #0B0D10;
        border-color: {t['accent_primary']};
    }}

    /* Player Transport Controls */
    QPushButton#TransportBtn {{
        cursor: pointer;
        background-color: {t['bg_elevated']};
        color: {t['text_primary']};
        border: 1px solid {t['border_subtle']};
        border-radius: 6px;
        padding: 4px 8px;
        font-family: "JetBrains Mono", monospace;
        font-weight: 700;
        font-size: 11px;
    }}
    QPushButton#TransportBtn:hover {{
        background-color: {t['bg_hover']};
        border-color: {t['accent_primary']};
        color: {t['accent_primary']};
        padding: 3px 9px 5px 7px;
    }}
    QPushButton#TransportBtn:pressed {{
        padding: 5px 7px 3px 9px;
    }}

    /* Circular Play/Pause button in center transport */
    QPushButton#PlayCircleBtn {{
        cursor: pointer;
        background-color: {t['accent_primary']};
        color: #FFFFFF;
        border: none;
        border-radius: 18px;
        font-size: 14px;
        font-weight: 800;
    }}
    QPushButton#PlayCircleBtn:hover {{
        background-color: {t['accent_primary_hover']};
    }}

    /* =========================================================================
       4. INPUTS, COMBOBOXES & FORM CONTROLS
       ========================================================================= */
    QLineEdit, QComboBox, QSpinBox {{
        background-color: {t['bg_elevated']};
        color: {t['text_primary']};
        border: 1px solid {t['border_subtle']};
        border-radius: 6px;
        padding: 5px 8px;
        font-size: 12px;
        selection-background-color: {t['accent_primary']};
        selection-color: #0B0D10;
    }}

    QLineEdit:focus, QComboBox:focus, QSpinBox:focus {{
        border: 1px solid {t['accent_primary']};
    }}

    QCheckBox {{
        color: {t['text_primary']};
        font-size: 12px;
        spacing: 6px;
    }}
    QCheckBox::indicator {{
        width: 15px;
        height: 15px;
        border: 1px solid {t['border_subtle']};
        border-radius: 4px;
        background-color: {t['bg_elevated']};
    }}
    QCheckBox::indicator:checked {{
        background-color: {t['accent_primary']};
        border-color: {t['accent_primary']};
    }}

    QComboBoxPrivateContainer {{
        background-color: {t['bg_surface']};
        border: 1px solid {t['border_subtle']};
        border-radius: 6px;
    }}

    QComboBox QAbstractItemView, QComboBox QListView {{
        background-color: {t['bg_surface']};
        color: {t['text_primary']};
        border: 1px solid {t['border_subtle']};
        border-radius: 6px;
        padding: 4px;
        selection-background-color: {t['accent_primary']};
        selection-color: #0B0D10;
        outline: none;
    }}

    QComboBox QAbstractItemView::item, QComboBox QListView::item {{
        background-color: {t['bg_surface']};
        color: {t['text_primary']};
        padding: 6px 10px;
        min-height: 22px;
        border-radius: 4px;
    }}

    QComboBox QAbstractItemView::item:hover,
    QComboBox QAbstractItemView::item:selected,
    QComboBox QListView::item:hover,
    QComboBox QListView::item:selected {{
        background-color: {t['accent_primary']};
        color: #0B0D10;
        font-weight: 700;
    }}

    /* =========================================================================
       5. SCRIPT & TRANSCRIPT TABLE (Card Rows & Generous Khmer Line-Height)
       ========================================================================= */
    QTableWidget {{
        background-color: {t['bg_surface']};
        alternate-background-color: {t['bg_elevated']};
        color: {t['text_primary']};
        gridline-color: transparent;
        border: 1px solid {t['border_subtle']};
        border-radius: 8px;
        selection-background-color: {t['selection']};
        selection-color: {t['text_primary']};
        font-family: "Inter", "Kantumruy Pro", "Noto Sans Khmer", "Khmer OS Battambang", sans-serif;
        font-size: 13px;
    }}

    QHeaderView::section {{
        background-color: {t['bg_elevated']};
        color: {t['text_secondary']};
        font-size: 11.5px;
        font-weight: 700;
        padding: 8px 6px;
        border: none;
        border-bottom: 1px solid {t['border_subtle']};
    }}

    QTableWidget::item {{
        padding: 6px 4px;
        border-bottom: 1px solid {t['border_subtle']};
    }}

    QTableWidget::item:selected {{
        background-color: {t['selection']};
        color: {t['text_primary']};
    }}

    /* =========================================================================
       6. EQUAL-WIDTH SEGMENTED INSPECTOR TABS
       ========================================================================= */
    QTabWidget::pane {{
        background-color: {t['bg_surface']};
        border: 1px solid {t['border_subtle']};
        border-radius: 8px;
        padding: 6px;
    }}

    QTabBar::tab {{
        background-color: {t['bg_elevated']};
        color: {t['text_secondary']};
        border: 1px solid {t['border_subtle']};
        border-radius: 5px;
        padding: 6px 4px;
        margin-right: 2px;
        margin-bottom: 4px;
        font-size: 11px;
        font-weight: 600;
        min-width: 48px;
        text-align: center;
    }}

    QTabBar::tab:selected {{
        background-color: {t['bg_hover']};
        color: {t['accent_primary']};
        border-color: {t['accent_primary']};
        font-weight: 700;
    }}

    QTabBar::tab:hover:!selected {{
        background-color: {t['bg_hover']};
        color: {t['text_primary']};
    }}

    /* =========================================================================
       7. VISIBLE CUSTOM SLIDERS & PROGRESS BARS
       ========================================================================= */
    QSlider::groove:horizontal {{
        height: 4px;
        background: {t['border_subtle']};
        border-radius: 2px;
    }}

    QSlider::sub-page:horizontal {{
        background: {t['accent_primary']};
        border-radius: 2px;
    }}

    QSlider::handle:horizontal {{
        background: {t['accent_primary']};
        border: 2px solid #FFFFFF;
        width: 14px;
        height: 14px;
        margin: -5px 0;
        border-radius: 7px;
    }}

    QSlider::handle:horizontal:hover {{
        background: {t['accent_primary_hover']};
        width: 16px;
        height: 16px;
        margin: -6px 0;
        border-radius: 8px;
    }}

    QProgressBar {{
        background-color: {t['bg_elevated']};
        border: 1px solid {t['border_subtle']};
        border-radius: 6px;
        min-height: 18px;
        text-align: center;
        color: #FFFFFF;
        font-weight: 700;
        font-size: 10.5px;
    }}

    QProgressBar::chunk {{
        background-color: {t['accent_primary']};
        border-radius: 5px;
    }}

    /* =========================================================================
       8. CUSTOM ULTRA-SLIM SCROLLBARS
       ========================================================================= */
    QScrollBar:vertical {{
        background: transparent;
        width: 6px;
        margin: 0px;
    }}
    QScrollBar::handle:vertical {{
        background: rgba(142, 149, 165, 0.3);
        border-radius: 3px;
        min-height: 24px;
    }}
    QScrollBar::handle:vertical:hover {{
        background: rgba(142, 149, 165, 0.6);
    }}
    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
        height: 0px;
    }}

    QScrollBar:horizontal {{
        background: transparent;
        height: 6px;
        margin: 0px;
    }}
    QScrollBar::handle:horizontal {{
        background: rgba(142, 149, 165, 0.3);
        border-radius: 3px;
        min-width: 24px;
    }}
    QScrollBar::handle:horizontal:hover {{
        background: rgba(142, 149, 165, 0.6);
    }}
    QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{
        width: 0px;
    }}

    /* =========================================================================
       9. MENUS & POPUPS
       ========================================================================= */
    QMenu {{
        background-color: {t['bg_surface']};
        color: {t['text_primary']};
        border: 1px solid {t['border_subtle']};
        border-radius: 8px;
        padding: 6px;
        font-size: 12px;
    }}
    QMenu::item {{
        padding: 6px 14px;
        border-radius: 5px;
    }}
    QMenu::item:selected {{
        background-color: {t['selection']};
        color: {t['accent_primary']};
    }}
    QMenu::separator {{
        height: 1px;
        background-color: {t['border_subtle']};
        margin: 4px 6px;
    }}

    QToolTip {{
        background-color: {t['bg_elevated']};
        color: {t['text_primary']};
        border: 1px solid {t['border_subtle']};
        padding: 5px 8px;
        border-radius: 6px;
        font-size: 11.5px;
    }}

    QFrame#DropZone {{
        background-color: {t['bg_surface']};
        border: 2px dashed {t['border_subtle']};
        border-radius: 12px;
    }}
    QFrame#DropZone:hover {{
        border-color: {t['accent_primary']};
        background-color: {t['bg_elevated']};
    }}
    """


CLEAN_DARK_QSS = build_stylesheet("obsidian")
