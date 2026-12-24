"""原生（PySide6）半透明字幕悬浮窗。

作为独立进程运行（与 pywebview 主窗口分离，避免两个 GUI 事件循环冲突）：

    python -m realtime_subtitle.outputs.overlay_window --url http://127.0.0.1:PORT

冻结（PyInstaller）后由主程序通过 `--run-overlay` 重新拉起自身进入这里。

窗口特性：
  * 无边框、半透明黑底或文字背板、白字、圆角
  * 任意位置鼠标拖动；贴近边缘鼠标缩放
  * 鼠标移入才在右下角显示一排常用按钮（字号 +/-、暂停/继续、关闭）
  * 通过 WebSocket(`/ws`) 接收字幕，样式与网页版基本一致
"""

import os
import sys
import json
import math
import time
import queue
import base64
import inspect
import argparse
import asyncio
import threading
import urllib.request
from html import escape as _html_escape

import realtime_subtitle.text.sentence_segmentation as sentence_segmentation

# Win32 / Linux X11 窗口样式相关调用集中在这两个模块里，不要挪回本文件——火绒会对
# overlay_window 的字节码误报 Trojan/Python.ShellLoader.am。详见 win_overlay_native 的注释。
import realtime_subtitle.outputs.win_overlay_native as win_overlay_native
import realtime_subtitle.outputs.linux_overlay_native as linux_overlay_native

from PySide6.QtCore import Qt, QObject, Signal, QTimer, QPoint, QPointF, QRect, QRectF, QSettings, QSize, QEvent, QLocale
from PySide6.QtGui import (
    QCursor,
    QPainter,
    QColor,
    QBrush,
    QFont,
    QFontDatabase,
    QFontMetrics,
    QFontMetricsF,
    QIcon,
    QPainterPath,
    QPen,
    QPixmap,
    QTextCharFormat,
    QTextCursor,
    QTextDocument,
)
from PySide6.QtWidgets import (
    QApplication,
    QProxyStyle,
    QWidget,
    QTextEdit,
    QPushButton,
    QHBoxLayout,
    QStyle,
    QLabel,
    QGraphicsOpacityEffect,
)
from PySide6.QtSvg import QSvgRenderer

try:
    import websockets
except Exception:  # pragma: no cover - 仅在缺依赖时触发
    websockets = None


# ---------------------------------------------------------------------------
# 颜色 / 样式常量（与网页版 dark 主题大致对应）
# ---------------------------------------------------------------------------
FINAL_COLOR = "#e5e7eb"        # 已确定文本（接近白）
NONFINAL_COLOR = "#80c4ff"     # 进行中（亮蓝）
PLACEHOLDER_COLOR = "#9ca3af"  # 空状态 / 占位
TAG_BG = "rgba(255,255,255,0.16)"
TAG_FG = "#d1d5db"
SPEAKER_COLOR = "#9ca3af"
RUBY_RT_COLOR = "#9ca3af"      # 假名注音（与网页版 dark 主题 ruby rt 一致）
RUBY_RT_SCALE = 0.7            # 注音/正文字号比（对齐 350px 宽主窗口的 0.7em）
FONT_SC_FAMILY = "Noto Sans CJK SC"
FONT_JP_FAMILY = "Noto Sans CJK JP"
FONT_KR_FAMILY = "Noto Sans CJK KR"
SYSTEM_FONT_STACK = "'Segoe UI', 'Microsoft YaHei UI', 'Microsoft YaHei', 'Noto Sans CJK SC', 'Noto Sans CJK JP', 'Noto Sans CJK KR', 'WenQuanYi Micro Hei', 'Yu Gothic', 'Meiryo', 'Malgun Gothic', sans-serif"
BUNDLED_CJK_FONT_STACK = f"'{FONT_SC_FAMILY}', '{FONT_JP_FAMILY}', '{FONT_KR_FAMILY}', 'Microsoft YaHei UI', 'Microsoft YaHei', 'Segoe UI', sans-serif"
BUNDLED_SC_FONT_STACK = f"'{FONT_SC_FAMILY}', '{FONT_JP_FAMILY}', '{FONT_KR_FAMILY}', 'Microsoft YaHei UI', 'Microsoft YaHei', 'Segoe UI', sans-serif"
BUNDLED_JP_FONT_STACK = f"'{FONT_JP_FAMILY}', '{FONT_SC_FAMILY}', '{FONT_KR_FAMILY}', 'Yu Gothic', 'Meiryo', 'Segoe UI', sans-serif"
BUNDLED_KR_FONT_STACK = f"'{FONT_KR_FAMILY}', '{FONT_SC_FAMILY}', '{FONT_JP_FAMILY}', 'Malgun Gothic', 'Segoe UI', sans-serif"

RESIZE_MARGIN = 8              # 边缘缩放热区（像素）
MIN_W, MIN_H = 220, 120
BG_RADIUS = 14
HIT_TEST_ALPHA = 1             # Windows layered window: alpha=0 pixels cannot receive mouse input
BACKGROUND_MODE_WINDOW = "window"
BACKGROUND_MODE_TEXT = "text"
# At the standard 24px subtitle size: language-tag radius 7.6px + 6px inset
# = 13.6px. A fixed 14px radius keeps the two left arcs visually concentric.
TEXT_BACKDROP_RADIUS = 14


def _build_alpha_levels(n: int = 11) -> list[int]:
    """背景不透明度挡位：按 CIE L*（人眼感知亮度）等距取点。

    人眼感知的是「透过黑幕看到的背景亮度」，它正比于透光率 (1-alpha)，而非 alpha 本身；
    且对暗处更敏感。所以让透光率的感知亮度 L* 等距，再反推 alpha：
    透明端步子粗、不透明端步子细——这样从透明拨到不透明，每一挡的「变暗感」大致相同。
    两端固定为完全透明(0) / 完全不透明(255)。
    """
    levels = []
    for i in range(n):
        p = i / (n - 1)                           # 0=透明, 1=不透明
        l_star = 100.0 * (1.0 - p)                # 透过的背景亮度，感知等距
        if l_star <= 8.0:                         # CIE 线性段
            y = l_star / 903.3
        else:
            y = ((l_star + 16.0) / 116.0) ** 3    # CIE 立方段
        levels.append(round((1.0 - y) * 255))     # alpha = 1 - 透光率
    levels[0], levels[-1] = 0, 255                # 钉死两端
    return levels


# ≈ [0, 60, 110, 151, 183, 208, 226, 239, 247, 252, 255]
ALPHA_LEVELS = _build_alpha_levels()
# 默认沿用此前 ~150 的观感，取最接近的挡位（151）。
DEFAULT_ALPHA = min(ALPHA_LEVELS, key=lambda a: abs(a - 150))


def _resource_path(*parts: str) -> str:
    from realtime_subtitle.paths import bundle_path
    return bundle_path(*parts)


def get_custom_font_path() -> str | None:
    if getattr(sys, 'frozen', False):
        exe_dir = os.path.dirname(os.path.abspath(sys.executable))
        font_path = os.path.join(exe_dir, "NotoSansCJK-Regular.ttc")
    else:
        font_path = os.path.join(os.getcwd(), "NotoSansCJK-Regular.ttc")
    if os.path.exists(font_path):
        return font_path
    
    # Fallback to dev static folder font path
    static_font_path = _resource_path("static", "fonts", "NotoSansCJK-Regular.ttc")
    if os.path.exists(static_font_path):
        return static_font_path
    return None


def custom_font_exists() -> bool:
    return get_custom_font_path() is not None


def load_bundled_fonts() -> None:
    font_path = get_custom_font_path()
    if not font_path:
        return
    font_id = QFontDatabase.addApplicationFont(font_path)
    if font_id < 0:
        print(f"⚠️  Failed to load CJK font: {font_path}")


class InstantToolTipStyle(QProxyStyle):
    """Remove the default hover delay for overlay controls."""

    def styleHint(self, hint, option=None, widget=None, returnData=None):
        if hint == QStyle.SH_ToolTip_WakeUpDelay:
            return 0
        return super().styleHint(hint, option, widget, returnData)


_I18N_DATA = {
    "zh": {
        "font_dec": "减小字号",
        "font_inc": "增大字号",
        "alpha_dec": "背景更透明",
        "alpha_inc": "背景更不透明",
        "background_window": "背景模式：整个窗口 (点击改为仅文字背板)",
        "background_text": "背景模式：仅文字背板 (点击改为整个窗口)",
        "display_both": "当前：显示原文与译文 (点击切换为仅原文)",
        "display_original": "当前：仅显示原文 (点击切换为仅译文)",
        "display_translation": "当前：仅显示译文 (点击切换为显示全部)",
        "flow_up": "字幕向上流动 (点击改为向下流动)",
        "flow_down": "字幕向下流动 (点击改为向上流动)",
        "passthrough_off": "穿透模式：关闭 (开启后除按钮外鼠标均可穿透)",
        "passthrough_on": "穿透模式：开启 (关闭后鼠标无法穿透悬浮窗)",
        "furigana_off": "开启注音（可在主界面设置中修改语言）",
        "furigana_on": "关闭注音（可在主界面设置中修改语言）",
        "furigana_off_with_langs": "开启注音：{languages}（可在主界面设置中修改）",
        "furigana_on_with_langs": "关闭注音（当前：{languages} · 可在主界面设置中修改）",
        "furigana_no_langs_off": "开启注音（请先在主界面设置 → 语言学习中选择语言）",
        "furigana_no_langs_on": "注音已开启，但未选择任何语言（请在主界面设置 → 语言学习中开启）",
        "learning_ja_furigana": "日语假名",
        "learning_zh_pinyin": "中文拼音",
        "learning_ko_romanization": "韩语罗马音",
        "restart": "重启识别",
        "restarting": "正在重启识别",
        "restart_failed": "重启失败，点击重试",
        "pause": "暂停识别",
        "resume": "继续识别",
        "usage_limit_paused_badge": "为节省额度，识别已自动暂停，可手动恢复",
        "close": "关闭悬浮窗"
    },
    "en": {
        "font_dec": "Decrease font size",
        "font_inc": "Increase font size",
        "alpha_dec": "More transparent background",
        "alpha_inc": "More opaque background",
        "background_window": "Background: whole window (click for text only)",
        "background_text": "Background: text only (click for whole window)",
        "display_both": "Current: original + translation (click for original only)",
        "display_original": "Current: original only (click for translation only)",
        "display_translation": "Current: translation only (click for both)",
        "flow_up": "Subtitles flow upward (click to flow downward)",
        "flow_down": "Subtitles flow downward (click to flow upward)",
        "passthrough_off": "Click-through mode: disabled (click to enable)",
        "passthrough_on": "Click-through mode: enabled (click to disable)",
        "furigana_off": "Enable phonetic annotations (configurable in main Settings)",
        "furigana_on": "Disable phonetic annotations (configurable in main Settings)",
        "furigana_off_with_langs": "Enable phonetic annotations: {languages} (change in main Settings)",
        "furigana_on_with_langs": "Disable phonetic annotations (Active: {languages} · change in main Settings)",
        "furigana_no_langs_off": "Enable phonetic annotations (select languages in main Settings → Language learning)",
        "furigana_no_langs_on": "Phonetic annotations enabled, but no languages are selected (enable in main Settings → Language learning)",
        "learning_ja_furigana": "Japanese furigana",
        "learning_zh_pinyin": "Chinese pinyin",
        "learning_ko_romanization": "Korean romanization",
        "restart": "Restart recognition",
        "restarting": "Restarting recognition",
        "restart_failed": "Restart failed, click to retry",
        "pause": "Pause recognition",
        "resume": "Resume recognition",
        "usage_limit_paused_badge": "Paused to save quota · Click to resume",
        "close": "Close subtitle overlay window"
    },
    "ja": {
        "font_dec": "フォントサイズを小さくする",
        "font_inc": "フォントサイズを大きくする",
        "alpha_dec": "背景の透明度を上げる",
        "alpha_inc": "背景の不透明度を上げる",
        "background_window": "背景：ウィンドウ全体 (クリックで文字のみ)",
        "background_text": "背景：文字の背面のみ (クリックでウィンドウ全体)",
        "display_both": "現在：原文＋訳文 (クリックで原文のみ表示)",
        "display_original": "現在：原文のみ (クリックで訳文のみ表示)",
        "display_translation": "現在：訳文のみ (クリックで両方表示)",
        "flow_up": "字幕は上方向に流れます (クリックで下方向に変更)",
        "flow_down": "字幕は下方向に流れます (クリックで上方向に変更)",
        "passthrough_off": "マウスクリック透過：無効 (クリックで有効化)",
        "passthrough_on": "マウスクリック透過：有効 (クリックで無効化)",
        "furigana_off": "発音ガイドを有効にする（メイン画面の設定で言語を変更可能）",
        "furigana_on": "発音ガイドを無効にする（メイン画面の設定で言語を変更可能）",
        "furigana_off_with_langs": "発音ガイドを有効にする：{languages}（メイン画面の設定で変更可能）",
        "furigana_on_with_langs": "発音ガイドを無効にする（有効：{languages} · メイン画面の設定で変更可能）",
        "furigana_no_langs_off": "発音ガイドを有効にする（メイン画面の設定 → 語学学習で言語を選択してください）",
        "furigana_no_langs_on": "発音ガイドは有効ですが言語が未選択です（メイン画面の設定 → 語学学習で有効にしてください）",
        "learning_ja_furigana": "日本語ふりがな",
        "learning_zh_pinyin": "中国語ピンイン",
        "learning_ko_romanization": "韓国語ローマ字",
        "restart": "認識を再起動",
        "restarting": "認識を再起動中",
        "restart_failed": "再起動に失敗、クリックして再試行",
        "pause": "認識を一時停止",
        "resume": "認識を再開",
        "usage_limit_paused_badge": "クォータ節約のため自動一時停止・クリックで再開",
        "close": "字幕オーバーレイウィンドウを閉じる"
    },
    "ko": {
        "font_dec": "글꼴 크기 줄이기",
        "font_inc": "글꼴 크기 늘리기",
        "alpha_dec": "배경을 더 투명하게",
        "alpha_inc": "배경을 더 불투명하게",
        "background_window": "배경: 전체 창 (클릭하여 글자 뒤만 표시)",
        "background_text": "배경: 글자 뒤만 (클릭하여 전체 창 표시)",
        "display_both": "현재: 원문+번역문 (클릭 시 원문만 표시)",
        "display_original": "현재: 원문만 표시 (클릭 시 번역문만 표시)",
        "display_translation": "현재: 번역문만 표시 (클릭 시 둘 다 표시)",
        "flow_up": "자막이 위로 흐릅니다 (클릭하여 아래로 변경)",
        "flow_down": "자막이 아래로 흐릅니다 (클릭하여 위로 변경)",
        "passthrough_off": "마우스 클릭 관통: 비활성화 (클릭 시 활성화)",
        "passthrough_on": "마우스 클릭 관통: 활성화 (클릭 시 비활성화)",
        "furigana_off": "발음 표기 활성화 (메인 설정에서 언어 변경 가능)",
        "furigana_on": "발음 표기 비활성화 (메인 설정에서 언어 변경 가능)",
        "furigana_off_with_langs": "발음 표기 활성화: {languages} (메인 설정에서 변경 가능)",
        "furigana_on_with_langs": "발음 표기 비활성화 (사용 중: {languages} · 메인 설정에서 변경 가능)",
        "furigana_no_langs_off": "발음 표기 활성화 (메인 설정 → 언어 학습에서 언어를 선택하세요)",
        "furigana_no_langs_on": "발음 표기가 켜져 있지만 선택된 언어가 없습니다 (메인 설정 → 언어 학습에서 켜세요)",
        "learning_ja_furigana": "일본어 후리가나",
        "learning_zh_pinyin": "중국어 병음",
        "learning_ko_romanization": "한국어 로마자 표기",
        "restart": "인식 재시작",
        "restarting": "인식 재시작 중",
        "restart_failed": "재시작 실패, 클릭하여 재시도",
        "pause": "인식 일시정지",
        "resume": "인식 재개",
        "usage_limit_paused_badge": "할당량 절약을 위해 자동 일시정지됨 · 클릭하여 재개",
        "close": "자막 오버레이 창 닫기"
    },
    "ru": {
        "font_dec": "Уменьшить размер шрифта",
        "font_inc": "Увеличить размер шрифта",
        "alpha_dec": "Сделать фон более прозрачным",
        "alpha_inc": "Сделать фон менее прозрачным",
        "background_window": "Фон: всё окно (нажмите для фона только под текстом)",
        "background_text": "Фон: только под текстом (нажмите для всего окна)",
        "display_both": "Сейчас: оригинал + перевод (нажмите для оригинала)",
        "display_original": "Сейчас: только оригинал (нажмите для перевода)",
        "display_translation": "Сейчас: только перевод (нажмите для всего)",
        "flow_up": "Субтитры движутся вверх (нажмите, чтобы направить вниз)",
        "flow_down": "Субтитры движутся вниз (нажмите, чтобы направить вверх)",
        "passthrough_off": "Режим сквозного клика: отключен (нажмите для включения)",
        "passthrough_on": "Режим сквозного клика: включен (нажмите для отключения)",
        "furigana_off": "Включить транскрипцию (настройка языков в главном окне)",
        "furigana_on": "Выключить транскрипцию (настройка языков в главном окне)",
        "furigana_off_with_langs": "Включить транскрипцию: {languages} (настройка в главном окне)",
        "furigana_on_with_langs": "Выключить транскрипцию (вкл.: {languages} · настройка в главном окне)",
        "furigana_no_langs_off": "Включить транскрипцию (выберите языки в Настройках главного окна → Изучение языков)",
        "furigana_no_langs_on": "Транскрипция включена, но языки не выбраны (включите в Настройках главного окна → Изучение языков)",
        "learning_ja_furigana": "Японская фуригана",
        "learning_zh_pinyin": "Китайский пиньинь",
        "learning_ko_romanization": "Корейская романизация",
        "restart": "Перезапустить распознавание",
        "restarting": "Перезапуск распознавания...",
        "restart_failed": "Сбой перезапуска, нажмите для повтора",
        "pause": "Приостановить распознавание",
        "resume": "Продолжить распознавание",
        "usage_limit_paused_badge": "Пауза для экономии квоты · Нажмите для продолжения",
        "close": "Закрыть окно оверлея субтитров"
    },
    "es": {
        "font_dec": "Disminuir tamaño de fuente",
        "font_inc": "Aumentar tamaño de fuente",
        "alpha_dec": "Fondo más transparente",
        "alpha_inc": "Fondo más opaco",
        "background_window": "Fondo: ventana completa (clic para solo texto)",
        "background_text": "Fondo: solo detrás del texto (clic para ventana completa)",
        "display_both": "Actual: original + traducción (clic para solo original)",
        "display_original": "Actual: solo original (clic para solo traducción)",
        "display_translation": "Actual: solo traducción (clic para ambos)",
        "flow_up": "Los subtítulos fluyen hacia arriba (clic para invertir)",
        "flow_down": "Los subtítulos fluyen hacia abajo (clic para invertir)",
        "passthrough_off": "Modo de paso del ratón: desactivado (clic para activar)",
        "passthrough_on": "Modo de paso del ratón: activado (clic para desactivar)",
        "furigana_off": "Activar anotaciones fonéticas (configurable en Ajustes principales)",
        "furigana_on": "Desactivar anotaciones fonéticas (configurable en Ajustes principales)",
        "furigana_off_with_langs": "Activar anotaciones fonéticas: {languages} (cambiar en Ajustes principales)",
        "furigana_on_with_langs": "Desactivar anotaciones fonéticas (Activo: {languages} · cambiar en Ajustes principales)",
        "furigana_no_langs_off": "Activar anotaciones fonéticas (selecciona idiomas en Ajustes principales → Aprendizaje de idiomas)",
        "furigana_no_langs_on": "Anotaciones fonéticas activadas, pero sin idiomas seleccionados (actívalos en Ajustes principales → Aprendizaje de idiomas)",
        "learning_ja_furigana": "Furigana japonés",
        "learning_zh_pinyin": "Pinyin chino",
        "learning_ko_romanization": "Romanización coreana",
        "restart": "Reiniciar reconocimiento",
        "restarting": "Reiniciando reconocimiento",
        "restart_failed": "Error al reiniciar, clic para reintentar",
        "pause": "Pausar reconocimiento",
        "resume": "Reanudar reconocimiento",
        "usage_limit_paused_badge": "Pausado para ahorrar cuota · Clic para reanudar",
        "close": "Cerrar ventana superpuesta de subtítulos"
    },
    "pt": {
        "font_dec": "Diminuir tamanho da fonte",
        "font_inc": "Aumentar tamanho da fonte",
        "alpha_dec": "Fundo mais transparente",
        "alpha_inc": "Fundo mais opaco",
        "background_window": "Fundo: janela inteira (clique para apenas o texto)",
        "background_text": "Fundo: apenas atrás do texto (clique para a janela inteira)",
        "display_both": "Atual: original + tradução (clique para apenas original)",
        "display_original": "Atual: apenas original (clique para apenas tradução)",
        "display_translation": "Atual: apenas tradução (clique para ambos)",
        "flow_up": "As legendas fluem para cima (clique para inverter)",
        "flow_down": "As legendas fluem para baixo (clique para inverter)",
        "passthrough_off": "Modo de passagem do mouse: desativado (clique para ativar)",
        "passthrough_on": "Modo de passagem do mouse: ativado (clique para desativar)",
        "furigana_off": "Ativar anotações fonéticas (configurável nas Configurações principais)",
        "furigana_on": "Desativar anotações fonéticas (configurável nas Configurações principais)",
        "furigana_off_with_langs": "Ativar anotações fonéticas: {languages} (alterar nas Configurações principais)",
        "furigana_on_with_langs": "Desativar anotações fonéticas (Ativo: {languages} · alterar nas Configurações principais)",
        "furigana_no_langs_off": "Ativar anotações fonéticas (selecione idiomas nas Configurações principais → Aprendizado de idiomas)",
        "furigana_no_langs_on": "Anotações fonéticas ativadas, mas nenhum idioma selecionado (ative nas Configurações principais → Aprendizado de idiomas)",
        "learning_ja_furigana": "Furigana japonês",
        "learning_zh_pinyin": "Pinyin chinês",
        "learning_ko_romanization": "Romanização coreana",
        "restart": "Reiniciar reconhecimento",
        "restarting": "Reiniciando reconhecimento",
        "restart_failed": "Falha ao reiniciar, clique para tentar novamente",
        "pause": "Pausar reconhecimento",
        "resume": "Retomar reconhecimento",
        "usage_limit_paused_badge": "Pausado para economizar cota · Clique para retomar",
        "close": "Fechar janela de sobreposição de legendas"
    }
}


