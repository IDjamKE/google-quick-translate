"""
Google 划词翻译脚本 — 基于 SnapTranslate 精简版

功能：
  - 系统托盘常驻，右键菜单可启用/禁用/退出
  - 全局热键 Ctrl+L 触发划词翻译
  - Google GTX 免费接口翻译（无需 API Key）
  - MyMemory 作为备用引擎（国内可直连，无需代理）
  - 支持代理设置（环境变量 HTTPS_PROXY 或配置文件）
  - 悬浮窗在鼠标附近显示翻译结果，2.5 秒后自动消失

用法：
  python google_quick_translate.py

  使用代理：
  set HTTPS_PROXY=http://127.0.0.1:7890
  python google_quick_translate.py

依赖：
  pip install pyperclip requests keyboard pystray Pillow
"""

import ctypes
import json
import os
import re
import sys
import threading
import time
import tkinter as tk
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import quote

import pyperclip
import requests

# ──────────────────────────── 常量 ────────────────────────────

TRANSLATE_RETRIES = 2
TRANSLATE_TIMEOUT = (3, 10)          # (连接超时, 读取超时) — 并行竞速下可更短
COPY_DELAY_SEC = 0.06
CLIPBOARD_STABLE_WAIT = 0.03
MAX_TEXT_LENGTH = 1000
MYMEMORY_QUERY_LIMIT = 499             # MyMemory API 单次查询最大字符数
FLOATING_AUTO_HIDE_MS = 2500         # 悬浮窗自动隐藏时间

# LRU 翻译缓存：避免重复请求同一文本
_TRANS_CACHE: OrderedDict[tuple[str, str], str] = OrderedDict()
_TRANS_CACHE_MAX = 512

HTTP_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) GoogleQuickTranslate/1.0",
}

# 配置文件 — PyInstaller 打包后 __file__ 指向临时目录，需用 sys.executable 定位 exe 所在目录
_APP_DIR = os.path.dirname(sys.executable) if getattr(sys, "frozen", False) else os.path.dirname(os.path.abspath(__file__))
CONFIG_FILE = os.path.join(_APP_DIR, "quick_translate_config.json")
DEFAULT_CONFIG = {
    "proxy": "",                      # 代理地址，如 "http://127.0.0.1:7890"
    "target_lang": "zh-CN",           # 目标语言
    "hotkey": "ctrl+l",               # 触发热键
    "auto_hide_ms": 2500,             # 悬浮窗自动隐藏毫秒
}


def _load_config() -> dict:
    """加载配置文件，不存在则返回默认值。"""
    if os.path.exists(CONFIG_FILE):
        try:
            with open(CONFIG_FILE, encoding="utf-8") as f:
                cfg = json.load(f)
            # 合并默认值（补全新增字段）
            for k, v in DEFAULT_CONFIG.items():
                cfg.setdefault(k, v)
            return cfg
        except Exception:
            pass
    return dict(DEFAULT_CONFIG)


def _save_config(cfg: dict) -> None:
    """保存配置文件。"""
    try:
        with open(CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2, ensure_ascii=False)
    except Exception:
        pass


def _get_proxies() -> dict[str, str] | None:
    """获取代理设置，优先级：配置文件 > 环境变量。"""
    cfg = _load_config()
    proxy = cfg.get("proxy", "").strip()
    if not proxy:
        proxy = os.environ.get("HTTPS_PROXY", "") or os.environ.get("https_proxy", "")
    if proxy:
        return {"http": proxy, "https": proxy}
    return None


# ──────────────────────────── 翻译缓存 ────────────────────────────


def _cache_get(text: str, target_lang: str) -> str | None:
    key = (text, target_lang)
    if key in _TRANS_CACHE:
        _TRANS_CACHE.move_to_end(key)
        return _TRANS_CACHE[key]
    return None


def _cache_put(text: str, target_lang: str, result: str) -> None:
    if not result:
        return
    key = (text, target_lang)
    _TRANS_CACHE[key] = result
    _TRANS_CACHE.move_to_end(key)
    while len(_TRANS_CACHE) > _TRANS_CACHE_MAX:
        _TRANS_CACHE.popitem(last=False)


# ──────────────────────────── 翻译引擎 ────────────────────────────


