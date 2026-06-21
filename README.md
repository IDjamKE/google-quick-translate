# Google Quick Translate | Google 划词翻译

A lightweight Windows system-tray app for instant word-selection translation using Google Translate API.

轻量级 Windows 系统托盘划词翻译工具，基于 Google 翻译接口，按热键即可翻译选中文本。

## Features | 功能

- 🖥️ **System Tray** — Runs in background, minimal footprint
- ⌨️ **Hotkey** — Press `Ctrl+L` to translate selected text (configurable)
- ⚡ **Parallel Racing** — Google GTX + Google Clients5 + MyMemory compete simultaneously, fastest result wins
- 📋 **Copy Button** — One-click copy translation result
- 🪟 **Floating Popup** — Dark-themed popup near cursor, click anywhere to dismiss
- 🔄 **Config Hot-Reload** — Change hotkey/proxy without restart
- 🌐 **Proxy Support** — Config file or `HTTPS_PROXY` environment variable

## Quick Start | 快速开始

### From Source

```bash
pip install -r requirements_quick.txt
python google_quick_translate.py
```

### From EXE

Double-click `GoogleQuickTranslate.exe` — no installation needed.

> Download from [Releases](../../releases) or build yourself:
> ```bash
> pip install pyinstaller
> pyinstaller --noconfirm --onefile --noconsole --name "GoogleQuickTranslate" google_quick_translate.py
> ```

## Usage | 使用方法

1. Run the script/exe — a blue "G" icon appears in system tray
2. Select text in any application
3. Press **Ctrl+L** (default hotkey)
4. Translation popup appears near your cursor
5. Click **📋 复制** to copy result, click elsewhere to dismiss

## Configuration | 配置

A `quick_translate_config.json` file is auto-generated on first run (in the same directory as the exe/script):

```json
{
  "proxy": "",
  "target_lang": "zh-CN",
  "hotkey": "ctrl+l",
  "auto_hide_ms": 2500
}
```

| Field | Description | Default |
|-------|-------------|---------|
| `proxy` | HTTP proxy, e.g. `"http://127.0.0.1:7890"` | `""` (none) |
| `target_lang` | Target language code | `"zh-CN"` |
| `hotkey` | Trigger hotkey | `"ctrl+l"` |
| `auto_hide_ms` | Popup auto-hide delay (ms) | `2500` |

After editing, right-click tray icon → **重载配置** to apply without restart.

### Hotkey Examples

| Hotkey | Config Value |
|--------|-------------|
| Ctrl+L | `"ctrl+l"` |
| Alt+Q | `"alt+q"` |
| Ctrl+Shift+T | `"ctrl+shift+t"` |
| Ctrl+F1 | `"ctrl+f1"` |

## Translation Engines | 翻译引擎

Three engines run in **parallel** — the first valid result is used, others are cancelled:

| Engine | Description | Needs Proxy (China) |
|--------|-------------|:---:|
| Google GTX | `translate.googleapis.com` public API | ✅ |
| Google Clients5 | `clients5.google.com` Chrome dict API | ✅ |
| MyMemory | Free API, direct access in China | ❌ |

## Dependencies | 依赖

```
pyperclip  requests  keyboard  pystray  Pillow
```

## License

MIT