_LEARNING_LANGUAGE_KEYS = (
    ("ja", "learning_ja_furigana"),
    ("zh", "learning_zh_pinyin"),
    ("ko", "learning_ko_romanization"),
)


_UI_LANGUAGE_OVERRIDE = "auto"


def set_ui_language(value) -> str:
    global _UI_LANGUAGE_OVERRIDE
    raw = str(value or "").strip().lower()
    _UI_LANGUAGE_OVERRIDE = raw if raw in _I18N_DATA else "auto"
    return _UI_LANGUAGE_OVERRIDE


def _overlay_lang() -> str:
    if _UI_LANGUAGE_OVERRIDE in _I18N_DATA:
        return _UI_LANGUAGE_OVERRIDE
    lang = QLocale.system().name().split('_')[0]
    return lang if lang in _I18N_DATA else "en"


def tr(key: str) -> str:
    lang = _overlay_lang()
    return _I18N_DATA[lang].get(key, _I18N_DATA["en"].get(key, key))


def _format_furigana_tooltip(enabled: bool, learning_languages) -> str:
    if not isinstance(learning_languages, dict):
        return tr("furigana_on" if enabled else "furigana_off")
    enabled_labels = [
        tr(label_key)
        for code, label_key in _LEARNING_LANGUAGE_KEYS
        if learning_languages.get(code)
    ]
    if not enabled_labels:
        return tr("furigana_no_langs_on" if enabled else "furigana_no_langs_off")
    sep = "、" if _overlay_lang() in ("zh", "ja") else ", "
    template = tr("furigana_on_with_langs" if enabled else "furigana_off_with_langs")
    return template.format(languages=sep.join(enabled_labels))


def _normalize_background_mode(value) -> str:
    return (BACKGROUND_MODE_TEXT
            if str(value) == BACKGROUND_MODE_TEXT
            else BACKGROUND_MODE_WINDOW)


def _paint_overlay_background(painter: QPainter, rect: QRect, bg_alpha: int,
                              background_mode: str,
                              show_outline: bool = False) -> None:
    mode = _normalize_background_mode(background_mode)
    alpha = max(0, min(255, int(bg_alpha)))
    painter.setRenderHint(QPainter.Antialiasing)

    # Layered windows do not receive mouse input on alpha=0 pixels under Windows.
    # A 1/255-alpha full-rect fill is visually transparent but keeps every point
    # draggable, including rounded corners and text-only background mode.
    painter.setPen(Qt.NoPen)
    painter.setBrush(QBrush(QColor(0, 0, 0, HIT_TEST_ALPHA)))
    painter.drawRect(rect)

    if mode == BACKGROUND_MODE_WINDOW and alpha > 0:
        painter.setBrush(QBrush(QColor(0, 0, 0, alpha)))
        painter.drawRoundedRect(rect, BG_RADIUS, BG_RADIUS)
    elif mode == BACKGROUND_MODE_TEXT and show_outline:
        outline = QRectF(rect).adjusted(0.75, 0.75, -0.75, -0.75)
        painter.setBrush(Qt.NoBrush)
        painter.setPen(QPen(QColor(255, 255, 255, 90), 1.5))
        painter.drawRoundedRect(outline, BG_RADIUS, BG_RADIUS)


class OverlayToolTip(QLabel):
    """Custom premium floating ToolTip for overlay window buttons with white background and black text."""

    def __init__(self, parent):
        super().__init__(parent)
        self.setStyleSheet("""
            QLabel {
                background-color: rgba(255, 255, 255, 0.98);
                color: #111827;
                border: 1px solid rgba(0, 0, 0, 0.15);
                border-radius: 6px;
                padding: 6px 12px;
                font-family: "Segoe UI", "Microsoft YaHei", "Yu Gothic", "Meiryo", "Malgun Gothic", "DengXian", -apple-system, BlinkMacSystemFont, "Helvetica Neue", Helvetica, Arial, sans-serif;
                font-size: 14px;
                font-weight: 500;
            }
        """)
        self.setVisible(False)


class ToolTipEventFilter(QObject):
    """Event filter to intercept button hovers and show custom tooltip positioned above the button, horizontally centered."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.parent_window = parent
        self.tooltip = None

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Enter:
            tip_text = obj.toolTip()
            if tip_text and self.parent_window:
                if not self.tooltip:
                    self.tooltip = OverlayToolTip(self.parent_window)
                self.tooltip.setText(tip_text)
                self.tooltip.adjustSize()

                rect = obj.rect()
                tooltip_w = self.tooltip.width()
                tooltip_h = self.tooltip.height()

                # Top center of the button in parent window coordinates
                parent_top_center = obj.mapTo(self.parent_window, QPoint(rect.width() // 2, 0))

                # Position the tooltip above the button, centered horizontally (6px gap)
                x = parent_top_center.x() - tooltip_w // 2
                y = parent_top_center.y() - tooltip_h - 6

                # Handle boundary clamping within parent window
                if x < 8:
                    x = 8
                elif x + tooltip_w > self.parent_window.width() - 8:
                    x = self.parent_window.width() - tooltip_w - 8

                if y < 8:
                    # If it goes off the top of the window, place it below the button
                    parent_bottom_center = obj.mapTo(self.parent_window, QPoint(rect.width() // 2, rect.height()))
                    y = parent_bottom_center.y() + 6

                self.tooltip.move(x, y)
                self.tooltip.raise_()
                self.tooltip.show()
        elif event.type() in (QEvent.Leave, QEvent.MouseButtonPress, QEvent.Hide):
            if self.tooltip:
                self.tooltip.hide()
        elif event.type() == QEvent.ToolTip:
            # Block native tooltips from showing
            return True

        return super().eventFilter(obj, event)


# Cache of SVG inner contents for each symbol ID
_SVG_SYMBOLS = {}
_RENDERER_CACHE = {}

def _load_svg_symbols():
    try:
        import xml.etree.ElementTree as ET
        # Resolve path to static/icons/lucide-sprite.svg
        from realtime_subtitle.paths import PROJECT_ROOT
        base_dir = str(PROJECT_ROOT)
        svg_path = os.path.join(base_dir, "static", "icons", "lucide-sprite.svg")
        if not os.path.exists(svg_path):
            if hasattr(sys, '_MEIPASS'):
                svg_path = os.path.join(sys._MEIPASS, "static", "icons", "lucide-sprite.svg")
        
        if os.path.exists(svg_path):
            tree = ET.parse(svg_path)
            root = tree.getroot()
            for elem in root.findall(".//{http://www.w3.org/2000/svg}symbol"):
                sym_id = elem.get("id")
                if sym_id:
                    inner_xml = "".join(ET.tostring(child, encoding='utf-8').decode('utf-8') for child in elem)
                    _SVG_SYMBOLS[sym_id] = inner_xml
            if not _SVG_SYMBOLS:
                for elem in root.findall(".//symbol"):
                    sym_id = elem.get("id")
                    if sym_id:
                        inner_xml = "".join(ET.tostring(child, encoding='utf-8').decode('utf-8') for child in elem)
                        _SVG_SYMBOLS[sym_id] = inner_xml
    except Exception as e:
        print(f"Error loading SVG symbols: {e}")

_load_svg_symbols()

def get_svg_renderer(name: str, color: str) -> QSvgRenderer:
    key = (name, color)
    if key in _RENDERER_CACHE:
        return _RENDERER_CACHE[key]
    
    inner_xml = _SVG_SYMBOLS.get(name, "")
    svg_xml = f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" width="24" height="24" fill="none" stroke="{color}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
    {inner_xml}
    </svg>"""
    renderer = QSvgRenderer(svg_xml.encode('utf-8'))
    _RENDERER_CACHE[key] = renderer
    return renderer


class VectorButton(QPushButton):
    """A button that draws vector graphics directly in paintEvent from local SVG sprite definitions."""

    def __init__(self, text: str, tip: str, slot, icon_name: str = None, parent=None):
        super().__init__(text, parent)
        self.setToolTip(tip)
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedSize(28, 24)
        self.setFocusPolicy(Qt.NoFocus)
        self.icon_name = icon_name
        self.clicked.connect(slot)

    def setIconName(self, name: str):
        if self.icon_name != name:
            self.icon_name = name
            self.update()

    def paintEvent(self, event):
        # 1. Let the stylesheet draw the button background, borders, hover/pressed states
        super().paintEvent(event)

        # 2. If there is no icon, we are done
        if not self.icon_name:
            return

        # 3. Draw the vector icon on top of the button background
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)

        color_str = "#bfdbfe" if "bfdbfe" in self.styleSheet() else "#f3f4f6"
        renderer = get_svg_renderer(self.icon_name, color_str)
        if renderer.isValid():
            renderer.render(p, QRectF(6, 4, 16, 16))
        
        p.end()


# ===========================================================================
# WebSocket 客户端（后台线程 + 独立 asyncio 事件循环）
# ===========================================================================
class WsBridge(QObject):
    """跨线程把原始消息字符串投递回 GUI 线程。"""
    message = Signal(str)
    status = Signal(bool)  # True=已连接


class ParentWatch:
    """Tells whether the main app process that started this overlay still runs.

    The main app passes its PID with --parent-pid. On Windows a handle to that
    process is opened right away, so a PID recycled for an unrelated process
    after the app exits cannot keep the overlay alive.
    """

    def __init__(self, pid: int | None = None):
        import os
        self.pid = int(pid) if pid else os.getppid()
        self._handle = None
        if os.name == "nt" and self.pid > 1:
            try:
                self._handle = win_overlay_native.open_process_for_wait(self.pid)
            except Exception:
                self._handle = None
        # The parent was already gone before the handle could be opened.
        self._gone_at_start = os.name == "nt" and self._handle is None

    def alive(self) -> bool:
        import os
        if self.pid <= 1 or self._gone_at_start:
            return False
        try:
            if os.name == "nt":
                return not win_overlay_native.process_handle_exited(self._handle)
            os.kill(self.pid, 0)
            return True
        except OSError:
            return False
        except Exception:
            return True


PARENT_CHECK_INTERVAL_MS = 1000


def install_parent_watchdog(app, parent_pid: int | None = None) -> "ParentWatch":
    """Quit ``app`` once the main app process is gone, however it ended.

    Runs on a GUI-thread timer, independent of the WebSocket: the overlay used
    to check its parent only after a disconnect, from a worker thread, so a
    main process that died without closing the socket cleanly could leave the
    overlay running in the background.
    """
    watch = ParentWatch(parent_pid)
    timer = QTimer(app)
    timer.setInterval(PARENT_CHECK_INTERVAL_MS)

    def check():
        if not watch.alive():
            timer.stop()
            app.quit()

    timer.timeout.connect(check)
    timer.start()
    app._parent_watch = (watch, timer)  # keep both alive with the app
    return watch


# 悬浮窗所有网络交互均指向本机 127.0.0.1 服务，必须显式绕过 Windows 系统代理（IE / WinINet 注册表代理），
# 避免被各类本地代理软件（如 Clash、v2rayN）劫持导致连不上回环端口。
_local_http_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _ws_connect_kwargs() -> dict:
    """本机 WebSocket 连接参数。显式指定 proxy=None，避免被系统代理劫持。"""
    kwargs = {"max_size": None, "ping_interval": 20}
    if websockets is not None:
        try:
            import inspect
            if "proxy" in inspect.signature(websockets.connect).parameters:
                kwargs["proxy"] = None
        except Exception:
            pass
    return kwargs