def _translate_google_gtx(text: str, target_lang: str = "zh-CN") -> str | None:
    """Google 公开 gtx 接口翻译，无需 API Key。"""
    proxies = _get_proxies()
    encoded = quote(text)
    url = (
        "https://translate.googleapis.com/translate_a/single"
        f"?client=gtx&sl=auto&tl={target_lang}&dt=t&q={encoded}"
    )
    for attempt in range(TRANSLATE_RETRIES):
        try:
            resp = requests.get(
                url, timeout=TRANSLATE_TIMEOUT, headers=HTTP_HEADERS, proxies=proxies,
            )
            resp.raise_for_status()
            data = json.loads(resp.text)
            translated = "".join(part[0] for part in data[0] if part and part[0])
            return translated.strip() or None
        except (requests.exceptions.Timeout, requests.exceptions.ConnectionError):
            if attempt + 1 < TRANSLATE_RETRIES:
                time.sleep(0.5 * (attempt + 1))
                continue
            return None
        except (json.JSONDecodeError, KeyError, IndexError, ValueError, requests.exceptions.HTTPError):
            return None


def _translate_google_clients5(text: str, target_lang: str = "zh-CN") -> str | None:
    """Google clients5 接口（Chrome 字典扩展入口），与 gtx 不同主机。"""
    proxies = _get_proxies()
    encoded = quote(text, safe="")
    url = (
        "https://clients5.google.com/translate_a/t"
        f"?client=dict-chrome-ex&sl=auto&tl={target_lang}&q={encoded}"
    )
    for attempt in range(TRANSLATE_RETRIES):
        try:
            resp = requests.get(
                url, timeout=TRANSLATE_TIMEOUT, headers=HTTP_HEADERS, proxies=proxies,
            )
            resp.raise_for_status()
            data = json.loads(resp.text)
            # 解析 [[译文, 源语言], ...] 格式
            parts: list[str] = []
            if isinstance(data, list):
                for row in data:
                    if isinstance(row, (list, tuple)) and row and isinstance(row[0], str):
                        parts.append(row[0])
                    elif isinstance(row, str):
                        parts.append(row)
            out = "".join(parts).strip()
            return out or None
        except (requests.exceptions.Timeout, requests.exceptions.ConnectionError):
            if attempt + 1 < TRANSLATE_RETRIES:
                time.sleep(0.5 * (attempt + 1))
                continue
            return None
        except (json.JSONDecodeError, KeyError, IndexError, ValueError, requests.exceptions.HTTPError):
            return None


def _translate_mymemory(text: str, target_lang: str = "zh-CN") -> str | None:
    """MyMemory 免费接口翻译（国内可直连，无需代理）。单次查询限 499 字符。"""
    # MyMemory QUERY LENGTH LIMIT: 500 chars
    if len(text) > MYMEMORY_QUERY_LIMIT:
        text = text[:MYMEMORY_QUERY_LIMIT]
    """MyMemory 免费接口翻译（国内可直连，无需代理）。"""
    src = "en" if re.search(r"[A-Za-z]", text) else "autodetect"
    langpair = f"{src}|{target_lang}"

    for attempt in range(TRANSLATE_RETRIES):
        try:
            resp = requests.get(
                "https://api.mymemory.translated.net/get",
                params={"q": text, "langpair": langpair},
                timeout=TRANSLATE_TIMEOUT,
                headers=HTTP_HEADERS,
            )
            resp.raise_for_status()
            data = resp.json()
            block = data.get("responseData") or {}
            out = (block.get("translatedText") or "").strip()
            if not out:
                continue
            upper = out.upper()
            if "MYMEMORY WARNING" in upper or ("QUOTA" in upper and "EXCEED" in upper):
                return None
            if "QUERY LENGTH LIMIT" in upper:
                return None
            return out
        except (requests.exceptions.Timeout, requests.exceptions.ConnectionError):
            if attempt + 1 < TRANSLATE_RETRIES:
                time.sleep(0.5 * (attempt + 1))
                continue
            return None
        except (requests.exceptions.HTTPError, json.JSONDecodeError, KeyError, ValueError):
            return None
    return None


def translate(text: str, target_lang: str = "zh-CN") -> tuple[str, str]:
    """并行竞速翻译：Google GTX + Google Clients5 + MyMemory 同时请求，谁先返回用谁。

    Returns:
        (翻译结果, 引擎标签) 例如 ("你好", "Google")
    """
    # 查缓存
    cached = _cache_get(text, target_lang)
    if cached:
        return cached, "缓存"

    # 并行竞速
    executor = ThreadPoolExecutor(max_workers=3)
    future_label: dict[object, str] = {}

    fg = executor.submit(_translate_google_gtx, text, target_lang)
    future_label[fg] = "Google"
    fc = executor.submit(_translate_google_clients5, text, target_lang)
    future_label[fc] = "Google(C5)"
    fm = executor.submit(_translate_mymemory, text, target_lang)
    future_label[fm] = "MyMemory"

    try:
        for fut in as_completed(future_label, timeout=8):
            try:
                out = fut.result()
            except Exception:
                continue
            if out:
                label = future_label[fut]
                _cache_put(text, target_lang, out)
                # 取消剩余请求
                executor.shutdown(wait=False, cancel_futures=True)
                return out, label
    except Exception:
        pass

    executor.shutdown(wait=False, cancel_futures=True)
    return "(翻译失败)", ""