class WsClient(threading.Thread):
    def __init__(self, ws_url: str, bridge: WsBridge):
        super().__init__(daemon=True)
        self.ws_url = ws_url
        self.bridge = bridge
        self._stop = False
        self._loop = None
        self._ws = None

    def run(self):
        if websockets is None:
            return
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        try:
            self._loop.run_until_complete(self._main())
        except Exception:
            pass

    async def _main(self):
        connect_kwargs = _ws_connect_kwargs()
        while not self._stop:
            try:
                async with websockets.connect(self.ws_url, **connect_kwargs) as ws:
                    self._ws = ws
                    self.bridge.status.emit(True)
                    try:
                        async for msg in ws:
                            if self._stop:
                                break
                            if isinstance(msg, bytes):
                                try:
                                    msg = msg.decode("utf-8")
                                except Exception:
                                    continue
                            self.bridge.message.emit(msg)
                    finally:
                        if self._ws is ws:
                            self._ws = None
            except Exception:
                pass
            self._ws = None
            self.bridge.status.emit(False)
            if self._stop:
                break
            # Exit on a dead main app is handled by install_parent_watchdog.
            await asyncio.sleep(1.5)

    def send_json(self, payload: dict) -> bool:
        loop = self._loop
        ws = self._ws
        if self._stop or loop is None or ws is None or loop.is_closed():
            return False
        try:
            text = json.dumps(payload, separators=(",", ":"))
        except Exception:
            return False

        async def _safe_send(target_ws, message: str):
            try:
                await target_ws.send(message)
            except Exception:
                pass

        def _schedule():
            if self._ws is ws and not self._stop:
                loop.create_task(_safe_send(ws, text))

        try:
            loop.call_soon_threadsafe(_schedule)
            return True
        except Exception:
            return False

    def stop(self):
        self._stop = True
        loop = self._loop
        if loop is not None:
            try:
                loop.call_soon_threadsafe(lambda: None)
            except Exception:
                pass


# ===========================================================================
# 字幕状态 + 渲染（移植自网页版 app.js 的核心分句逻辑，做了简化）
# ===========================================================================
SENTENCE_PUNCT = "。．.!！?？…"


def _normalize_lang_code(lang) -> str:
    return str(lang or "").strip().lower().replace("_", "-")


def _subtitle_font_lang(lang) -> str:
    code = _normalize_lang_code(lang)
    primary = code.split("-", 1)[0]
    if primary in {"zh", "cmn", "yue", "lzh"}:
        return "zh-Hans"
    if primary == "ja":
        return "ja"
    if primary == "ko":
        return "ko"
    return ""


def _learning_lang_code(lang) -> str:
    code = _normalize_lang_code(lang)
    primary = code.split("-", 1)[0]
    if primary == "ja":
        return "ja"
    if primary in {"zh", "cmn"}:
        return "zh"
    if primary == "ko":
        return "ko"
    return ""


def _lang_attr(lang) -> str:
    font_lang = _subtitle_font_lang(lang)
    return f' lang="{font_lang}"' if font_lang else ""


def _font_stack_for_lang(lang, use_bundled_cjk_fonts: bool = False) -> str:
    if not use_bundled_cjk_fonts or not custom_font_exists():
        return SYSTEM_FONT_STACK
    font_lang = _subtitle_font_lang(lang)
    if font_lang == "ja":
        return BUNDLED_JP_FONT_STACK
    if font_lang == "ko":
        return BUNDLED_KR_FONT_STACK
    if font_lang:
        return BUNDLED_SC_FONT_STACK
    return BUNDLED_CJK_FONT_STACK


def _font_families_for_lang(lang, use_bundled_cjk_fonts: bool = False) -> list[str]:
    """把 CSS 字体栈解析成 QFont.setFamilies 可用的家族列表。"""
    stack = _font_stack_for_lang(lang, use_bundled_cjk_fonts)
    families = []
    for part in stack.split(","):
        name = part.strip().strip("'\"")
        if name and name != "sans-serif":
            families.append(name)
    return families


# ===========================================================================
# 发音注音（日语假名 / 中文拼音 / 韩语罗马音）：行为对齐网页版 static/js/furigana.js。
# 网页版用 kuromoji / pinyin-pro / koroman 以 <ruby> 标注；QTextEdit 的富文本不支持 <ruby>，
# 这里改为把整行 token 逐个画成「注音在上、正文在下」的内联图片（与语言标识 langtag 同一机制）。
#
# 分词与转写不在本进程做：悬浮窗把整行文本及语言 POST 到 server 的 /furigana，
# 由主窗口里已加载的网页版注音模块处理后返回 [[表面形, 注音|null], ...]。这样 exe 里
# 只保留网页版那一套词典，不再打包 Python 词典，且注音结果与网页版完全一致。
# ===========================================================================
class FuriganaService(QObject):
    """多语言注音服务：整行文本经 server 交给主窗口注音模块处理，结果按 (语言, 行文本) 缓存。

    语义对齐网页版 Furigana.createService：结果未就绪时 get_pairs 返回 None（调用方
    先按普通文本渲染），拿到结果后发 ready 信号触发整体重渲染。分词是异步网络请求，
    用单个后台工作线程串行处理，避免为每行文本各起一个线程。
    """

    ready = Signal()

    # 主窗口词典异步加载中（ready:false）时的重试节奏：最多等约 6 秒。
    _NOT_READY_RETRIES = 20
    _NOT_READY_INTERVAL = 0.3
    # 取词失败（无主窗口/请求失败）后的冷却：这段时间内该行直接按纯文本渲染，
    # 不再阻塞帧、也不狂发请求；冷却过后再试一次。
    _FAILED_COOLDOWN = 3.0

    def __init__(self, fetch_pairs, parent=None):
        super().__init__(parent)
        # fetch_pairs(text, lang) -> dict|None（兼容旧的 1 参回调）：执行一次 /furigana 请求。
        self._fetch_pairs = fetch_pairs
        self._enabled = False
        self._cache: dict[tuple[str, str], list] = {}
        self._failed: dict[tuple[str, str], float] = {}
        self._queue: "queue.Queue[tuple[str, str]]" = queue.Queue()
        self._queued: set[tuple[str, str]] = set()
        self._worker = None

    @staticmethod
    def _cache_key(text: str, lang: str = "ja") -> tuple[str, str]:
        return (_learning_lang_code(lang) or "ja", text)

    def set_enabled(self, enabled: bool):
        self._enabled = bool(enabled)
        if self._enabled:
            self._ensure_worker()
        else:
            self.clear()

    def is_enabled(self) -> bool:
        return self._enabled

    def _ensure_worker(self):
        if self._worker is None:
            self._worker = threading.Thread(target=self._run, daemon=True)
            self._worker.start()

    def get_pairs(self, text, lang: str = "ja"):
        """返回整行的 [(表面形, 注音|None), ...]；未就绪时返回 None 并排队获取。"""
        if not text or not self._enabled:
            return None
        key = self._cache_key(text, lang)
        cached = self._cache.get(key)
        if cached is not None:
            return cached
        if self._in_failed_cooldown(key):
            return None                       # 近期取词失败：不再排队，交由调用方渲染纯文本
        if key not in self._queued:
            self._queued.add(key)
            self._queue.put(key)
        return None

    def is_pending(self, text, lang: str = "ja") -> bool:
        """该行注音是否正在获取（值得阻塞本帧以避免"先纯文本后注音"的闪烁）。

        已缓存或处于失败冷却期时返回 False——此时应直接渲染纯文本，而非继续等待。
        """
        if not text or not self._enabled:
            return False
        key = self._cache_key(text, lang)
        if key in self._cache:
            return False
        return not self._in_failed_cooldown(key)

    def _in_failed_cooldown(self, key: tuple[str, str]) -> bool:
        ts = self._failed.get(key)
        if ts is None:
            return False
        if time.time() - ts < self._FAILED_COOLDOWN:
            return True
        self._failed.pop(key, None)           # 冷却结束，允许再次尝试
        return False

    def _run(self):
        while True:
            key = self._queue.get()
            code, text = key
            try:
                if not self._enabled:
                    continue
                pairs = self._resolve(text, code)
                if pairs is not None:
                    self._failed.pop(key, None)
                    if len(self._cache) >= 500:
                        self._cache.clear()
                    self._cache[key] = pairs
                else:
                    # 取词失败：记下冷却时间戳，让该行改走纯文本渲染。
                    if len(self._failed) >= 500:
                        self._failed.clear()
                    self._failed[key] = time.time()
                # 无论成功与否都发信号：成功→补注音重渲染；失败→解除阻塞、渲染纯文本。
                self.ready.emit()
            except Exception:
                pass
            finally:
                self._queued.discard(key)

    def _call_fetch_pairs(self, text: str, lang: str):
        try:
            sig = inspect.signature(self._fetch_pairs)
            params = list(sig.parameters.values())
            accepts_two = (
                len(params) >= 2
                or any(p.kind == inspect.Parameter.VAR_POSITIONAL for p in params)
            )
        except (TypeError, ValueError):
            accepts_two = True
        return self._fetch_pairs(text, lang) if accepts_two else self._fetch_pairs(text)

    def _resolve(self, text, lang: str = "ja"):
        """向 server 请求注音；主窗口词典还在加载就重试，缺失主窗口则放弃。"""
        for _ in range(self._NOT_READY_RETRIES):
            if not self._enabled:
                return None
            resp = self._call_fetch_pairs(text, lang)
            if not isinstance(resp, dict):
                return None                       # 无主窗口 / 请求失败：降级为纯文本
            if resp.get("ready"):
                pairs = []
                for pair in resp.get("pairs") or []:
                    if not pair:
                        continue
                    surface = pair[0] if len(pair) > 0 else ""
                    reading = pair[1] if len(pair) > 1 else None
                    if surface:
                        pairs.append((surface, reading or None))
                return pairs
            time.sleep(self._NOT_READY_INTERVAL)  # 词典加载中，稍后重试
        return None

    def clear(self):
        self._cache.clear()
        self._failed.clear()
        try:
            while True:
                self._queued.discard(self._queue.get_nowait())
        except queue.Empty:
            pass


# 注音图块的 img src 方案（同 langtag 机制，由 SubtitleTextEdit.loadResource 提供）。
_RUBY_SCHEME = "rubytk:"

# _furigana_line_html 的哨兵返回值：该行注音仍在获取中，本帧应阻塞
# （保持上一帧），等注音就绪后再整帧刷新，避免"先纯文本后注音"的闪烁。
_FURIGANA_PENDING = object()


# spec 只能用 URL 安全字符（QTextDocument 会把 img src 当 URL 规范化），
# 所以用 '.' 作分隔符、base64url 去掉 '=' 填充。
def _encode_ruby_spec(fs: int, non_final: bool, use_bundled: bool,
                      surface: str, reading, lang=None) -> str:
    def b64(value):
        raw = base64.urlsafe_b64encode((value or "").encode("utf-8")).decode("ascii")
        return raw.rstrip("=")
    base = (f"{int(fs)}.{1 if non_final else 0}.{1 if use_bundled else 0}"
            f".{b64(surface)}.{b64(reading or '')}")
    if lang is None:
        return base
    return f"{base}.{b64(_learning_lang_code(lang) or 'ja')}"


def _decode_ruby_spec_with_lang(spec: str):
    def unb64(value):
        padded = value + "=" * (-len(value) % 4)
        return base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8")
    try:
        parts = spec.split(".")
        if len(parts) not in (5, 6):
            return None
        fs_str, nf_str, bundled_str, surface_b64, reading_b64 = parts[:5]
        lang = unb64(parts[5]) if len(parts) == 6 else "ja"
        return (int(fs_str), nf_str == "1", bundled_str == "1",
                unb64(surface_b64), unb64(reading_b64), lang or "ja")
    except Exception:
        return None


def _decode_ruby_spec(spec: str):
    decoded = _decode_ruby_spec_with_lang(spec)
    if decoded is None:
        return None
    return decoded[:5]


# 用固定参考字串量各字体的「实际字形范围」（tight），而非 ascent/descent——后者含
# 大量内部行距，会在注音与正文之间留下空隙。参考串覆盖较高/带声调/有降部的字形。
_KANA_REF = "あぁきさしせぬのゆよぐぱぽっ"
_LATIN_RUBY_REF = "āáǎàēéěèīíǐìōóǒòūúǔùǖǘǚǜgjpqyÁÉÍ"
_KANJI_REF = "漢国鬱薔曜同"
_HANGUL_REF = "한글닭넓삶쐣"
_VISUAL_EXTENT_CACHE: dict = {}


def _visual_extent(fm: QFontMetricsF, ref: str, key) -> tuple[float, float]:
    """返回 (基线上方实际字形高度, 基线下方实际降部)，按 key 缓存。"""
    cached = _VISUAL_EXTENT_CACHE.get(key)
    if cached is None:
        r = fm.tightBoundingRect(ref)
        cached = (-r.top(), r.bottom())
        _VISUAL_EXTENT_CACHE[key] = cached
    return cached


def _make_ruby_pixmap(surface: str, reading: str, fs: int, non_final: bool,
                      use_bundled: bool, dpr: float = 1.0,
                      lang: str = "ja") -> QPixmap:
    """画一个「注音在上、正文在下」的 token 图块。

    同一行内所有 token（含无注音的）都用同一套竖直布局，保证注音基线、正文基线在
    整行内对齐。竖直排布按各字体的实际字形范围（tight）计算，让注音直接贴住正文，
    上下都不留字体内部行距造成的空隙。注音与正文水平居中（对应网页版 ruby-align:
    center，注音更宽时正文居中其下）。中文拼音/韩语罗马音会额外预留左右内边距，
    避免相邻宽音节（如 zh / ko 拉丁字母）首尾粘连。
    """
    code = _learning_lang_code(lang) or "ja"
    families = _font_families_for_lang(code, use_bundled)
    base_font = QFont()
    base_font.setFamilies(families)
    base_font.setPixelSize(int(fs))
    rt_font = QFont(base_font)
    # 主窗口宽 350px（server.py），命中网页版媒体查询 @media(max-width:768px)，
    # 此时 ruby rt 为 0.7em（非默认 0.5em）；悬浮窗对齐主窗口观感取 0.7。
    rt_px = max(6, round(fs * RUBY_RT_SCALE))
    rt_font.setPixelSize(rt_px)

    base_fm = QFontMetricsF(base_font)
    rt_fm = QFontMetricsF(rt_font)
    text = (surface or "").replace("\n", " ")
    rt_text = reading or ""
    base_w = base_fm.horizontalAdvance(text)
    rt_w = rt_fm.horizontalAdvance(rt_text) if rt_text else 0.0
    pad_x = max(2.0, float(round(rt_px * 0.2))) if (rt_text and code in ("zh", "ko")) else 0.0
    w = max(1.0, base_w, rt_w + pad_x * 2)

    fam_key = tuple(families)
    rt_ref = _LATIN_RUBY_REF if code in ("zh", "ko") else _KANA_REF
    base_ref = _HANGUL_REF if code == "ko" else _KANJI_REF
    rt_key = ("rt", code, fam_key, rt_px) if code in ("zh", "ko") else ("rt", fam_key, rt_px)
    base_key = ("base", code, fam_key, int(fs)) if code == "ko" else ("base", fam_key, int(fs))
    rt_asc, rt_desc = _visual_extent(rt_fm, rt_ref, rt_key)
    base_asc, _base_desc = _visual_extent(base_fm, base_ref, base_key)
    base_desc = base_fm.descent()          # 正文降部沿用字体度量，保证与普通行竖直节奏一致

    top_pad = max(1.0, fs * 0.03)          # 注音顶部一点点留白，别贴到上一行
    gap = max(1.0, fs * 0.04)              # 注音底 → 正文顶 的小间隙（贴住即可）
    rt_baseline = top_pad + rt_asc
    base_top = rt_baseline + rt_desc + gap
    base_baseline = base_top + base_asc
    h = base_baseline + base_desc
    dpr = dpr or 1.0

    pm = QPixmap(max(1, math.ceil(w * dpr)), max(1, math.ceil(h * dpr)))
    pm.setDevicePixelRatio(dpr)
    pm.fill(Qt.transparent)

    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setRenderHint(QPainter.TextAntialiasing)
    if rt_text:
        p.setFont(rt_font)
        p.setPen(QColor(RUBY_RT_COLOR))
        p.drawText(QPointF((w - rt_w) / 2, rt_baseline), rt_text)
    p.setFont(base_font)
    p.setPen(QColor(NONFINAL_COLOR if non_final else FINAL_COLOR))
    p.drawText(QPointF((w - base_w) / 2, base_baseline), text)
    p.end()
    return pm


def _ensure_speaker(spk):
    return "undefined" if spk is None else spk