# ──────────────────────────── 划词获取 ────────────────────────────


def copy_selected_text() -> str:
    """模拟 Ctrl+C 复制当前选中文本，返回剪贴板内容。

    原理：保存当前剪贴板 → 发送 Ctrl+C 按键 → 等待剪贴板更新 → 返回新内容。
    """
    user32 = ctypes.windll.user32

    # 保存当前剪贴板
    try:
        before = pyperclip.paste()
    except Exception:
        before = ""

    # 模拟 Ctrl+C
    user32.keybd_event(0x11, 0, 0, 0)   # Ctrl down
    user32.keybd_event(0x43, 0, 0, 0)   # C down
    user32.keybd_event(0x43, 0, 2, 0)   # C up
    user32.keybd_event(0x11, 0, 2, 0)   # Ctrl up

    time.sleep(COPY_DELAY_SEC)

    # 读取新剪贴板
    try:
        copied = pyperclip.paste()
    except Exception:
        copied = ""

    # 某些应用复制响应慢，短暂轮询
    if copied == before:
        for _ in range(8):
            time.sleep(CLIPBOARD_STABLE_WAIT)
            try:
                copied = pyperclip.paste()
            except Exception:
                copied = ""
            if copied != before:
                break

    return copied.strip()


# ──────────────────────────── 悬浮窗 ────────────────────────────