class SubtitleModel:
    """维护 final / non-final token，并产出可渲染的「说话人块」结构。"""

    def __init__(self):
        self.final_tokens = []
        self.non_final_tokens = []
        # Local ASR publishes authoritative row snapshots instead of the
        # historic token stream.  Keep them independently so a translation
        # revision replaces its source row rather than adding a second line.
        self.local_segments = {}
        self._local_segment_order = []
        self._local_tombstones = set()
        self._local_insert_counter = 0
        # Own-speech rows (speak_update) share the chronological timeline but
        # stay separate from Listen local_segments so backend `order` values
        # and local_reset frames never collide with or wipe own speech.
        self.speak_segments = {}
        self._speak_segment_order = []
        self._speak_insert_counter = 0
        self._arrival_counter = 0
        self._ordinary_position = 0
        self._open_ordinary_positions = {}
        self._last_source_position_by_speaker = {}
        self._sentence_display_positions = {}
        self._last_ordinary_original_speaker = None
        self._last_ordinary_position = None
        self._last_arrival_kind = None

    def clear(self, preserve_existing=False):
        if preserve_existing:
            # 把进行中的 token 落定，避免重启时闪烁
            for tk in self.non_final_tokens:
                tk = dict(tk)
                tk["is_final"] = True
                self.final_tokens.append(tk)
        else:
            self.final_tokens = []
        self.non_final_tokens = []
        self._open_ordinary_positions.clear()

        if not preserve_existing:
            self.local_segments.clear()
            self._local_segment_order = []
            self._local_tombstones.clear()
            self._local_insert_counter = 0
            self.speak_segments.clear()
            self._speak_segment_order = []
            self._speak_insert_counter = 0
            self._arrival_counter = 0
            self._ordinary_position = 0
            self._last_source_position_by_speaker.clear()
            self._sentence_display_positions.clear()
            self._last_ordinary_original_speaker = None
            self._last_ordinary_position = None
            self._last_arrival_kind = None

    def _next_arrival_position(self) -> int:
        self._arrival_counter += 1
        return self._arrival_counter

    @staticmethod
    def _is_translation_token(token: dict) -> bool:
        return (token.get("translation_status") or "original") == "translation"

    @staticmethod
    def _token_sentence_id(token: dict) -> str:
        raw = token.get("llm_sentence_id")
        return str(raw).strip() if raw is not None else ""

    def _resolve_translation_position(self, token: dict) -> float:
        sid = self._token_sentence_id(token)
        if sid and sid in self._sentence_display_positions:
            return self._sentence_display_positions[sid]
        speaker = _ensure_speaker(token.get("speaker"))
        open_entry = self._open_ordinary_positions.get(speaker)
        if open_entry is not None:
            return open_entry["position"]
        if speaker in self._last_source_position_by_speaker:
            return self._last_source_position_by_speaker[speaker]
        return self._next_arrival_position()

    def _allocate_original_position(self, token: dict, *, is_final: bool) -> float:
        speaker = _ensure_speaker(token.get("speaker"))
        sid = self._token_sentence_id(token)
        open_entry = self._open_ordinary_positions.get(speaker)
        if open_entry is not None and sid and open_entry["sentence_id"] and open_entry["sentence_id"] != sid:
            open_entry = None
        if open_entry is None:
            pos = (
                self._sentence_display_positions[sid]
                if sid and sid in self._sentence_display_positions
                else self._next_arrival_position()
            )
            open_entry = {"position": pos, "sentence_id": sid, "has_final": bool(is_final)}
            self._open_ordinary_positions[speaker] = open_entry
        else:
            if is_final:
                open_entry["has_final"] = True
            if not open_entry["sentence_id"] and sid:
                open_entry["sentence_id"] = sid
        if sid:
            self._sentence_display_positions[sid] = open_entry["position"]
        self._last_source_position_by_speaker[speaker] = open_entry["position"]
        self._last_ordinary_original_speaker = speaker
        self._last_ordinary_position = open_entry["position"]
        self._ordinary_position = open_entry["position"]
        return open_entry["position"]

    def _close_ordinary_separator_position(self) -> float:
        if (
            self._last_ordinary_original_speaker is not None
            and self._last_ordinary_original_speaker in self._open_ordinary_positions
        ):
            entry = self._open_ordinary_positions.pop(self._last_ordinary_original_speaker)
            return entry["position"]
        if len(self._open_ordinary_positions) == 1:
            only_speaker = next(iter(self._open_ordinary_positions))
            entry = self._open_ordinary_positions.pop(only_speaker)
            return entry["position"]
        if self._open_ordinary_positions:
            self._open_ordinary_positions.clear()
            return self._last_ordinary_position if self._last_ordinary_position is not None else self._ordinary_position
        return self._last_ordinary_position if self._last_ordinary_position is not None else self._ordinary_position

    def apply_update(self, data: dict):
        # Match the browser: IPC/ordinary content in this frame precedes new
        # local rows. Translation-only row revisions and concurrent own speech
        # never split an open ordinary sentence.
        incoming_final = [tk for tk in (data.get("final_tokens") or []) if tk.get("text") != "<end>"]
        incoming_live = [tk for tk in (data.get("non_final_tokens") or []) if tk.get("text") != "<end>"]
        if incoming_final:
            has_final_original = any(
                not tk.get("is_separator") and not self._is_translation_token(tk)
                for tk in incoming_final
            )
            if has_final_original and self._last_arrival_kind == "local":
                self._open_ordinary_positions.clear()
            for tk in incoming_final:
                if tk.get("is_separator"):
                    pos = self._close_ordinary_separator_position()
                    self.final_tokens.append(dict(tk, _overlay_position=pos))
                elif self._is_translation_token(tk):
                    pos = self._resolve_translation_position(tk)
                    self._last_ordinary_position = pos
                    self._ordinary_position = pos
                    self.final_tokens.append(dict(tk, _overlay_position=pos))
                else:
                    pos = self._allocate_original_position(tk, is_final=True)
                    self.final_tokens.append(dict(tk, _overlay_position=pos))
            if has_final_original:
                self._last_arrival_kind = "ordinary"
        if "non_final_tokens" in data:
            has_live_original = any(
                not tk.get("is_separator") and not self._is_translation_token(tk)
                for tk in incoming_live
            )
            if has_live_original and self._last_arrival_kind == "local":
                self._open_ordinary_positions.clear()
            active_live_speakers = set()
            positioned_live = []
            for tk in incoming_live:
                if tk.get("is_separator"):
                    positioned_live.append(dict(tk, _overlay_position=self._ordinary_position))
                elif self._is_translation_token(tk):
                    pos = self._resolve_translation_position(tk)
                    positioned_live.append(dict(tk, _overlay_position=pos))
                else:
                    active_live_speakers.add(_ensure_speaker(tk.get("speaker")))
                    pos = self._allocate_original_position(tk, is_final=False)
                    positioned_live.append(dict(tk, _overlay_position=pos))
            self.non_final_tokens = positioned_live
            for spk in [
                speaker for speaker, entry in self._open_ordinary_positions.items()
                if not entry["has_final"] and speaker not in active_live_speakers
            ]:
                self._open_ordinary_positions.pop(spk, None)
            if has_live_original:
                self._last_arrival_kind = "ordinary"
        self._apply_local_segments(data)

    def retract(self, sentence_id) -> bool:
        """Drop a retracted sentence (e.g. short-interrupt repair) from the
        final buffer, matching the browser session's removal semantics."""
        identifier = str(sentence_id or "").strip()
        if not identifier:
            return False

        kept = []
        removed = False
        for token in self.final_tokens:
            token_sid = token.get("llm_sentence_id") if isinstance(token, dict) else None
            if token_sid is not None and str(token_sid) == identifier:
                removed = True
                continue
            kept.append(token)
        if not removed:
            return False

        # Only separators left invalid by the removal are discarded; other
        # token objects and their order stay untouched (same as the browser).
        for index in range(len(kept) - 1, -1, -1):
            token = kept[index]
            if not isinstance(token, dict) or not token.get("is_separator"):
                continue
            previous = kept[index - 1] if index > 0 else None
            following = kept[index + 1] if index + 1 < len(kept) else None
            if (
                not previous
                or not following
                or (
                    isinstance(previous, dict)
                    and isinstance(following, dict)
                    and previous.get("is_separator")
                    and following.get("is_separator")
                )
            ):
                kept.pop(index)

        self.final_tokens = kept
        return True

    def realign_translations(self, updates) -> bool:
        """Replace translation tokens for one or more sentence_ids without
        moving source tokens or separators (matches SubtitleSession).

        Only sentence_ids already present in ``final_tokens`` are touched, so
        unrelated windows (e.g. speak-only overlays) or cleared/reconnected
        models silently ignore foreign or stale realign frames.
        """
        if not isinstance(updates, list) or not updates:
            return False
        known_sids = {
            str(tk.get("llm_sentence_id") or "").strip()
            for tk in self.final_tokens
            if isinstance(tk, dict) and not tk.get("is_separator") and tk.get("llm_sentence_id")
        }
        if not known_sids:
            return False
        by_sid: dict[str, list[dict]] = {}
        for item in updates:
            if not isinstance(item, dict):
                continue
            sid = str(item.get("sentence_id") or "").strip()
            if not sid or sid not in known_sids:
                continue
            raw_tokens = item.get("translation_tokens")
            tokens = [
                tk for tk in (raw_tokens if isinstance(raw_tokens, list) else [])
                if isinstance(tk, dict) and tk.get("text") and tk.get("text") != "<end>"
            ]
            by_sid[sid] = tokens
        if not by_sid:
            return False

        self.final_tokens = [
            tk for tk in self.final_tokens
            if not (
                isinstance(tk, dict)
                and not tk.get("is_separator")
                and (tk.get("translation_status") or "original") == "translation"
                and str(tk.get("llm_sentence_id") or "") in by_sid
            )
        ]

        for sid, tokens in by_sid.items():
            pos = self._sentence_display_positions.get(sid, self._ordinary_position)
            for raw_tok in tokens:
                tok = dict(raw_tok)
                tok["is_final"] = True
                tok["translation_status"] = "translation"
                tok["llm_sentence_id"] = sid
                tok["pair_by_id"] = True
                tok["_overlay_position"] = pos
                self.final_tokens.append(tok)
        return True

    @staticmethod
    def _normalise_local_segment(value):
        if not isinstance(value, dict):
            return None
        identifier = str(value.get("id") or "").strip()
        try:
            revision = int(value.get("revision"))
        except (TypeError, ValueError):
            return None
        if not identifier:
            return None
        try:
            order = float(value.get("order"))
        except (TypeError, ValueError):
            order = None
        if order is not None and not math.isfinite(order):
            order = None
        is_self = bool(value.get("is_self")) or identifier.startswith("speak:")
        return {
            "id": identifier,
            "source": str(value.get("source") or ""),
            "translation": str(value.get("translation") or ""),
            "source_language": str(value.get("source_language") or ""),
            "target_language": str(value.get("target_language") or ""),
            "order": order,
            "revision": revision,
            "is_final": bool(value.get("is_final")),
            "is_self": is_self,
            "requires_translation": value.get("requires_translation") is not False,
        }

    def _sort_local_segments(self):
        def key(identifier):
            row = self.local_segments.get(identifier) or {}
            order = row.get("order")
            return (
                float("inf") if order is None else order,
                row.get("_insert_order", 0),
            )
        self._local_segment_order.sort(key=key)

    def _smallest_display_position_after(self, lower_bound: float) -> float:
        best = float("inf")
        for tk in self.final_tokens:
            pos = tk.get("_overlay_position")
            if isinstance(pos, (int, float)) and lower_bound < pos < best:
                best = pos
        for tk in self.non_final_tokens:
            pos = tk.get("_overlay_position")
            if isinstance(pos, (int, float)) and lower_bound < pos < best:
                best = pos
        for row in self.local_segments.values():
            pos = row.get("_display_position")
            if isinstance(pos, (int, float)) and lower_bound < pos < best:
                best = pos
        for row in self.speak_segments.values():
            pos = row.get("_display_position")
            if isinstance(pos, (int, float)) and lower_bound < pos < best:
                best = pos
        return best

    def _apply_local_segments(self, data: dict):
        if data.get("local_reset"):
            self.local_segments.clear()
            self._local_segment_order = []
            self._local_tombstones.clear()
            self._local_insert_counter = 0

        for raw_id in data.get("local_removed_segment_ids") or []:
            identifier = str(raw_id or "").strip()
            if not identifier:
                continue
            self._local_tombstones.add(identifier)
            self.local_segments.pop(identifier, None)
            self._local_segment_order = [
                row_id for row_id in self._local_segment_order if row_id != identifier
            ]

        new_ids = set()
        for raw in data.get("local_segments") or []:
            row = self._normalise_local_segment(raw)
            if row is None:
                continue
            if row["is_self"]:
                current = self.speak_segments.get(row["id"])
                if current is not None and row["revision"] <= current["revision"]:
                    continue
                if current is None:
                    row["_insert_order"] = self._speak_insert_counter
                    self._speak_insert_counter += 1
                    row["_display_position"] = self._next_arrival_position()
                    self.speak_segments[row["id"]] = row
                    self._speak_segment_order.append(row["id"])
                else:
                    row["_insert_order"] = current["_insert_order"]
                    row["_display_position"] = current["_display_position"]
                    self.speak_segments[row["id"]] = row
                continue
            if row["id"] in self._local_tombstones:
                continue
            current = self.local_segments.get(row["id"])
            if current is not None and row["revision"] <= current["revision"]:
                continue
            if current is None:
                row["_insert_order"] = self._local_insert_counter
                self._local_insert_counter += 1
                self.local_segments[row["id"]] = row
                self._local_segment_order.append(row["id"])
                new_ids.add(row["id"])
            else:
                row["_insert_order"] = current["_insert_order"]
                row["_display_position"] = current["_display_position"]
                self.local_segments[row["id"]] = row
        # Resolve positions after every row's order has been updated; a split
        # can insert a row at the old order of its following neighbor.
        self._sort_local_segments()
        for identifier in self._local_segment_order:
            if identifier in new_ids:
                row = self.local_segments[identifier]
                index = self._local_segment_order.index(row["id"])
                previous = next(
                    (
                        self.local_segments[other]
                        for other in reversed(self._local_segment_order[:index])
                        if "_display_position" in self.local_segments[other]
                    ),
                    None,
                )
                following = next(
                    (
                        self.local_segments[other]
                        for other in self._local_segment_order[index + 1:]
                        if "_display_position" in self.local_segments[other]
                    ),
                    None,
                )
                if previous and following:
                    upper = min(
                        following["_display_position"],
                        self._smallest_display_position_after(previous["_display_position"]),
                    )
                    row["_display_position"] = (previous["_display_position"] + upper) / 2
                elif following:
                    row["_display_position"] = following["_display_position"] - 0.001
                else:
                    row["_display_position"] = self._next_arrival_position()
                    self._last_arrival_kind = "local"
                    self._open_ordinary_positions.clear()

    def _segment_render_tokens(self, order_list, segment_map):
        tokens = []
        for identifier in order_list:
            row = segment_map.get(identifier)
            if not row:
                continue
            final = row["is_final"]
            speaker = "__self__" if row.get("is_self") else "0"
            tokens.append({
                "text": row["source"],
                "is_final": final,
                "speaker": speaker,
                "is_self": bool(row.get("is_self")),
                "language": row["source_language"],
                "source_language": row["source_language"],
                "translation_status": (
                    "original" if row["requires_translation"] else "none"
                ),
                "llm_sentence_id": identifier,
            })
            if row["translation"]:
                tokens.append({
                    "text": row["translation"],
                    "is_final": final,
                    "speaker": speaker,
                    "is_self": bool(row.get("is_self")),
                    "language": row["target_language"],
                    "source_language": row["source_language"],
                    "translation_status": "translation",
                    "llm_sentence_id": identifier,
                })
            # Row snapshots are already presentation units.  This also keeps
            # their translation attached to the matching source row.
            tokens.append({"is_separator": True, "is_final": final, "separator_type": "local",
                           "llm_sentence_id": identifier, "is_self": bool(row.get("is_self"))})
        return tokens

    def _local_render_tokens(self):
        tokens = self._segment_render_tokens(self._local_segment_order, self.local_segments)
        if getattr(self, "show_self_segments", True):
            tokens.extend(self._segment_render_tokens(self._speak_segment_order, self.speak_segments))
        return tokens

    # --- 构建渲染 token（final + non-final，必要时补 speculative 分隔） ---
    def _build_render_tokens(self):
        non_final = self.non_final_tokens or []
        has_nf_translation = any(
            (tk.get("translation_status") or "original") == "translation"
            for tk in non_final
        )
        if has_nf_translation:
            tokens = [*self.final_tokens, *non_final]
        else:
            tokens = list(self.final_tokens)
            n = len(non_final)
            for i, tk in enumerate(non_final):
                tokens.append(tk)
                is_last = i == n - 1
                text = (tk.get("text") or "").rstrip()
                if (not is_last and not tk.get("is_separator")
                        and text and text[-1] in SENTENCE_PUNCT):
                    tokens.append({"is_separator": True, "is_final": False,
                                   "_overlay_position": tk.get("_overlay_position", 0)})

        local = self._local_render_tokens()
        if local:
            groups = {}
            for tk in tokens:
                groups.setdefault(tk.get("_overlay_position", 0), []).append(tk)
            for tk in local:
                sid = tk["llm_sentence_id"]
                row = (
                    self.speak_segments.get(sid)
                    if tk.get("is_self")
                    else self.local_segments.get(sid)
                )
                if row is None:
                    row = self.local_segments.get(sid) or self.speak_segments.get(sid)
                if row is None:
                    continue
                position = row["_display_position"]
                groups.setdefault(position, []).append(tk)
            tokens = []
            for _, group in sorted(groups.items()):
                if tokens and not tokens[-1].get("is_separator"):
                    tokens.append({"is_separator": True, "is_final": bool(tokens[-1].get("is_final")),
                                   "separator_type": "local-bridge"})
                tokens.extend(group)
        return tokens

    # --- 分句（移植 renderSubtitles 的归组算法，去掉 furigana/LLM 等） ---
    def build_blocks(self):
        tokens = self._build_render_tokens()
        sentences = []
        current = None

        def start_sentence(
            speaker,
            requires=None,
            translation_only=False,
        ):
            nonlocal current
            s = {
                "speaker": _ensure_speaker(speaker),
                "original": [],
                "translation": [],
                "original_lang": None,
                "translation_lang": None,
                "requires_translation": requires,
                "translation_only": translation_only,
                "fake_translation": False,
                # llm_sentence_id of the first id-bearing source token: a
                # translation carrying the same id belongs to this row even
                # after later rows have started (same as the browser).
                "source_id": None,
                "closed": False,
            }
            sentences.append(s)
            if not translation_only:
                current = s
            return s

        def find_last(speaker, predicate):
            spk = _ensure_speaker(speaker)
            for s in reversed(sentences):
                if s["speaker"] == spk and predicate(s):
                    return s
            return None

        def translation_target(token, speaker):
            nearest = find_last(speaker, lambda s: not s["translation_only"])
            token_id = str(token.get("llm_sentence_id") or "")
            target = None
            if token_id:
                for s in reversed(sentences):
                    if s["source_id"] == token_id and not s["translation_only"]:
                        target = s
                        break
            # Semantic pairing ids can lag behind display boundaries. Once an
            # older row has a complete final translation, a stale id must not
            # funnel every later turn back into that row (static/js/render-
            # model.js). Ids the backend assigned on purpose (pair_by_id) are
            # exempt.
            if (
                target is not None
                and not token.get("pair_by_id")
                and nearest is not None
                and target is not nearest
                and target["closed"]
                and target["translation"]
                and all(t.get("is_final") for t in target["translation"])
                and sentence_segmentation.is_sentence_ending_punctuation(
                    "".join(str(t.get("text") or "") for t in target["translation"])
                )
                and nearest["requires_translation"] is not False
                and nearest["source_id"]
                and nearest["source_id"] != token_id
                and all(t.get("is_final") for t in nearest["original"])
                and all(str(t.get("llm_sentence_id") or "") == token_id for t in nearest["translation"])
            ):
                target = nearest
            return target or nearest

        for token in tokens:
            if token.get("is_separator"):
                if (current and current["requires_translation"] is not False
                        and not current["translation"]):
                    current["fake_translation"] = True
                if current:
                    current["closed"] = True
                current = None
                continue

            speaker = _ensure_speaker(token.get("speaker"))
            status = token.get("translation_status") or "original"

            if status == "translation":
                target = translation_target(token, speaker)
                if target is None:
                    target = start_sentence(speaker, translation_only=True)
                if target["translation_lang"] is None and token.get("language"):
                    target["translation_lang"] = token.get("language")
                if not target["original_lang"] and token.get("source_language"):
                    target["original_lang"] = token.get("source_language")
                target["translation"].append(token)
            else:
                requires = status != "none"
                start_new = False
                if not current:
                    start_new = True
                elif current["speaker"] != speaker:
                    start_new = True
                elif current["translation_only"]:
                    start_new = True
                elif (current["requires_translation"] is not None
                      and current["requires_translation"] != requires):
                    start_new = True
                if start_new:
                    current = start_sentence(speaker, requires=requires)
                if current["requires_translation"] is None:
                    current["requires_translation"] = requires
                lang = token.get("language")
                token_id = str(token.get("llm_sentence_id") or "")
                if current["original_lang"] is None and lang:
                    current["original_lang"] = lang
                elif (current["original_lang"] and lang and current["original_lang"] != lang
                      and not (token_id and current["source_id"] == token_id)):
                    current = start_sentence(speaker, requires=requires)
                    current["original_lang"] = lang
                if not current["source_id"] and token_id:
                    current["source_id"] = token_id
                current["original"].append(token)

        # 归并为说话人块
        blocks = []
        block = None
        for s in sentences:
            if not s["original"] and not s["translation"]:
                continue
            if not block or block["speaker"] != s["speaker"]:
                if block:
                    blocks.append(block)
                block = {"speaker": s["speaker"], "sentences": []}
            block["sentences"].append(s)
        if block:
            blocks.append(block)
        return blocks

    def trim_final_tokens_to_recent_sentences(self, max_sentences: int) -> None:
        """Trim history on the same sentence boundaries used for display."""
        if max_sentences <= 0 or not (self.final_tokens or self.local_segments or self.speak_segments):
            return

        saved_non_final = self.non_final_tokens
        self.non_final_tokens = []
        try:
            blocks = self.build_blocks()
        finally:
            self.non_final_tokens = saved_non_final

        sentences = [
            sentence
            for block in blocks
            for sentence in block["sentences"]
            if sentence["original"] or sentence["translation"]
        ]
        if len(sentences) <= max_sentences:
            return

        retained = sentences[-max_sentences:]
        retained_local_ids = {
            token.get("llm_sentence_id") for sentence in retained
            for token in sentence["original"] + sentence["translation"]
        }
        for identifier, row in list(self.local_segments.items()):
            if row["is_final"] and identifier not in retained_local_ids:
                self.local_segments.pop(identifier)
                self._local_segment_order.remove(identifier)
                self._local_tombstones.add(identifier)
        for identifier, row in list(self.speak_segments.items()):
            if row["is_final"] and identifier not in retained_local_ids:
                self.speak_segments.pop(identifier)
                self._speak_segment_order.remove(identifier)
        retained_token_ids = {
            id(token)
            for sentence in retained
            for token in (sentence["original"] + sentence["translation"])
        }
        if not retained_token_ids:
            return

        first_index = next(
            (
                index
                for index, token in enumerate(self.final_tokens)
                if id(token) in retained_token_ids
            ),
            None,
        )
        if first_index is None:
            self.final_tokens = []
        elif first_index > 0:
            self.final_tokens = self.final_tokens[first_index:]