class FloatingResult:
    """鼠标附近弹出的翻译结果悬浮窗，带复制按钮。"""

    # 颜色方案
    BG = "#1e293b"
    BG_BTN = "#334155"
    BG_BTN_HOVER = "#475569"
    FG_ORIG = "#94a3b8"
    FG_TRANS = "#f1f5f9"
    FG_ENGINE = "#60a5fa"
    FG_SEP = "#475569"
    FG_BTN = "#e2e8f0"

    def __init__(self, auto_hide_ms: int = FLOATING_AUTO_HIDE_MS) -> None:
        self._root: tk.Tk | None = None
        self._window: tk.Toplevel | None = None
        self._after_id: str | None = None
        self._auto_hide_ms = auto_hide_ms
        self._last_translated = ""

    def _ensure_root(self) -> tk.Tk:
        """确保有一个隐藏的 Tk root（Tkinter 需要）。"""
        if self._root is None:
            self._root = tk.Tk()
            self._root.withdraw()
        return self._root

    def show(self, original: str, translated: str, engine: str = "") -> None:
        """在鼠标附近显示翻译结果悬浮窗，自动适应内容大小。"""
        root = self._ensure_root()
        self._last_translated = translated

        # 关闭旧窗口
        self._close_window()

        # 获取鼠标位置
        try:
            mx = root.winfo_pointerx() + 15
            my = root.winfo_pointery() + 15
        except Exception:
            mx, my = 100, 100

        screen_w = root.winfo_screenwidth()
        screen_h = root.winfo_screenheight()

        # 最大宽度：屏幕 45% 且不超过 480px；最小宽度 180px
        max_w = min(int(screen_w * 0.45), 480)
        min_w = 180

        self._window = tk.Toplevel(root)
        self._window.overrideredirect(True)
        self._window.attributes("-topmost", True)
        try:
            self._window.attributes("-alpha", 0.94)
        except Exception:
            pass

        # ── 内容容器 ──
        frame = tk.Frame(self._window, bg=self.BG, padx=12, pady=8)
        frame.pack(fill="both", expand=True)

        # 用 max_w 作为初始 wraplength，后续根据实际宽度修正
        wrap = max_w - 24

        # 原文
        lbl_orig = tk.Label(
            frame, text=original, fg=self.FG_ORIG, bg=self.BG,
            font=("Microsoft YaHei UI", 9), wraplength=wrap, justify="left",
            anchor="w",
        )
        lbl_orig.pack(fill="x")

        # 分隔线
        tk.Frame(frame, bg=self.FG_SEP, height=1).pack(fill="x", pady=(4, 4))

        # 译文
        lbl_trans = tk.Label(
            frame, text=translated, fg=self.FG_TRANS, bg=self.BG,
            font=("Microsoft YaHei UI", 12, "bold"), wraplength=wrap, justify="left",
            anchor="w",
        )
        lbl_trans.pack(fill="x")

        # ── 底部栏：引擎标签 + 复制按钮 ──
        bottom = tk.Frame(frame, bg=self.BG)
        bottom.pack(fill="x", pady=(6, 0))

        if engine:
            lbl_engine = tk.Label(
                bottom, text=f"via {engine}", fg=self.FG_ENGINE, bg=self.BG,
                font=("Microsoft YaHei UI", 8),
            )
            lbl_engine.pack(side="left")

        # 复制按钮
        btn_copy = tk.Label(
            bottom, text=" 📋 复制 ", fg=self.FG_BTN, bg=self.BG_BTN,
            font=("Microsoft YaHei UI", 9), cursor="hand2", padx=4, pady=1,
        )
        btn_copy.pack(side="right")

        def _on_copy(_evt=None) -> None:
            try:
                pyperclip.copy(self._last_translated)
            except Exception:
                pass
            btn_copy.config(text=" ✓ 已复制 ", bg="#166534")

        def _on_copy_enter(_evt) -> None:
            btn_copy.config(bg=self.BG_BTN_HOVER)

        def _on_copy_leave(_evt) -> None:
            btn_copy.config(bg=self.BG_BTN)

        def _on_copy_click(evt) -> str:
            """复制按钮点击：执行复制并阻止事件冒泡（不触发窗口关闭）。"""
            _on_copy()
            return "break"        # 阻止事件传播到父窗口的 <Button-1> 关闭绑定

        btn_copy.bind("<Button-1>", _on_copy_click)
        btn_copy.bind("<Enter>", _on_copy_enter)
        btn_copy.bind("<Leave>", _on_copy_leave)

        # ── 自适应尺寸 ──
        # 第1轮：用 max_w 的 wraplength 渲染，获取自然尺寸
        self._window.update_idletasks()
        self._window.update()

        # 计算内容实际需要的宽度（取原文/译文/按钮栏的最大宽度）
        content_w = max(
            lbl_orig.winfo_reqwidth(),
            lbl_trans.winfo_reqwidth(),
            bottom.winfo_reqwidth(),
        ) + 24  # frame padx 左右各12

        # 宽度约束在 [min_w, max_w] 之间
        win_w = max(min_w, min(content_w, max_w))

        # 第2轮：用最终宽度重新计算 wraplength 和布局
        final_wrap = win_w - 24
        lbl_orig.config(wraplength=final_wrap)
        lbl_trans.config(wraplength=final_wrap)
        self._window.update_idletasks()
        self._window.update()

        win_h = self._window.winfo_reqheight()

        # 位置：确保不超出屏幕
        x, y = mx, my
        if x + win_w > screen_w - 10:
            x = screen_w - win_w - 10
        if y + win_h > screen_h - 10:
            y = screen_h - win_h - 10
        x, y = max(5, x), max(5, y)

        # 只设位置，不设宽高——让 Tkinter 用自然布局尺寸
        self._window.geometry(f"+{x}+{y}")

        # 点击窗口任意位置关闭（复制按钮单独处理，不触发关闭）
        self._window.bind("<Button-1>", lambda e: self._close_window())
        for widget in (frame, lbl_orig, lbl_trans, bottom):
            widget.bind("<Button-1>", lambda e: self._close_window())
        if engine:
            lbl_engine.bind("<Button-1>", lambda e: self._close_window())

    def _close_window(self) -> None:
        if self._after_id is not None and self._window is not None:
            try:
                self._window.after_cancel(self._after_id)
            except Exception:
                pass
            self._after_id = None
        if self._window is not None:
            try:
                self._window.destroy()
            except Exception:
                pass
            self._window = None

    def run_mainloop(self) -> None:
        """启动 Tkinter 主循环（在独立线程中调用）。"""
        root = self._ensure_root()
        root.mainloop()


# ──────────────────────────── 主应用 ────────────────────────────


class QuickTranslateApp:
    """Google 划词翻译主应用：系统托盘 + 热键 + 悬浮窗。"""

    def __init__(self) -> None:
        self.enabled = True
        self.cfg = _load_config()
        # 首次运行时自动创建配置文件，方便用户修改
        if not os.path.exists(CONFIG_FILE):
            _save_config(self.cfg)
        auto_hide = self.cfg.get("auto_hide_ms", FLOATING_AUTO_HIDE_MS)
        self.floating = FloatingResult(auto_hide_ms=auto_hide)
        self._icon = None
        self._hotkey_str = self.cfg.get("hotkey", "ctrl+l")

    # ── 翻译流程 ──

    def _do_translate(self) -> None:
        """热键回调：获取选中文本 → 翻译 → 显示悬浮窗。"""
        if not self.enabled:
            return
        threading.Thread(target=self._translate_job, daemon=True).start()

    def _translate_job(self) -> None:
        """后台翻译任务。"""
        # 获取选中文本
        text = copy_selected_text()
        if not text:
            return

        # 截断过长文本
        if len(text) > MAX_TEXT_LENGTH:
            text = text[:MAX_TEXT_LENGTH] + "..."

        # 翻译
        target_lang = self.cfg.get("target_lang", "zh-CN")
        try:
            result, engine = translate(text, target_lang)
        except Exception as exc:
            result, engine = f"(翻译异常: {exc})", ""

        # 显示悬浮窗（通过 Tkinter after 回调到主线程）
        root = self.floating._root
        if root is not None:
            try:
                root.after(0, lambda: self.floating.show(text, result, engine))
            except Exception:
                self.floating.show(text, result, engine)
        else:
            self.floating.show(text, result, engine)

    # ── 配置热重载 ──

    def _reload_config(self) -> None:
        """重新加载配置文件并更新热键。"""
        import keyboard

        # 移除旧热键
        try:
            keyboard.remove_hotkey(self._hotkey_str)
        except Exception:
            pass

        # 重新加载配置
        self.cfg = _load_config()
        self._hotkey_str = self.cfg.get("hotkey", "ctrl+l")
        auto_hide = self.cfg.get("auto_hide_ms", FLOATING_AUTO_HIDE_MS)
        self.floating._auto_hide_ms = auto_hide

        # 注册新热键
        keyboard.add_hotkey(self._hotkey_str, self._do_translate, suppress=False)

    # ── 系统托盘 ──

    def _create_tray_icon(self) -> None:
        """创建系统托盘图标和菜单。"""
        import pystray
        from PIL import Image, ImageDraw

        def _make_icon(color: str) -> Image.Image:
            img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
            draw = ImageDraw.Draw(img)
            draw.rounded_rectangle([4, 4, 60, 60], radius=12, fill=color)
            draw.text((18, 8), "G", fill="white")
            return img

        icon_enabled = _make_icon("#2563eb")   # 蓝色 = 启用
        icon_disabled = _make_icon("#6b7280")  # 灰色 = 禁用

        def _on_toggle(icon: pystray.Icon, item: pystray.MenuItem) -> None:
            self.enabled = not self.enabled
            icon.icon = icon_enabled if self.enabled else icon_disabled
            icon.title = "Google 划词翻译 - 已启用" if self.enabled else "Google 划词翻译 - 已禁用"

        def _on_reload(icon: pystray.Icon, item: pystray.MenuItem) -> None:
            self._reload_config()

        def _on_exit(icon: pystray.Icon, item: pystray.MenuItem) -> None:
            icon.stop()

        menu = pystray.Menu(
            pystray.MenuItem(
                lambda icon: "✓ 已启用" if self.enabled else "  已禁用",
                _on_toggle,
            ),
            pystray.MenuItem(
                lambda icon: f"热键: {self._hotkey_str.upper()}",
                None,           # 仅显示，不可点击
                enabled=False,
            ),
            pystray.MenuItem("重载配置", _on_reload),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("退出", _on_exit),
        )

        self._icon = pystray.Icon(
            "google_translate",
            icon_enabled,
            "Google 划词翻译 - 已启用",
            menu,
        )

    # ── 热键注册 ──

    def _register_hotkey(self) -> None:
        """注册全局热键。"""
        import keyboard

        keyboard.add_hotkey(self._hotkey_str, self._do_translate, suppress=False)

    # ── 启动 ──

    def run(self) -> None:
        """启动应用：Tkinter 线程 + 热键 + 系统托盘。"""
        # 1. 启动 Tkinter 主循环（悬浮窗需要）
        tk_thread = threading.Thread(
            target=self.floating.run_mainloop, daemon=True
        )
        tk_thread.start()

        # 2. 注册全局热键
        self._register_hotkey()

        # 3. 创建并运行系统托盘（阻塞主线程）
        self._create_tray_icon()
        self._icon.run()


# ──────────────────────────── 入口 ────────────────────────────

if __name__ == "__main__":
    app = QuickTranslateApp()
    app.run()