# ===========================================================================
# 语言标识：渲染成真正的圆角矩形（QTextEdit 的富文本不支持 span 的 border-radius，
# 所以画成内联图片）。颜色沿用网页版 dark 主题（TAG_BG / TAG_FG）。
# ===========================================================================
_TAG_SCHEME = "langtag:"


def _make_tag_pixmap(text: str, fs: int, dpr: float = 1.0) -> QPixmap:
    text = (text or "").upper()
    # 等宽字体（与网页版 .language-tag 的 monospace 一致）。
    font = QFont("Consolas")
    font.setStyleHint(QFont.Monospace)
    font.setPixelSize(fs)
    font.setBold(True)
    fm = QFontMetrics(font)
    pad_x = max(5, int(fs * 0.6))
    pad_y = max(2, int(fs * 0.3))
    pill_w = fm.horizontalAdvance(text) + pad_x * 2
    pill_h = fm.height() + pad_y * 2
    gap = max(4, int(fs * 0.45))           # 标识右侧与正文的间距
    w = pill_w + gap
    dpr = dpr or 1.0

    pm = QPixmap(max(1, int(w * dpr)), max(1, int(pill_h * dpr)))
    pm.setDevicePixelRatio(dpr)
    pm.fill(Qt.transparent)

    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(255, 255, 255, 41))  # TAG_BG = rgba(255,255,255,0.16)
    radius = pill_h * 0.4                   # 明显的圆角矩形
    p.drawRoundedRect(QRectF(0, 0, pill_w, pill_h), radius, radius)
    p.setPen(QColor(TAG_FG))
    p.setFont(font)
    p.drawText(QRectF(0, 0, pill_w, pill_h), int(Qt.AlignCenter), text)
    p.end()
    return pm


class SubtitleTextEdit(QTextEdit):
    """QTextEdit with inline language badges and rounded per-line backdrops."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._tag_cache = {}
        self._ruby_cache = {}
        self._backdrop_enabled = False
        self._backdrop_alpha = 0
        self._backdrop_padding = 0
        self.viewport().setAutoFillBackground(False)

    def setTextBackdrop(self, enabled: bool, alpha: int, padding: int) -> None:
        state = (bool(enabled), max(0, min(255, int(alpha))), max(0, int(padding)))
        current = (self._backdrop_enabled, self._backdrop_alpha, self._backdrop_padding)
        if state == current:
            return
        self._backdrop_enabled, self._backdrop_alpha, self._backdrop_padding = state
        # Keep enough document inset for the backdrop's left/right padding so
        # rounded corners are never clipped by the viewport.
        self.document().setDocumentMargin(
            max(4, self._backdrop_padding) if self._backdrop_enabled else 4)
        self.viewport().update()

    def _backdrop_rects(self) -> list[QRectF]:
        """Return viewport-space rects for every laid-out visual subtitle line.

        QTextLine's height already contains the font's equal top/bottom leading.
        Extending its natural width by the same apparent leading adds the missing
        left/right inset. Inline image width is part of naturalTextRect, so the
        language badge is included automatically.
        """
        rects = []
        document = self.document()
        layout = document.documentLayout()
        offset = QPointF(
            -self.horizontalScrollBar().value(),
            -self.verticalScrollBar().value(),
        )
        block = document.begin()
        while block.isValid():
            block_rect = layout.blockBoundingRect(block)
            text_layout = block.layout()
            for index in range(text_layout.lineCount()):
                line = text_layout.lineAt(index)
                if line.naturalTextWidth() <= 0:
                    continue
                rect = line.naturalTextRect().translated(block_rect.topLeft() + offset)
                content_bounds = self._line_content_vertical_bounds(block, line)
                if content_bounds is not None:
                    content_top, content_bottom = content_bounds
                    content_center = (content_top + content_bottom) / 2
                    line_center = line.naturalTextRect().center().y()
                    rect.translate(0, content_center - line_center)
                rect.adjust(-self._backdrop_padding, 0,
                            self._backdrop_padding, 0)
                rects.append(rect)
            block = block.next()
        return rects

    def _line_content_vertical_bounds(self, block, line):
        """Measure actual glyph/image bounds in block-local coordinates."""
        line_start = line.textStart()
        line_end = line_start + line.textLength()
        top = None
        bottom = None

        iterator = block.begin()
        while not iterator.atEnd():
            fragment = iterator.fragment()
            fragment_start = fragment.position() - block.position()
            fragment_end = fragment_start + fragment.length()
            start = max(line_start, fragment_start)
            end = min(line_end, fragment_end)
            if start >= end:
                iterator += 1
                continue

            char_format = fragment.charFormat()
            if char_format.isImageFormat():
                name = char_format.toImageFormat().name()
                if name.startswith(_TAG_SCHEME):
                    pixmap = self._tag_pixmap(name[len(_TAG_SCHEME):])
                elif name.startswith(_RUBY_SCHEME):
                    pixmap = self._ruby_pixmap(name[len(_RUBY_SCHEME):])
                else:
                    iterator += 1
                    continue
                image_height = pixmap.height() / max(1.0, pixmap.devicePixelRatio())
                if char_format.verticalAlignment() == QTextCharFormat.AlignMiddle:
                    item_top = line.y() + (line.height() - image_height) / 2
                else:
                    # 无 vertical-align 的内联图片：底边落在文本基线上
                    item_top = line.y() + line.ascent() - image_height
                item_bottom = item_top + image_height
            else:
                text_start = start - fragment_start
                text_end = end - fragment_start
                # \u200b\uff1a\u5047\u540d\u884c token \u56fe\u5757\u95f4\u7684\u6362\u884c\u70b9\uff0c\u96f6\u5bbd\u4e0d\u53ef\u89c1\uff1b
                # tightBoundingRect \u5bf9\u5b83\u8fd4\u56de (100000,100000) \u54e8\u5175\u503c\uff0c\u5fc5\u987b\u5254\u9664\u3002
                visible_text = (fragment.text()[text_start:text_end]
                                .replace("\u2028", "").replace("\u200b", ""))
                if not visible_text:
                    iterator += 1
                    continue
                bounds = QFontMetricsF(char_format.font()).tightBoundingRect(visible_text)
                baseline = line.y() + line.ascent()
                item_top = baseline + bounds.top()
                item_bottom = baseline + bounds.bottom()

            top = item_top if top is None else min(top, item_top)
            bottom = item_bottom if bottom is None else max(bottom, item_bottom)
            iterator += 1

        return None if top is None else (top, bottom)

    def paintEvent(self, event):
        if self._backdrop_enabled and self._backdrop_alpha > 0:
            painter = QPainter(self.viewport())
            painter.setRenderHint(QPainter.Antialiasing)
            painter.setClipRect(event.rect())
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(0, 0, 0, self._backdrop_alpha))
            for rect in self._backdrop_rects():
                # Keep this for easy restoration if rounded backdrops are wanted again:
                # painter.drawRoundedRect(rect, TEXT_BACKDROP_RADIUS, TEXT_BACKDROP_RADIUS)
                painter.drawRect(rect)
            painter.end()
        super().paintEvent(event)

    def loadResource(self, rtype, name):
        try:
            s = name.toString()
        except Exception:
            s = str(name)
        if rtype == QTextDocument.ImageResource and s.startswith(_TAG_SCHEME):
            return self._tag_pixmap(s[len(_TAG_SCHEME):])
        if rtype == QTextDocument.ImageResource and s.startswith(_RUBY_SCHEME):
            return self._ruby_pixmap(s[len(_RUBY_SCHEME):])
        return super().loadResource(rtype, name)

    def _tag_pixmap(self, spec: str) -> QPixmap:
        cached = self._tag_cache.get(spec)
        if cached is not None:
            return cached
        fs_str, _, text = spec.partition("-")  # fs 是数字，第一个 '-' 即分隔符
        try:
            fs = int(fs_str)
        except ValueError:
            fs = 12
        pm = _make_tag_pixmap(text, fs, self.devicePixelRatioF())
        self._tag_cache[spec] = pm
        return pm

    def _ruby_pixmap(self, spec: str) -> QPixmap:
        cached = self._ruby_cache.get(spec)
        if cached is not None:
            return cached
        decoded = _decode_ruby_spec_with_lang(spec)
        if decoded is None:
            pm = QPixmap(1, 1)
            pm.fill(Qt.transparent)
        else:
            fs, non_final, use_bundled, surface, reading, lang = decoded
            pm = _make_ruby_pixmap(surface, reading, fs, non_final, use_bundled,
                                   self.devicePixelRatioF(), lang=lang)
        if len(self._ruby_cache) >= 800:
            self._ruby_cache.clear()
        self._ruby_cache[spec] = pm
        return pm




# ===========================================================================
# 悬浮窗
# ===========================================================================
class OverlayWindow(QWidget):
    _restart_finished = Signal(bool)

    # 子类（如 VR 悬浮窗）覆盖这些属性即可拥有独立的设置与连接身份。
    SETTINGS_NAME = "Overlay"
    WS_CLIENT = "overlay"
    DEFAULT_FONT_SIZE = 20

    def __init__(self, server_url: str):
        super().__init__()
        self.server_url = server_url.rstrip("/")
        self.model = SubtitleModel()
        # 最终译文按 sentence_id 覆盖；ASR 未 finalize 前的推测译文按原文匹配。
        self._refined_by_sid: dict[str, str] = {}
        self._refined_lang_by_sid: dict[str, str] = {}
        self._spec_by_source: dict[str, tuple[str, str]] = {}
        self._spec_pending_by_source: dict[str, str] = {}
        self.settings = QSettings("RealtimeSubtitle", self.SETTINGS_NAME)

        self.font_size = int(self.settings.value("font_size", self.DEFAULT_FONT_SIZE))
        self.bg_alpha = int(self.settings.value("bg_alpha", DEFAULT_ALPHA))
        self.background_mode = _normalize_background_mode(
            self.settings.value("background_mode", BACKGROUND_MODE_WINDOW))
        # 显示模式：both（原文+译文）/ original（仅原文）/ translation（仅译文）
        self.display_mode = str(self.settings.value("display_mode", "both"))
        self.flow_direction = str(self.settings.value("flow_direction", "up"))
        if self.flow_direction not in ("up", "down"):
            self.flow_direction = "up"
        self._user_furigana_enabled = str(
            self.settings.value("furigana_enabled", "false")).lower() in ("true", "1")
        self._learning_pack_enabled = True
        self._learning_languages = {"ja": True, "zh": True, "ko": True}
        self._reported_reading_features: set[str] = set()
        self.furigana_enabled = self._learning_pack_enabled and self._user_furigana_enabled
        self.furigana = FuriganaService(self._fetch_furigana, self)
        self.furigana.ready.connect(self._on_furigana_ready)
        if self.furigana_enabled:
            self.furigana.set_enabled(True)
        self.is_paused = False
        self.use_bundled_cjk_fonts = False
        self._restart_in_flight = False
        self._passthrough = False
        self._click_through_on = False
        self._mouse_inside = False

        self._drag_offset = None
        self._resize_edges = None
        self._resize_start_geo = None
        self._resize_start_mouse = None

        self.tooltip_filter = ToolTipEventFilter(self)

        # 缩放窗口时按 ~33fps 节流重渲染，让可见行数实时随高度变化（不必等下一帧字幕）。
        self._resize_render_timer = QTimer(self)
        self._resize_render_timer.setSingleShot(True)
        self._resize_render_timer.setInterval(30)
        self._resize_render_timer.timeout.connect(self._render)

        self._init_ui()
        self._restore_geometry()
        self._init_ws()
        self._restart_finished.connect(self._on_restart_finished)

        # 轮询光标位置以决定按钮显隐 + 穿透模式下的点击区域（比 enter/leave 更稳）。
        # 穿透模式要靠它实时切换「鼠标在按钮上→可点 / 其他地方→穿透」，故频率高一些。
        self._hover_timer = QTimer(self)
        self._hover_timer.setInterval(50)
        self._hover_timer.timeout.connect(self._update_button_visibility)
        self._hover_timer.start()

    # --------------------------------------------------------------- UI ----
    def _init_ui(self):
        self.setWindowTitle("Realtime Subtitle Overlay")
        flags = (
            Qt.Window
            | Qt.FramelessWindowHint
            | Qt.WindowStaysOnTopHint
            | Qt.WindowDoesNotAcceptFocus
        )
        if self._is_linux_xcb():
            # Keep the subtitle overlay in KWin's override-redirect/popup layer
            # so it remains visible above active fullscreen video/game windows.
            flags |= Qt.X11BypassWindowManagerHint
        self.setWindowFlags(flags)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setMouseTracking(True)
        self.setMinimumSize(MIN_W, MIN_H)
        self._apply_windows_no_activate_style()

        # 字幕文本区：不接收鼠标事件，让拖动/缩放在任意位置可用
        self.text = self._create_text_edit()
        self.text.setReadOnly(True)
        self.text.setFrameStyle(0)
        self.text.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.text.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.text.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.text.setStyleSheet("background: transparent; border: none;")
        self.text.setMouseTracking(True)

        # 右下角按钮条
        self.button_bar = QWidget(self)
        self.button_bar.setMouseTracking(True)
        bar_layout = QHBoxLayout(self.button_bar)
        bar_layout.setContentsMargins(0, 0, 0, 0)
        bar_layout.setSpacing(4)

        self.btn_font_dec = self._make_button("A-", tr("font_dec"), self._dec_font)
        self.btn_font_inc = self._make_button("A+", tr("font_inc"), self._inc_font)
        self.btn_alpha_dec = self._make_button("", tr("alpha_dec"), self._dec_alpha, icon="layers-minus")
        self.btn_alpha_inc = self._make_button("", tr("alpha_inc"), self._inc_alpha, icon="layers-plus")
        self.btn_background = self._make_button(
            "", "", self._toggle_background_mode, icon="subtitles")
        self.btn_display = self._make_button("O/T", "", self._cycle_display)
        self.btn_furigana = self._make_button("あ", "", self._toggle_furigana)
        self.btn_flow = self._make_button("", "", self._toggle_flow_direction,
                                          icon="arrow-up-from-line")
        self.btn_passthrough = self._make_button("", "", self._toggle_passthrough, icon="mouse-pointer-2")
        self.btn_restart = self._make_button("", tr("restart"), self._restart_recognition, icon="rotate-cw")
        self.btn_pause = self._make_button("", tr("pause"), self._toggle_pause, icon="pause")
        self.btn_close = self._make_button("", tr("close"), self.close, icon="x")
        self._all_buttons = (
            self.btn_font_dec, self.btn_font_inc,
            self.btn_alpha_dec, self.btn_alpha_inc,
            self.btn_background,
            self.btn_display, self.btn_furigana, self.btn_flow,
            self.btn_passthrough,
            self.btn_restart, self.btn_pause, self.btn_close,
        )
        for b in self._all_buttons:
            bar_layout.addWidget(b)
        # Create opacity effects for all other buttons
        self._other_buttons = (
            self.btn_font_dec, self.btn_font_inc,
            self.btn_alpha_dec, self.btn_alpha_inc,
            self.btn_background,
            self.btn_display, self.btn_furigana, self.btn_flow,
            self.btn_restart, self.btn_pause, self.btn_close
        )
        self._btn_opacity_effects = {}
        for btn in self._other_buttons:
            effect = QGraphicsOpacityEffect(btn)
            btn.setGraphicsEffect(effect)
            self._btn_opacity_effects[btn] = effect

        self._update_background_button()
        self._update_display_button()
        self._update_furigana_button()
        self.btn_furigana.setVisible(self._learning_pack_enabled)
        self._update_flow_button()
        self._update_passthrough_button()

        self.button_bar.adjustSize()
        self.button_bar.setVisible(False)

        self._usage_limit_paused = False
        self.btn_usage_limit_resume = QPushButton(tr("usage_limit_paused_badge"), self)
        self.btn_usage_limit_resume.setObjectName("usageLimitResumeBadge")
        self.btn_usage_limit_resume.setCursor(Qt.PointingHandCursor)
        self.btn_usage_limit_resume.setFocusPolicy(Qt.NoFocus)
        self.btn_usage_limit_resume.setStyleSheet(self._USAGE_LIMIT_BADGE_QSS)
        self.btn_usage_limit_resume.setToolTip(tr("resume"))
        self.btn_usage_limit_resume.installEventFilter(self.tooltip_filter)
        self.btn_usage_limit_resume.clicked.connect(self._resume_from_usage_limit)
        self.btn_usage_limit_resume.setVisible(False)
        self._reposition_usage_limit_badge()

        self._render()

    def _create_text_edit(self) -> SubtitleTextEdit:
        return SubtitleTextEdit(self)

    def showEvent(self, event):
        super().showEvent(event)
        self._apply_windows_no_activate_style()
        self._render()

    def _apply_windows_no_activate_style(self):
        """Keep clicks on the overlay from activating it on Windows fullscreen apps."""
        win_overlay_native.apply_no_activate_style(int(self.winId()), app_window=True)

    _BTN_QSS = (
        "QPushButton {"
        "  color: #f3f4f6;"
        "  background: rgba(128,128,128,0.30);"
        "  border: none; border-radius: 6px;"
        "  font-size: 13px; font-weight: 600;"
        "}"
        "QPushButton:hover { background: rgba(128,128,128,0.34); }"
        "QPushButton:pressed { background: rgba(128,128,128,0.48); }"
    )
    _BTN_QSS_ACTIVE = (
        "QPushButton {"
        "  color: #bfdbfe;"
        "  background: rgba(128,128,128,0.50);"
        "  border: none; border-radius: 6px;"
        "  font-size: 13px; font-weight: 600;"
        "}"
        "QPushButton:hover { background: rgba(128,128,128,0.62); }"
        "QPushButton:pressed { background: rgba(128,128,128,0.74); }"
    )
    _BTN_QSS_TEXT = (
        "QPushButton {"
        "  color: #f3f4f6;"
        "  background: rgba(96,96,96,0.40);"
        "  border: none; border-radius: 6px;"
        "  font-size: 13px; font-weight: 600;"
        "}"
        "QPushButton:hover { background: rgba(96,96,96,0.52); }"
        "QPushButton:pressed { background: rgba(96,96,96,0.64); }"
    )
    _BTN_QSS_TEXT_ACTIVE = (
        "QPushButton {"
        "  color: #bfdbfe;"
        "  background: rgba(96,96,96,0.58);"
        "  border: none; border-radius: 6px;"
        "  font-size: 13px; font-weight: 600;"
        "}"
        "QPushButton:hover { background: rgba(96,96,96,0.70); }"
        "QPushButton:pressed { background: rgba(96,96,96,0.80); }"
    )
    _USAGE_LIMIT_BADGE_QSS = (
        "QPushButton {"
        "  color: #fef3c7;"
        "  background: rgba(30, 41, 59, 0.88);"
        "  border: 1px solid rgba(251, 191, 36, 0.72);"
        "  border-radius: 12px;"
        "  padding: 4px 11px;"
        "  font-size: 12px;"
        "  font-weight: 600;"
        "}"
        "QPushButton:hover {"
        "  background: rgba(51, 65, 85, 0.94);"
        "  border-color: rgba(252, 211, 77, 0.95);"
        "}"
        "QPushButton:pressed {"
        "  background: rgba(71, 85, 105, 0.98);"
        "}"
    )

    def _button_style(self, active: bool = False) -> str:
        if self.background_mode == BACKGROUND_MODE_TEXT:
            return self._BTN_QSS_TEXT_ACTIVE if active else self._BTN_QSS_TEXT
        return self._BTN_QSS_ACTIVE if active else self._BTN_QSS

    def _refresh_button_styles(self) -> None:
        for button in self._all_buttons:
            active = (
                (button is self.btn_background
                 and self.background_mode == BACKGROUND_MODE_TEXT)
                or (button is self.btn_passthrough and self._passthrough)
                or (button is self.btn_furigana and self.furigana_enabled)
            )
            button.setStyleSheet(self._button_style(active))

    def _make_button(self, text, tip, slot, icon=None):
        b = VectorButton(text, tip, slot, icon, self.button_bar)
        b.setStyleSheet(self._button_style())
        b.installEventFilter(self.tooltip_filter)
        return b

    # ------------------------------------------------------------ geometry --
    def _restore_geometry(self):
        geo = self.settings.value("geometry")
        if geo is not None:
            try:
                self.restoreGeometry(geo)
                return
            except Exception:
                pass
        # 默认：屏幕底部居中
        screen = QApplication.primaryScreen().availableGeometry()
        w, h = 640, 200
        self.setGeometry(
            screen.left() + (screen.width() - w) // 2,
            screen.bottom() - h - 60,
            w, h,
        )

    def resizeEvent(self, event):
        super().resizeEvent(event)
        margin = 12
        self.text.setGeometry(
            margin, margin,
            max(0, self.width() - 2 * margin),
            max(0, self.height() - 2 * margin),
        )
        self._reposition_buttons()
        # 高度变了 -> 可见行数变了，实时重渲染（节流，避免连续缩放时狂刷）。
        # 用 getattr 兜底：构造期 _restore_geometry 的 setGeometry 也会触发本事件，
        # 此时节流定时器可能还没建好。
        timer = getattr(self, "_resize_render_timer", None)
        if timer is not None and not timer.isActive():
            timer.start()

    def _reposition_usage_limit_badge(self):
        badge = getattr(self, "btn_usage_limit_resume", None)
        if badge is None:
            return
        pad = 8
        max_w = max(80, self.width() - 2 * pad)
        badge.setMaximumWidth(max_w)
        badge.adjustSize()
        bw = min(badge.width(), max_w)
        bh = badge.height()
        if bw != badge.width():
            badge.resize(bw, bh)
        badge.move(max(pad, self.width() - bw - pad), pad)
        if badge.isVisible():
            badge.raise_()

    def _reposition_buttons(self):
        self.button_bar.adjustSize()
        bw = self.button_bar.width()
        bh = self.button_bar.height()
        pad = 8
        self.button_bar.move(self.width() - bw - pad, self.height() - bh - pad)
        self._reposition_usage_limit_badge()
        if self._passthrough and self._is_linux_xcb() and self._click_through_on:
            linux_overlay_native.set_click_through(
                int(self.winId()),
                True,
                interactive_rects=self._linux_passthrough_interactive_rects(),
            )

    # --------------------------------------------------------------- paint --
    def paintEvent(self, event):
        painter = QPainter(self)
        _paint_overlay_background(
            painter, self.rect(), self.bg_alpha, self.background_mode,
            show_outline=self._mouse_inside)

    # -------------------------------------------------- 鼠标拖动 / 缩放 ----
    def _edges_at(self, pos):
        r = self.rect()
        left = pos.x() <= RESIZE_MARGIN
        right = pos.x() >= r.width() - RESIZE_MARGIN
        top = pos.y() <= RESIZE_MARGIN
        bottom = pos.y() >= r.height() - RESIZE_MARGIN
        return left, top, right, bottom

    @staticmethod
    def _cursor_for_edges(edges):
        left, top, right, bottom = edges
        if (left and top) or (right and bottom):
            return Qt.SizeFDiagCursor
        if (right and top) or (left and bottom):
            return Qt.SizeBDiagCursor
        if left or right:
            return Qt.SizeHorCursor
        if top or bottom:
            return Qt.SizeVerCursor
        return Qt.ArrowCursor

    def mousePressEvent(self, event):
        if event.button() != Qt.LeftButton:
            return
        pos = event.position().toPoint()
        edges = self._edges_at(pos)
        if any(edges):
            self._resize_edges = edges
            self._resize_start_geo = self.geometry()
            self._resize_start_mouse = event.globalPosition().toPoint()
        else:
            self._drag_offset = (event.globalPosition().toPoint()
                                 - self.frameGeometry().topLeft())
        event.accept()

    def mouseMoveEvent(self, event):
        if self._resize_edges is not None:
            self._do_resize(event.globalPosition().toPoint())
            event.accept()
            return
        if self._drag_offset is not None:
            self.move(event.globalPosition().toPoint() - self._drag_offset)
            event.accept()
            return
        # 未按下：根据边缘更新光标
        self.setCursor(self._cursor_for_edges(self._edges_at(event.position().toPoint())))

    def mouseReleaseEvent(self, event):
        self._drag_offset = None
        if self._resize_edges is not None:
            self._resize_edges = None
            self._save_geometry()
        else:
            self._save_geometry()
        self.setCursor(Qt.ArrowCursor)

    def _do_resize(self, global_pos):
        left, top, right, bottom = self._resize_edges
        geo = QRect(self._resize_start_geo)
        delta = global_pos - self._resize_start_mouse
        if left:
            new_left = geo.left() + delta.x()
            geo.setLeft(min(new_left, geo.right() - MIN_W))
        if right:
            geo.setRight(max(geo.right() + delta.x(), geo.left() + MIN_W))
        if top:
            new_top = geo.top() + delta.y()
            geo.setTop(min(new_top, geo.bottom() - MIN_H))
        if bottom:
            geo.setBottom(max(geo.bottom() + delta.y(), geo.top() + MIN_H))
        self.setGeometry(geo)

    # ------------------------------------------------ 按钮显隐（悬停） ----
    def _update_button_visibility(self):
        pos = QCursor.pos()
        inside = self.geometry().contains(pos)
        if inside != self._mouse_inside:
            self._mouse_inside = inside
            self.update()
        # 按钮条：鼠标在窗口内才显示；Linux XWayland 穿透模式下保留穿透开关按钮可见以便随时点回。
        show_bar = inside or (self._passthrough and self._is_linux_xcb())
        if show_bar != self.button_bar.isVisible():
            self.button_bar.setVisible(show_bar)
            if show_bar:
                self._reposition_buttons()
                self.button_bar.raise_()
        # 穿透模式：Windows 靠全局光标坐标临时关闭穿透；Linux XCB 仅保留穿透按钮区域可点击
        if self._passthrough:
            if self._is_linux_xcb():
                self._set_click_through_state(True)
            else:
                badge = getattr(self, "btn_usage_limit_resume", None)
                over_buttons = (
                    (self.button_bar.isVisible()
                     and self._button_global_rect(self.btn_passthrough).contains(pos))
                    or (badge is not None and badge.isVisible()
                        and self._button_global_rect(badge).contains(pos))
                )
                self._set_click_through_state(not over_buttons)

    # ----------------------------------------------------------- 按钮动作 --
    def _inc_font(self):
        self.font_size = min(self.font_size + 2, 72)
        self.settings.setValue("font_size", self.font_size)
        self._render()

    def _dec_font(self):
        self.font_size = max(self.font_size - 2, 10)
        self.settings.setValue("font_size", self.font_size)
        self._render()

    def _step_alpha(self, direction: int):
        """在感知等距的不透明度挡位间移动（+1 更不透明 / -1 更透明）。"""
        # 先把当前值吸附到最接近的挡位，再朝目标方向走一挡。
        idx = min(range(len(ALPHA_LEVELS)),
                  key=lambda k: abs(ALPHA_LEVELS[k] - self.bg_alpha))
        idx = max(0, min(len(ALPHA_LEVELS) - 1, idx + direction))
        self.bg_alpha = ALPHA_LEVELS[idx]
        self.settings.setValue("bg_alpha", self.bg_alpha)
        self.update()
        self._render()

    def _inc_alpha(self):
        self._step_alpha(+1)

    def _dec_alpha(self):
        self._step_alpha(-1)

    def _update_background_button(self):
        text_only = self.background_mode == BACKGROUND_MODE_TEXT
        self.btn_background.setStyleSheet(self._button_style(text_only))
        self.btn_background.setToolTip(tr(
            "background_text" if text_only else "background_window"))

    def _toggle_background_mode(self):
        self.background_mode = (
            BACKGROUND_MODE_WINDOW
            if self.background_mode == BACKGROUND_MODE_TEXT
            else BACKGROUND_MODE_TEXT)
        self.settings.setValue("background_mode", self.background_mode)
        self._update_background_button()
        self._refresh_button_styles()
        self._last_html = None
        self.update()
        self._render()

    _DISPLAY_LABELS = {"both": "O/T", "original": "O", "translation": "T"}
    def _update_display_button(self):
        mode = self.display_mode if self.display_mode in self._DISPLAY_LABELS else "both"
        self.btn_display.setText(self._DISPLAY_LABELS[mode])
        self.btn_display.setToolTip(tr(f"display_{mode}"))

    def _cycle_display(self):
        order = ["both", "original", "translation"]
        idx = order.index(self.display_mode) if self.display_mode in order else 0
        self.display_mode = order[(idx + 1) % len(order)]
        self.settings.setValue("display_mode", self.display_mode)
        self._update_display_button()
        self._last_html = None   # 模式变了，强制重渲染
        self._render()

    def _update_furigana_button(self):
        self.btn_furigana.setStyleSheet(self._button_style(self.furigana_enabled))
        self.btn_furigana.setToolTip(_format_furigana_tooltip(
            self.furigana_enabled, getattr(self, "_learning_languages", None)))

    def set_learning_pack_enabled(self, enabled: bool):
        pack_enabled = bool(enabled)
        self._learning_pack_enabled = pack_enabled
        effective = pack_enabled and self._user_furigana_enabled
        self.btn_furigana.setVisible(pack_enabled)
        if self.furigana_enabled != effective:
            self.furigana_enabled = effective
            self.furigana.set_enabled(effective)
        self._update_furigana_button()
        self._reposition_buttons()
        self._last_html = None
        self._render()

    def set_learning_languages(self, languages) -> bool:
        if not isinstance(languages, dict):
            return False
        current = getattr(self, "_learning_languages", None)
        if not isinstance(current, dict):
            current = {"ja": True, "zh": True, "ko": True}
            self._learning_languages = current
        changed = False
        for code in ("ja", "zh", "ko"):
            if code in languages and isinstance(languages[code], bool):
                if current.get(code) != languages[code]:
                    current[code] = languages[code]
                    changed = True
        if changed:
            self._update_furigana_button()
            self._last_html = None
            self._render()
        return changed

    def _toggle_furigana(self):
        if not self._learning_pack_enabled:
            return
        self._user_furigana_enabled = not self._user_furigana_enabled
        self.settings.setValue("furigana_enabled", self._user_furigana_enabled)
        self.furigana_enabled = self._learning_pack_enabled and self._user_furigana_enabled
        # 与网页版 setEnabled 一致：关闭时清缓存并停止排队。
        self.furigana.set_enabled(self.furigana_enabled)
        self._update_furigana_button()
        # 不强制清 _last_html：开启时保留当前纯文本帧，等注音就绪后整帧切换，
        # 避免出现"无原文行→原文+注音"的中间态；关闭时 HTML 自然不同会重建。
        self._render()

    def _fetch_furigana(self, text, lang="ja"):
        """FuriganaService 的取词回调：POST /furigana，返回解析后的 JSON（或 None）。"""
        return self._post_json("/furigana", {"text": text, "lang": lang or "ja"})

    def _on_furigana_ready(self):
        """收到一批注音结果（或取词失败）：重渲染一次。

        不清 _last_html：让 _render 的 HTML 差异与阻塞判断自行决定——注音就绪则
        整帧切换，仍有其他行未就绪则继续保持上一帧。
        """
        self._render()

    def _update_flow_button(self):
        flowing_down = self.flow_direction == "down"
        self.btn_flow.setIconName(
            "arrow-down-to-line" if flowing_down else "arrow-up-from-line")
        self.btn_flow.setToolTip(tr("flow_down" if flowing_down else "flow_up"))

    def _toggle_flow_direction(self):
        self.flow_direction = "down" if self.flow_direction == "up" else "up"
        self.settings.setValue("flow_direction", self.flow_direction)
        self._update_flow_button()
        self._last_html = None
        self._render()

    # ----------------------------------------------------- 鼠标穿透模式 ----
    def _button_bar_global_rect(self) -> QRect:
        tl = self.button_bar.mapToGlobal(QPoint(0, 0))
        return QRect(tl, self.button_bar.size())

    def _button_global_rect(self, btn) -> QRect:
        """获取单个按钮的全局屏幕物理区域"""
        tl = btn.mapToGlobal(QPoint(0, 0))
        return QRect(tl, btn.size())

    @staticmethod
    def _is_linux_xcb() -> bool:
        return linux_overlay_native.IS_LINUX and QApplication.platformName() == "xcb"

    def _linux_passthrough_interactive_rects(self) -> list[tuple[int, int, int, int]]:
        """Return device-pixel rects for controls that stay clickable on XCB/XWayland."""
        dpr = max(1.0, float(self.devicePixelRatioF()))
        rects: list[tuple[int, int, int, int]] = []
        widgets = [self.btn_passthrough]
        badge = getattr(self, "btn_usage_limit_resume", None)
        if badge is not None and badge.isVisible():
            widgets.append(badge)
        for widget in widgets:
            tl = widget.mapTo(self, QPoint(0, 0))
            x = int(math.floor(tl.x() * dpr))
            y = int(math.floor(tl.y() * dpr))
            w = max(1, int(math.ceil(widget.width() * dpr)))
            h = max(1, int(math.ceil(widget.height() * dpr)))
            rects.append((x, y, w, h))
        return rects

    def _set_click_through_state(self, enabled: bool):
        """按需切换鼠标穿透，仅在状态变化时调用系统 API。"""
        if enabled == self._click_through_on:
            return
        self._click_through_on = enabled
        if win_overlay_native.IS_WINDOWS:
            win_overlay_native.set_click_through(int(self.winId()), enabled)
        elif self._is_linux_xcb():
            rects = self._linux_passthrough_interactive_rects() if enabled else None
            linux_overlay_native.set_click_through(int(self.winId()), enabled, interactive_rects=rects)

    def _toggle_passthrough(self):
        self._passthrough = not self._passthrough
        self._update_passthrough_button()
        if self._passthrough:
            # 进入：按当前鼠标位置立刻决定穿透/可点（通常鼠标在按钮上，先保持可点）。
            self._update_button_visibility()
        else:
            # 退出：确保恢复正常可点。
            self._set_click_through_state(False)

    def _update_passthrough_button(self):
        self.btn_passthrough.setStyleSheet(self._button_style(self._passthrough))
        self.btn_passthrough.setToolTip(tr("passthrough_on") if self._passthrough else tr("passthrough_off"))

        # In passthrough mode, hide (opacity 0) and disable other buttons, keeping their layout position
        if hasattr(self, "_btn_opacity_effects"):
            for btn in self._other_buttons:
                effect = self._btn_opacity_effects[btn]
                if self._passthrough:
                    effect.setOpacity(0.0)
                    btn.setEnabled(False)
                    btn.setAttribute(Qt.WA_TransparentForMouseEvents, True)
                else:
                    effect.setOpacity(1.0)
                    btn.setEnabled(True)
                    btn.setAttribute(Qt.WA_TransparentForMouseEvents, False)

    def _set_usage_limit_paused(self, paused: bool):
        flag = bool(paused)
        self._usage_limit_paused = flag
        badge = getattr(self, "btn_usage_limit_resume", None)
        if badge is None:
            return
        badge.setVisible(flag)
        if flag:
            self._reposition_usage_limit_badge()
            badge.raise_()
        if self._passthrough and self._is_linux_xcb() and self._click_through_on:
            linux_overlay_native.set_click_through(
                int(self.winId()),
                True,
                interactive_rects=self._linux_passthrough_interactive_rects(),
            )
        self.update()

    def _resume_from_usage_limit(self):
        self._set_usage_limit_paused(False)
        self.is_paused = False
        self.btn_pause.setIconName("pause")
        self.btn_pause.setToolTip(tr("pause"))
        threading.Thread(
            target=self._post, args=("/resume",), daemon=True
        ).start()

    def _toggle_pause(self):
        target = "/resume" if self.is_paused else "/pause"
        # 乐观更新；网络请求放后台线程避免卡 UI
        self.is_paused = not self.is_paused
        self._set_usage_limit_paused(False)
        self.btn_pause.setIconName("play" if self.is_paused else "pause")
        self.btn_pause.setToolTip(tr("resume") if self.is_paused else tr("pause"))
        threading.Thread(
            target=self._post, args=(target,), daemon=True
        ).start()

    def _restart_recognition(self):
        if self._restart_in_flight:
            return
        self._restart_in_flight = True
        self.btn_restart.setEnabled(False)
        self.btn_restart.setIconName(None)
        self.btn_restart.setText("...")
        self.btn_restart.setToolTip(tr("restarting"))
        threading.Thread(target=self._restart_worker, daemon=True).start()

    def _restart_worker(self):
        ok = self._post("/restart")
        self._restart_finished.emit(ok)

    def _retranslate_ui(self):
        self.btn_font_dec.setToolTip(tr("font_dec"))
        self.btn_font_inc.setToolTip(tr("font_inc"))
        self.btn_alpha_dec.setToolTip(tr("alpha_dec"))
        self.btn_alpha_inc.setToolTip(tr("alpha_inc"))
        self._update_background_button()
        self._update_display_button()
        self._update_furigana_button()
        self._update_flow_button()
        self._update_passthrough_button()
        self.btn_restart.setToolTip(tr("restarting") if self._restart_in_flight else tr("restart"))
        self.btn_pause.setToolTip(tr("resume") if self.is_paused else tr("pause"))
        self.btn_close.setToolTip(tr("close"))
        self.btn_usage_limit_resume.setText(tr("usage_limit_paused_badge"))
        self.btn_usage_limit_resume.setToolTip(tr("resume"))
        self._reposition_usage_limit_badge()

    def _on_restart_finished(self, ok: bool):
        self._restart_in_flight = False
        self.btn_restart.setEnabled(True)
        self.btn_restart.setText("")
        self.btn_restart.setIconName("rotate-cw")
        self.btn_restart.setToolTip(tr("restart") if ok else tr("restart_failed"))

    def _post(self, path, payload=None):
        try:
            data = b""
            headers = {}
            if payload is not None:
                data = json.dumps(payload).encode("utf-8")
                headers = {"Content-Type": "application/json"}
            req = urllib.request.Request(
                self.server_url + path, data=data, headers=headers, method="POST"
            )
            _local_http_opener.open(req, timeout=8).read()
            return True
        except Exception:
            return False

    def _post_json(self, path, payload=None):
        """POST 并返回解析后的 JSON 响应体；失败返回 None。"""
        try:
            data = b""
            headers = {}
            if payload is not None:
                data = json.dumps(payload).encode("utf-8")
                headers = {"Content-Type": "application/json"}
            req = urllib.request.Request(
                self.server_url + path, data=data, headers=headers, method="POST"
            )
            body = _local_http_opener.open(req, timeout=8).read()
            return json.loads(body.decode("utf-8"))
        except Exception:
            return None

    # --------------------------------------------------------------- WS ----
    _READING_CODE_TO_FEATURE = {
        "ja": "furigana_ja",
        "zh": "pinyin",
        "ko": "ko_roman",
    }

    def _init_ws(self):
        scheme = "wss" if self.server_url.startswith("https") else "ws"
        host = self.server_url.split("://", 1)[-1]
        ws_url = f"{scheme}://{host}/ws?client={self.WS_CLIENT}"
        self.bridge = WsBridge()
        self.bridge.status.connect(self._on_ws_status)
        self.bridge.message.connect(self._on_message)
        self.ws_client = WsClient(ws_url, self.bridge)
        self.ws_client.start()

    def _on_ws_status(self, connected: bool):
        if not connected:
            self._reported_reading_features.clear()

    def _report_reading_feature(self, code: str):
        feature = self._READING_CODE_TO_FEATURE.get(code)
        if not feature:
            return
        reported = getattr(self, "_reported_reading_features", None)
        if reported is None:
            reported = set()
            self._reported_reading_features = reported
        if feature in reported:
            return
        ws_client = getattr(self, "ws_client", None)
        if ws_client is not None and ws_client.send_json({"type": "feature_used", "feature": feature}):
            reported.add(feature)

    def _apply_speak_update_to_model(self, data: dict):
        revisions = getattr(self, "_speak_revisions", None)
        if revisions is None:
            revisions = {}
            self._speak_revisions = revisions
            self._speak_order_seq = 0
        uid = str(data.get("utterance_id") or "").strip()
        if not uid:
            self._speak_order_seq += 1
            uid = f"spk-{self._speak_order_seq}"
        next_rev = revisions.get(uid, 0) + 1
        revisions[uid] = next_rev
        if len(revisions) > 80:
            oldest = next(iter(revisions))
            revisions.pop(oldest, None)
        translation = str(data.get("translation") or "").strip()
        secondary = str(data.get("secondary_translation") or "").strip()
        combined_tr = f"{translation}\n{secondary}" if (translation and secondary) else (translation or secondary)
        segment = {
            "id": f"speak:{uid}",
            "revision": next_rev,
            "source": str(data.get("source") or ""),
            "source_language": str(data.get("source_language") or ""),
            "translation": combined_tr,
            "target_language": str(data.get("target_language") or ""),
            "is_final": bool(data.get("is_final")),
            "is_self": True,
            "requires_translation": bool(combined_tr),
        }
        self.model.apply_update({"local_segments": [segment]})
        self._render()

    def _on_message(self, raw: str):
        try:
            data = json.loads(raw)
        except Exception:
            return
        mtype = data.get("type")
        if mtype == "session_connected":
            reported = getattr(self, "_reported_reading_features", None)
            if reported is not None:
                reported.clear()
        elif mtype == "update":
            self.model.apply_update(data)
            self._render()
        elif mtype == "speak_update":
            self._apply_speak_update_to_model(data)
        elif mtype == "speak_config":
            cfg = data.get("config") if isinstance(data.get("config"), dict) else {}
            if "show_self_in_overlay" in cfg:
                enabled = bool(cfg.get("show_self_in_overlay"))
                if getattr(self.model, "show_self_segments", True) != enabled:
                    self.model.show_self_segments = enabled
                    self._last_html = None
                    self._render()
        elif mtype == "spec_translation_pending":
            source = (data.get("source") or "").strip()
            if source:
                self._spec_pending_by_source[source] = (data.get("target_lang") or "").strip()
                self._trim_refine_maps()
                self._render()
        elif mtype == "spec_translation":
            source = (data.get("source") or "").strip()
            translation = (data.get("translation") or "").strip()
            if source:
                self._spec_pending_by_source.pop(source, None)
                if translation:
                    self._spec_by_source[source] = (
                        translation, (data.get("target_lang") or "").strip())
                self._trim_refine_maps()
                self._render()
        elif mtype == "refine_result":
            self._apply_refine_result(data)
        elif mtype == "subtitle_realign":
            if self.model.realign_translations(data.get("updates")):
                self._last_html = None
                self._render()
        elif mtype == "subtitle_retract":
            sid = str(data.get("sentence_id") or "").strip()
            if sid:
                # A late refine/speculative translation must not revive the
                # retracted sentence or leak into the merged replacement.
                self._refined_by_sid.pop(sid, None)
                self._refined_lang_by_sid.pop(sid, None)
                if self.model.retract(sid):
                    self._last_html = None
                    self._render()
        elif mtype == "clear":
            preserve = bool(data.get("preserve_existing"))
            self.model.clear(preserve_existing=preserve)
            # 完整清空（重启且不保留）时，旧句子的译文覆盖已失效——丢弃以免占用内存；
            # 保留模式下句子及其 sentence_id 仍在，覆盖需一并保留。
            if not preserve:
                self._refined_by_sid.clear()
                self._refined_lang_by_sid.clear()
                self._spec_by_source.clear()
                self._spec_pending_by_source.clear()
                speak_orders = getattr(self, "_speak_orders", None)
                if isinstance(speak_orders, dict):
                    speak_orders.clear()
                speak_revisions = getattr(self, "_speak_revisions", None)
                if isinstance(speak_revisions, dict):
                    speak_revisions.clear()
                if hasattr(self, "_speak_order_seq"):
                    self._speak_order_seq = 0
                if hasattr(self, "_speak_order"):
                    self._speak_order = 0
            self._last_html = None
            self._render()
        elif mtype == "overlay_visibility":
            visible = bool(data.get("visible"))
            if visible:
                self.show()
            else:
                self.hide()
        elif mtype == "recognition_paused":
            self.is_paused = bool(data.get("paused"))
            self.btn_pause.setIconName("play" if self.is_paused else "pause")
            self.btn_pause.setToolTip(tr("resume") if self.is_paused else tr("pause"))
            self._set_usage_limit_paused(
                self.is_paused and data.get("reason") == "usage_limit"
            )
        elif mtype == "subtitle_font_preference":
            enabled = bool(data.get("use_bundled_cjk_fonts"))
            if self.use_bundled_cjk_fonts != enabled:
                self.use_bundled_cjk_fonts = enabled
                self._last_html = None
                self._render()
        elif mtype == "ui_language":
            set_ui_language(data.get("language"))
            self._retranslate_ui()
        elif mtype == "feature_packs":
            packs = data.get("packs") if isinstance(data.get("packs"), dict) else {}
            if "learning" in packs:
                self.set_learning_pack_enabled(bool(packs.get("learning")))
            if isinstance(data.get("learning_languages"), dict):
                self.set_learning_languages(data.get("learning_languages"))
        elif mtype == "learning_languages":
            self.set_learning_languages(data.get("languages"))

    def _apply_refine_result(self, data: dict):
        """应用一条 LLM 译文更新，按 sentence_id 覆盖对应句子的 STT 译文。

        no_change=True 表示 LLM 认为原译文已够好，保持不变；否则用 refined_translation
        覆盖。准确模式下 STT 无内置译文，这里的覆盖即该句唯一的译文来源。
        """
        source = (data.get("source") or "").strip()
        pending_removed = bool(source and self._spec_pending_by_source.pop(source, None) is not None)
        sid = data.get("sentence_id")
        if not sid:
            if pending_removed:
                self._render()
            return
        sid = str(sid)
        if data.get("no_change"):
            if pending_removed:
                self._render()
            return
        refined = (data.get("refined_translation") or "").strip()
        if not refined:
            if pending_removed:
                self._render()
            return
        self._refined_by_sid[sid] = refined
        target_lang = (data.get("target_lang") or "").strip()
        if target_lang:
            self._refined_lang_by_sid[sid] = target_lang
        self._trim_refine_maps()
        # 覆盖变化必然改变 HTML；清掉缓存强制重渲染。
        self._last_html = None
        self._render()

    def _trim_refine_maps(self, cap: int = 200):
        for m in (self._refined_by_sid, self._refined_lang_by_sid,
                  self._spec_by_source, self._spec_pending_by_source):
            while len(m) > cap:
                m.pop(next(iter(m)))  # dict 保序：淘汰最旧的一条

    @staticmethod
    def _sentence_sid(sentence: dict):
        for key in ("translation", "original"):
            for tk in sentence.get(key) or []:
                sid = tk.get("llm_sentence_id")
                if sid:
                    return str(sid)
        return None

    def _sentence_translation_override(self, sentence: dict):
        """若该句有 LLM 译文更新，返回 (text, lang)，否则 None。"""
        sid = self._sentence_sid(sentence)
        if not sid:
            return None
        text = self._refined_by_sid.get(sid)
        if not text:
            return None
        # 改进 / 混合：沿用 STT 译文行的语言标签；准确模式无 STT 译文，退回 LLM 目标语言。
        lang = sentence.get("translation_lang") or self._refined_lang_by_sid.get(sid)
        return text, lang

    def _speculative_translation(self, sentence: dict):
        """Match the same non-final source text and sentence segments as the web UI."""
        source = "".join(tk.get("text") or "" for tk in sentence["original"]).strip()
        if not source:
            return None
        whole = self._spec_by_source.get(source)
        if whole:
            text, lang = whole
            return [{"text": text, "is_final": False}], lang

        pending_lang = self._spec_pending_by_source.get(source)
        lang = pending_lang or ""
        tokens = []
        for segment in sentence_segmentation.split_into_sentence_lines(source):
            if not sentence_segmentation.is_sentence_ending_punctuation(segment):
                continue
            hit = self._spec_by_source.get(segment)
            if hit:
                text, hit_lang = hit
                tokens.append({"text": text, "is_final": False})
                lang = lang or hit_lang
            elif pending_lang is not None or segment in self._spec_pending_by_source:
                tokens.append({"text": "\u00a0", "is_final": False})
                lang = lang or self._spec_pending_by_source.get(segment, "")
        if not tokens and pending_lang is not None:
            tokens.append({"text": "\u00a0", "is_final": False})
        return (tokens, lang) if tokens else None

    # ----------------------------------------------------------- 渲染 ------
    def _max_visible_lines(self) -> int:
        """根据文本区高度与字号估算大约能放下多少行字幕。"""
        line_px = self.font_size * 1.2 + 2          # line-height 120% + 2px 间距
        usable_h = max(1, self.text.height())
        return max(1, int(usable_h / line_px) + 1)

    def _trim_tokens(self, max_lines: int) -> None:
        """限制历史句子数量，避免 build_blocks / setHtml 随时间越跑越慢卡 CPU。"""
        cap = max(120, max_lines * 12)
        ft = self.model.final_tokens
        if len(ft) + len(self.model.local_segments) + len(self.model.speak_segments) > cap:
            self.model.trim_final_tokens_to_recent_sentences(max(20, max_lines * 4))

    def _render(self):
        max_lines = self._max_visible_lines()
        self._trim_tokens(max_lines)
        blocks = self.model.build_blocks()
        record_groups, blocked = self._build_line_groups(blocks)

        sb = self.text.verticalScrollBar()
        # 有日语行的注音仍在获取：保持上一帧，等注音就绪后（ready 信号）再刷新，
        # 避免"先纯文本后注音"的闪烁。首帧尚无内容时不阻塞，先把已就绪的内容画出来。
        if blocked and getattr(self, "_last_html", None) is not None:
            target = sb.minimum() if self.flow_direction == "down" else sb.maximum()
            if sb.value() != target:
                sb.setValue(target)
            return

        has_content = any(record_groups)
        self.text.setTextBackdrop(
            has_content and self.background_mode == BACKGROUND_MODE_TEXT,
            self.bg_alpha,
            max(5, round(self.font_size * 0.26)),
        )

        if not has_content:
            fs = self.font_size
            # 占位文案垂直居中：QTextEdit 默认顶对齐，按可用高度补一段上边距。
            # 为了让 first block margin 正常生效，我们 prepend 一个 1px 的 spacer block。
            line_h = fs * 1.2
            usable_h = max(0, self.text.height())
            top = max(0, int((usable_h - line_h) / 2) - 6)
            html = (
                f'<div style="font-size:1px; line-height:1px;">&nbsp;</div>'
                f'<div style="color:{PLACEHOLDER_COLOR}; font-size:{fs}px; '
                f'font-family:{_font_stack_for_lang("", self.use_bundled_cjk_fonts)}; '
                f'text-align:center; margin-top:{top}px;">等待字幕…</div>'
            )
        else:
            # 只渲染最近的完整句子组，避免把一句切成残缺 token；排好流向后再敲定行距。
            ordered_groups = self._select_recent_groups(
                record_groups, max_lines, newest_first=self.flow_direction == "down")
            records = [rec for group in ordered_groups for rec in group]
            html = self._render_records(records)

        # 内容没变就不重建文档（避免无谓重排导致的闪烁），但仍跟随流向端点。
        if html == getattr(self, "_last_html", None):
            target = sb.minimum() if self.flow_direction == "down" else sb.maximum()
            if sb.value() != target:
                sb.setValue(target)
            return
        self._last_html = html

        # 关掉重绘再替换内容，确保只在最终端点状态画一次，避免闪烁。
        self.text.setUpdatesEnabled(False)
        try:
            self.text.setHtml(html)
            # 根据独立的悬浮窗流向，把最新字幕固定在顶部或底部。
            if self.flow_direction == "down":
                self.text.moveCursor(QTextCursor.Start)
                sb.setValue(sb.minimum())
            else:
                self.text.moveCursor(QTextCursor.End)
                sb.setValue(sb.maximum())
        finally:
            self.text.setUpdatesEnabled(True)

    def _select_recent_groups(self, groups, max_lines: int, newest_first=False):
        """挑出最近若干个完整句组（不超过 max_lines 行），并按流向排好序返回。"""
        selected = []
        line_count = 0
        for group in reversed(groups):
            group_len = len(group)
            if selected and line_count + group_len > max_lines:
                break
            selected.insert(0, group)
            line_count += group_len
        return list(reversed(selected)) if newest_first else selected

    def _build_line_groups(self, blocks):
        """产出按显示句子分组的「行记录」列表（不含 HTML）。

        每条记录 = {kind, tokens/pairs, lang, base_mb}；同一句的原文/译文贴紧
        （pair_mb），句与句之间留白（sent_mb）。display_mode 控制只显示原文 /
        只显示译文 / 两者。真正的 HTML 与行距在 _render 里按渲染顺序敲定
        （见 _render_records），因为行距是渲染相邻行之间的关系，需在排好流向之后算。
        """
        pair_mb = 0                          # 同句原文↔译文：贴紧
        sent_mb = max(5, int(self.font_size * 0.45))  # 句与句之间：留白

        show_orig = self.display_mode in ("both", "original")
        show_trans = self.display_mode in ("both", "translation")

        groups = []          # list[list[record]]
        blocked = False
        for block in blocks:
            for sentence in block["sentences"]:
                recs = []
                orig = sentence["original"] if show_orig else []
                trans = sentence["translation"] if show_trans else []
                # LLM 译文更新优先于 STT 内置译文；准确模式下 trans 为空，靠它补出译文行。
                override = self._sentence_translation_override(sentence) if show_trans else None
                speculative = (self._speculative_translation(sentence)
                               if show_trans and not trans and override is None else None)
                has_trans = bool(trans) or override is not None or speculative is not None
                if orig:
                    base_mb = pair_mb if has_trans else sent_mb
                    lang = sentence["original_lang"]
                    pairs = self._furigana_pairs_for(orig, lang) if self.furigana_enabled else None
                    if pairs is _FURIGANA_PENDING:
                        # 注音未就绪：不渲染纯文本，标记阻塞，本帧交由 _render 丢弃。
                        blocked = True
                    elif pairs:
                        recs.append({"kind": "furigana", "pairs": pairs, "tokens": orig,
                                     "lang": lang, "base_mb": base_mb})
                    else:
                        recs.append({"kind": "plain", "tokens": orig,
                                     "lang": lang, "base_mb": base_mb})
                if override is not None:
                    text, lang = override
                    recs.append({"kind": "plain",
                                 "tokens": [{"text": text, "is_final": True}],
                                 "lang": lang, "base_mb": sent_mb})
                elif trans:
                    recs.append({"kind": "plain", "tokens": trans,
                                 "lang": sentence["translation_lang"], "base_mb": sent_mb})
                elif speculative is not None:
                    tokens, lang = speculative
                    recs.append({"kind": "plain", "tokens": tokens,
                                 "lang": lang, "base_mb": sent_mb})
                if recs:
                    groups.append(recs)
        return groups, blocked

    def _render_records(self, records):
        """把渲染顺序排好的行记录生成 HTML，并按相邻关系敲定行距。

        开注音时假名行比普通文字行高出一个「假名带」。为不额外顶宽行距，凡「下方
        相邻行是假名行」，就把本行下边距收窄为 furigana_gap，让假名带落进原本的行间
        空白里；非假名处的间距保持不变，与不开注音时视觉一致。（Qt 不认负 margin，
        只能缩小上一行的下边距来实现。）
        """
        fs = self.font_size
        tag_fs = max(9, int(fs * 0.55))
        # 假名行上方目标间距（上一行底 → 本行假名顶），刻意小于 sent_mb。
        furigana_gap = max(2, int(fs * 0.12))

        parts = []
        for i, rec in enumerate(records):
            nxt = records[i + 1] if i + 1 < len(records) else None
            mb = rec["base_mb"]
            if self.furigana_enabled and nxt is not None and nxt["kind"] == "furigana":
                mb = min(mb, furigana_gap)
            if rec["kind"] == "furigana":
                html = self._furigana_line_html(
                    rec["pairs"], rec["tokens"], rec["lang"], fs, mb, tag_fs)
            else:
                html = self._line_html(rec["tokens"], rec["lang"], fs, mb, tag_fs)
            if html:
                parts.append(html)
        return "".join(parts)

    def _furigana_pairs_for(self, tokens, lang):
        """判断原文行是否走发音注音渲染（ja/zh/ko），返回三态：

          * 注音对列表 [(表面形, 注音|None), ...] —— 已就绪且整行至少一处需注音；
          * None                —— 不适用（非支持语言/该语言开关关闭/空行/整行无需注音），走普通渲染；
          * _FURIGANA_PENDING   —— 注音仍在获取，本帧应阻塞（避免先纯文本后注音的闪烁）。
        """
        code = _learning_lang_code(lang)
        if not code:
            return None
        enabled_langs = getattr(self, "_learning_languages", None)
        if isinstance(enabled_langs, dict) and not enabled_langs.get(code, True):
            return None
        plain = "".join(tk.get("text") or "" for tk in tokens)
        if not plain.strip():
            return None
        pairs = self.furigana.get_pairs(plain, code)
        if pairs is None:
            # 未就绪：仍在取词就阻塞本帧；已放弃（无主窗口等）则回退纯文本。
            return _FURIGANA_PENDING if self.furigana.is_pending(plain, code) else None
        if not any(reading for _, reading in pairs):
            return None
        return pairs

    def _furigana_line_html(self, pairs, tokens, lang, fs, margin_bottom, tag_fs):
        """把已就绪的注音对列表渲染成一行注音 HTML。

        与网页版一致：整行 token 逐个画成「注音在上、正文在下」的内联图块；行内有
        非 final token 时整行按进行中着色。
        """
        raw_code = _learning_lang_code(lang)
        if raw_code:
            report_fn = getattr(self, "_report_reading_feature", None)
            if report_fn is not None:
                report_fn(raw_code)
        code = raw_code or "ja"
        non_final = any(not tk.get("is_final", True) for tk in tokens)
        imgs = []
        for surface, reading in pairs:
            spec = _encode_ruby_spec(
                fs, non_final, self.use_bundled_cjk_fonts, surface, reading, lang=code)
            imgs.append(f'<img src="{_RUBY_SCHEME}{spec}">')
        tag_html = ""
        if lang:
            # 与网页版假名行一致：语言标识行内基线对齐（不再垂直居中）。
            spec = f"{tag_fs}-{_html_escape(str(lang)).upper()}"
            tag_html = f'<img src="{_TAG_SCHEME}{spec}">'
        font_stack = _font_stack_for_lang(lang, self.use_bundled_cjk_fonts)
        style = (f"margin:0 0 {margin_bottom}px 0; line-height:110%; "
                 f"font-size:{fs}px; color:{FINAL_COLOR}; font-family:{font_stack};")
        # 图块之间插入零宽空格，保证 QTextEdit 能在 token 边界换行。
        content = f'{tag_html}{"&#8203;".join(imgs)}'
        return f'<div{_lang_attr(lang)} style="{style}">{content}</div>'

    def _line_html(self, tokens, lang, fs, margin_bottom, tag_fs):
        spans = []
        for tk in tokens:
            text = tk.get("text") or ""
            if not text:
                continue
            safe = _html_escape(text).replace("\n", "<br>")
            if tk.get("is_final", True):
                spans.append(safe)
            else:
                spans.append(f'<span style="color:{NONFINAL_COLOR};">{safe}</span>')
        if not spans:
            return ""
        tag_html = ""
        if lang:
            # 圆角矩形语言标识：交给 SubtitleTextEdit.loadResource 画成内联图片。
            spec = f"{tag_fs}-{_html_escape(str(lang)).upper()}"
            tag_html = f'<img src="{_TAG_SCHEME}{spec}" style="vertical-align:middle;">'
        font_stack = _font_stack_for_lang(lang, self.use_bundled_cjk_fonts)
        style = (f"margin:0 0 {margin_bottom}px 0; line-height:110%; "
                 f"font-size:{fs}px; color:{FINAL_COLOR}; font-family:{font_stack};")
        content = f'{tag_html}{"".join(spans)}'
        return f'<div{_lang_attr(lang)} style="{style}">{content}</div>'

    # ------------------------------------------------------------- 关闭 ----
    def _save_geometry(self):
        self.settings.setValue("geometry", self.saveGeometry())

    def _notify_closed_to_server(self):
        self._post("/overlay", {"action": "close"})

    def closeEvent(self, event):
        self._save_geometry()
        event.ignore()
        self.hide()
        threading.Thread(target=self._notify_closed_to_server, daemon=True).start()


class SpeakOverlayWindow(OverlayWindow):
    """独立显示自己说话字幕的桌面悬浮窗（与听别人说话的悬浮窗分离）。"""

    SETTINGS_NAME = "SpeakOverlay"
    WS_CLIENT = "speak_overlay"
    DEFAULT_FONT_SIZE = 18

    def __init__(self, server_url: str):
        self._speak_order = 0
        self._speak_orders: dict[str, int] = {}
        super().__init__(server_url)
        # 首次打开时使用更紧凑的默认尺寸，适合放在角落做发言确认
        if not self.settings.value("geometry"):
            self.resize(440, 150)

    def _on_message(self, raw: str):
        try:
            data = json.loads(raw)
        except Exception:
            return
        mtype = data.get("type")
        if mtype in (
            "update",
            "spec_translation_pending",
            "spec_translation",
            "refine_result",
            "subtitle_retract",
            "overlay_visibility",
        ):
            return
        if mtype == "speak_overlay_visibility":
            if bool(data.get("visible")):
                self.show()
            else:
                self.hide()
            return
        if mtype == "speak_update":
            self._apply_speak_update(data)
            return
        super()._on_message(raw)

    def _apply_speak_update(self, data: dict):
        revisions = getattr(self, "_speak_revisions", None)
        if revisions is None:
            revisions = {}
            self._speak_revisions = revisions
        uid = str(data.get("utterance_id") or "").strip()
        if not uid:
            self._speak_order += 1
            uid = f"spk-{self._speak_order}"
        next_rev = revisions.get(uid, 0) + 1
        revisions[uid] = next_rev
        if len(revisions) > 80:
            oldest = next(iter(revisions))
            revisions.pop(oldest, None)
        translation = str(data.get("translation") or "").strip()
        secondary = str(data.get("secondary_translation") or "").strip()
        combined_tr = f"{translation}\n{secondary}" if (translation and secondary) else (translation or secondary)
        segment = {
            "id": uid,
            "revision": next_rev,
            "source": str(data.get("source") or "").strip(),
            "source_language": str(data.get("source_language") or "").strip(),
            "translation": combined_tr,
            "target_language": str(data.get("target_language") or "").strip(),
            "is_final": bool(data.get("is_final")),
            "is_self": True,
            "requires_translation": bool(combined_tr),
        }
        self.model.apply_update({"type": "update", "local_segments": [segment]})
        self._render()

    def _notify_closed_to_server(self):
        self._post("/speak-overlay", {"action": "close"})


def _configure_qt_platform():
    """Prefer XCB on Linux when DISPLAY is available.

    Native Qt Wayland ignores setGeometry()/move() and lacks global pointer
    tracking for the frameless overlay, while XWayland (xcb) supports them.
    """
    if (
        sys.platform.startswith("linux")
        and "QT_QPA_PLATFORM" not in os.environ
        and os.environ.get("DISPLAY")
    ):
        os.environ["QT_QPA_PLATFORM"] = "xcb"


def main(argv=None):
    parser = argparse.ArgumentParser(description="Realtime subtitle native overlay")
    parser.add_argument("--url", required=True, help="服务器地址，如 http://127.0.0.1:8000")
    parser.add_argument("--hidden", action="store_true", help="Start the window hidden")
    parser.add_argument("--channel", choices=("listen", "speak"), default="listen",
                        help="Subtitle channel: listen (others) or speak (self)")
    parser.add_argument("--parent-pid", type=int, default=None,
                        help="PID of the main app; the overlay quits when it exits")
    args, _ = parser.parse_known_args(argv if argv is not None else sys.argv[1:])

    _configure_qt_platform()
    app = QApplication.instance() or QApplication(sys.argv)
    install_parent_watchdog(app, args.parent_pid)
    load_bundled_fonts()
    app.setStyle(InstantToolTipStyle(app.style()))
    app.setQuitOnLastWindowClosed(False)
    win = SpeakOverlayWindow(args.url) if args.channel == "speak" else OverlayWindow(args.url)
    if not args.hidden:
        win.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
