#!/usr/bin/env python3
"""xGet - terminal download menu for Windows and Ubuntu."""

from __future__ import annotations

import argparse
import glob
import hashlib
import importlib.metadata
import json
import os
import posixpath
import re
import shutil
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from collections import deque
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlencode, urljoin, urlparse, urlunparse


APP_NAME = "xGet"
VERSION = "2.17.0"
DENO_MIN_VERSION = (2, 3, 0)
ARIA2_RECOMMENDED_VERSION = (1, 37, 0)
TORRENT_IDLE_TIMEOUT_DEFAULT = 180  # seconds with zero torrent download speed
YOUTUBE_ERROR_LIMIT = 5
HTTP_RE = re.compile(r"^https?://", re.IGNORECASE)
MAGNET_RE = re.compile(r"^magnet:\?xt=urn:", re.IGNORECASE)
APP_DIR = Path(__file__).resolve().parent
def green_bold(text: str) -> str:
    """Return bold green terminal text when ANSI output is supported."""
    return f"\033[1;32m{text}\033[0m"


def progress_text(value: float | int | None) -> str:
    """Format a real percentage as three digits; unknown progress stays honest."""
    if value is None:
        return "--- %"
    percent = max(0, min(100, int(round(float(value)))))
    return f"{percent:03d} %"


ARIA2_EXIT_MESSAGES = {
    3: "The requested resource was not found.",
    6: "A network error occurred.",
    7: "Downloads were unfinished when aria2 stopped.",
    9: "There is not enough free disk space.",
    11: "The same file is already being downloaded.",
    12: "The same Torrent info hash is already active.",
    13: "A destination file already exists.",
    14: "aria2 could not rename a file.",
    15: "aria2 could not open an existing file.",
    16: "aria2 could not create or truncate a file.",
    17: "A file I/O error occurred.",
    18: "aria2 could not create a directory.",
    25: "aria2 could not parse the .torrent file.",
    26: "The .torrent file is corrupt or missing required information.",
    27: "The Magnet URI is invalid.",
    28: "An aria2 option or option value is invalid.",
    32: "Checksum validation failed.",
}


def clear() -> None:
    os.system("cls" if os.name == "nt" else "clear")


def pause() -> None:
    try:
        input("\nPress Enter to return to the menu...")
    except (KeyboardInterrupt, EOFError):
        print("\n[INFO] Returning to the menu.")


def tool_path(name: str) -> str | None:
    try:
        return _tool_path(name)
    except OSError:
        # An inaccessible optional installation directory is not a fatal error.
        return None


def _tool_path(name: str) -> str | None:
    if os.name != "nt" and name.lower() == "deno":
        # A manual refresh may install a user binary when system upgrade is denied.
        local = Path.home() / ".deno/bin/deno"
        if local.is_file() and os.access(local, os.X_OK):
            return str(local)
    found = shutil.which(name) or (shutil.which(f"{name}.exe") if os.name == "nt" else None)
    if found:
        return found
    if os.name != "nt":
        if name.lower() == "deno":
            for local_deno in (Path.home() / ".deno/bin/deno", Path("/usr/local/bin/deno"), Path("/usr/bin/deno")):
                if local_deno.is_file() and os.access(local_deno, os.X_OK):
                    return str(local_deno)
        return None
    if name.lower() in {"aria2c", "deno"}:
        local_app_data = os.environ.get("LOCALAPPDATA")
        if local_app_data:
            package_root = Path(local_app_data) / "Microsoft" / "WinGet" / "Packages"
            if package_root.is_dir():
                if name.lower() == "aria2c":
                    candidates = list(package_root.glob("aria2.aria2_*/*/aria2c.exe"))
                    candidates += list(package_root.glob("aria2.aria2_*/aria2c.exe"))
                else:
                    candidates = list(package_root.glob("DenoLand.Deno_*/*/deno.exe"))
                    candidates += list(package_root.glob("DenoLand.Deno_*/deno.exe"))
                for candidate in candidates:
                    if candidate.is_file():
                        return str(candidate)
    return None


def require_tool(name: str, purpose: str) -> str | None:
    path = tool_path(name)
    if not path:
        print(f"\n[ERROR] '{name}' is required for {purpose}, but it was not found.")
        print("Run the installer again or see the installation instructions in README.md.")
    return path


def get_youtube_dl(auto_install: bool = False):
    """Load YouTube support; dependency changes are manual only."""
    try:
        from yt_dlp import YoutubeDL
        return YoutubeDL
    except ImportError:
        return None


def deno_version(path: str | None = None) -> str | None:
    path = path or tool_path("deno")
    if not path:
        return None
    try:
        result = subprocess.run([path, "--version"], capture_output=True, text=True, timeout=10)
        match = re.search(r"deno (\d+\.\d+\.\d+)", result.stdout)
        if result.returncode == 0 and match:
            return match.group(1)
    except (OSError, subprocess.TimeoutExpired):
        pass
    return None


def youtube_environment() -> dict:
    """Read local component versions without network access or installations."""
    status = {"Deno": deno_version(), "FFmpeg": tool_path("ffmpeg")}
    for label, package in (("yt-dlp", "yt-dlp"), ("EJS", "yt-dlp-ejs")):
        try:
            status[label] = importlib.metadata.version(package)
        except importlib.metadata.PackageNotFoundError:
            status[label] = None
    return status


def youtube_preflight() -> bool:
    status = youtube_environment()
    version = status["Deno"]
    supported = bool(version and tuple(map(int, version.split("."))) >= DENO_MIN_VERSION)
    for label, value in status.items():
        print(f"[{'OK' if value else 'MISSING'}] {label}: {value or 'not available'}")
    if not supported or not status["EJS"]:
        print("[WARNING] YouTube JavaScript runtime is not ready. Deno >= 2.3.0 and EJS are required.")
    ready = supported and all(status.values()) and get_youtube_dl() is not None
    if not ready:
        print("Run menu 9: Refresh YouTube components. Install FFmpeg with the installer if missing.")
    return bool(ready)


def youtube_403_guidance(message: str) -> None:
    if re.search(r"(?:HTTP(?: Error)?\s*403|403.*Forbidden)", message, re.I):
        print("[ERROR] YouTube returned HTTP 403.")
        print("Possible causes: outdated yt-dlp; missing/outdated Deno; missing EJS components; cookies/session issue.")
        for label, value in youtube_environment().items():
            print(f"[INFO] {label}: {value or 'missing'}")
        print("Recommended action: Run menu 9: Refresh YouTube components.")


def ensure_web_modules():
    """Load the internal web-clone dependencies and repair them if missing."""
    try:
        import requests
        from bs4 import BeautifulSoup

        return requests, BeautifulSoup
    except ImportError:
        print("\n[INSTALL] Website mirror modules are missing. Installing them automatically.")
    try:
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "pip",
                "install",
                "--upgrade",
                "requests",
                "beautifulsoup4",
            ],
            check=False,
        )
        if result.returncode != 0:
            print(f"[ERROR] Website mirror module installation failed. Exit code: {result.returncode}")
            return None
        import requests
        from bs4 import BeautifulSoup

        return requests, BeautifulSoup
    except (ImportError, OSError) as exc:
        print(f"[ERROR] Could not prepare the website mirror modules: {exc}")
        return None


def run(command: list[str], cwd: Path | None = None, torrent_job: bool = False) -> bool:
    print("\nCommand:")
    print(" ".join(f'"{part}"' if " " in part else part for part in command))
    print()
    try:
        result = subprocess.run(command, cwd=str(cwd) if cwd else None, check=False)
        if result.returncode == 0:
            if torrent_job:
                print("\n[INFO] The Torrent engine exited without an error.")
                print("[INFO] If the swarm had no available seeds, files may remain incomplete.")
                print("[INFO] Check aria2 logs and the downloaded files before assuming completion.")
            else:
                print("\n[DONE] The operation completed successfully.")
            return True
        print(f"\n[FAILED] Process exit code: {result.returncode}")
        executable = Path(command[0]).name.lower()
        if executable in {"aria2c", "aria2c.exe"}:
            meaning = ARIA2_EXIT_MESSAGES.get(result.returncode)
            if meaning:
                print(f"[ARIA2] {meaning}")
        return False
    except KeyboardInterrupt:
        print("\n[STOPPED] The operation was cancelled by the user.")
        return False
    except OSError as exc:
        print(f"\n[ERROR] Could not run the command: {exc}")
        return False


def ask(prompt: str, default: str | None = None) -> str:
    suffix = f" [{default}]" if default else ""
    value = input(f"{prompt}{suffix}: ").strip()
    return value or (default or "")


def choose_file(title: str, filetypes: list[tuple[str, str]]) -> str:
    """Open the native file picker, with terminal input as a fallback."""
    try:
        import tkinter as tk
        from tkinter import filedialog

        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        selected = filedialog.askopenfilename(title=title, filetypes=filetypes)
        root.destroy()
        if selected:
            print(f"Selected file: {selected}")
            return selected
        print("[CANCELLED] No file was selected.")
        return ""
    except Exception as exc:
        print(f"[INFO] The graphical file picker is unavailable: {exc}")
        return ask("Enter the complete file path")


def choose_files(title: str, filetypes: list[tuple[str, str]]) -> list[str]:
    """Open a focused native multi-file picker, with terminal fallback."""
    root = None
    try:
        import tkinter as tk
        from tkinter import filedialog

        root = tk.Tk()
        root.title(title)
        root.geometry("1x1+0+0")
        root.overrideredirect(True)
        root.attributes("-topmost", True)
        root.update_idletasks()
        root.lift()
        root.focus_force()
        selected = filedialog.askopenfilenames(
            parent=root,
            title=title,
            filetypes=filetypes,
        )
        if selected:
            paths = [str(path) for path in selected]
            print(f"Selected files: {len(paths)}")
            return paths
        print("[CANCELLED] No file was selected.")
        return []
    except Exception as exc:
        print(f"[INFO] The graphical file picker is unavailable: {exc}")
        return read_sources_from_keyboard("Torrent file path")
    finally:
        if root is not None:
            try:
                root.destroy()
            except Exception:
                pass


def read_sources_from_keyboard(label: str) -> list[str]:
    """Read one or more paths/URLs without relying on a graphical dialog."""
    print(f"\nEnter one {label} per line. Submit a blank line when finished.")
    sources: list[str] = []
    while True:
        value = ask(f"{label} {len(sources) + 1}")
        if not value:
            break
        sources.append(value.strip().strip('"'))
    return sources


SETTINGS_FILE = APP_DIR / "xget-settings.json"


def default_download_dir() -> Path:
    """Return the legacy-compatible default download directory."""
    return APP_DIR / "downloads"


def default_home_dir() -> Path:
    return APP_DIR / "home"


def load_settings() -> dict:
    """Load user settings. A broken settings file never prevents xGet from starting."""
    if not SETTINGS_FILE.is_file():
        return {}
    try:
        data = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError, TypeError, ValueError):
        return {}


def save_settings(settings: dict) -> bool:
    """Atomically save settings so an interrupted write cannot corrupt the config."""
    try:
        SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
        temp = SETTINGS_FILE.with_suffix(SETTINGS_FILE.suffix + ".tmp")
        temp.write_text(json.dumps(settings, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        temp.replace(SETTINGS_FILE)
        return True
    except OSError as exc:
        print(f"[ERROR] Could not save xGet settings: {exc}")
        return False


def configured_path(key: str, fallback: Path) -> Path:
    raw = load_settings().get(key)
    if isinstance(raw, str) and raw.strip():
        return Path(os.path.expandvars(raw)).expanduser()
    return fallback


def ensure_output_dir(path: Path, announce: bool = True) -> Path:
    try:
        if os.name != "nt":
            parts = path.absolute().parts
            mount = None
            if len(parts) >= 3 and parts[1] == "mnt":
                mount = Path(*parts[:3])
            elif len(parts) >= 4 and parts[1] in {"media", "run"}:
                count = 5 if parts[1:3] == ("run", "media") else 4
                mount = Path(*parts[:count])
            if mount and path not in (default_download_dir(), default_home_dir()) and not os.path.ismount(mount):
                raise OSError(f"Configured drive/mount is unavailable: {mount}")
        path.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise OSError(f"Cannot create or use destination folder '{path}': {exc}") from exc
    if not path.is_dir():
        raise OSError(f"Destination is not a directory: {path}")
    if announce:
        print(f"Destination: {path}")
    return path


def storage_dir(key: str, fallback: Path, announce: bool = True) -> Path:
    path = configured_path(key, fallback)
    try:
        return ensure_output_dir(path, announce)
    except OSError as exc:
        print(f"[WARNING] {exc}")
        if path != fallback and ask(f"Use default folder {fallback}? (y/N)", "N").lower() == "y":
            return ensure_output_dir(fallback, announce)
        raise


def downloads_dir(announce: bool = True) -> Path:
    return storage_dir("download_dir", default_download_dir(), announce)


def home_dir(announce: bool = True) -> Path:
    return storage_dir("mirror_dir", default_home_dir(), announce)


def choose_directory(title: str, initial: Path | None = None) -> str:
    """Open a native folder picker, with keyboard entry as a fallback."""
    root = None
    try:
        import tkinter as tk
        from tkinter import filedialog

        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        selected = filedialog.askdirectory(
            parent=root,
            title=title,
            initialdir=str(initial) if initial and initial.exists() else None,
            mustexist=False,
        )
        if selected:
            print(f"Selected folder: {selected}")
            return selected
        print("[CANCELLED] No folder was selected.")
        return ""
    except Exception as exc:
        print(f"[INFO] The graphical folder picker is unavailable: {exc}")
        return ask("Enter the complete destination folder path")
    finally:
        if root is not None:
            try:
                root.destroy()
            except Exception:
                pass


def set_storage_locations() -> None:
    """Configure persistent storage folders without moving or deleting existing files."""
    settings = load_settings()
    current_download = configured_path("download_dir", default_download_dir())
    current_mirror = configured_path("mirror_dir", default_home_dir())
    print("\nStorage locations")
    print(f"  Downloads : {current_download}")
    print(f"  Web mirror: {current_mirror}")
    print("\n  1. Change download folder (HTTP, lists, YouTube, Torrent/Magnet)")
    print("  2. Change web-mirror folder")
    print("  3. Reset both locations to xGet defaults")
    print("  0. Cancel")
    choice = ask("Select", "1")
    if choice == "0":
        print("[CANCELLED] Storage locations were not changed.")
        return
    if choice == "3":
        settings.pop("download_dir", None)
        settings.pop("mirror_dir", None)
        if save_settings(settings):
            print(f"[DONE] Download folder reset to: {default_download_dir()}")
            print(f"[DONE] Web-mirror folder reset to: {default_home_dir()}")
        return
    if choice not in {"1", "2"}:
        print("[ERROR] Select 1, 2, 3, or 0.")
        return
    key = "download_dir" if choice == "1" else "mirror_dir"
    current = current_download if choice == "1" else current_mirror
    selected = choose_directory("Select xGet destination folder", current)
    if not selected:
        return
    path = Path(os.path.expandvars(selected)).expanduser()
    try:
        path = ensure_output_dir(path, announce=False).resolve()
        # Verify that the chosen folder is writable without leaving a probe behind.
        probe = path / ".xget-write-test.tmp"
        probe.write_bytes(b"xget")
        probe.unlink()
    except OSError as exc:
        print(f"[ERROR] The selected folder cannot be used: {exc}")
        return
    settings[key] = str(path)
    if save_settings(settings):
        label = "Download" if key == "download_dir" else "Web-mirror"
        print(f"[DONE] {label} folder saved: {path}")
        print("[INFO] Existing files were not moved or deleted.")


def valid_http_url(url: str) -> bool:
    if not HTTP_RE.match(url):
        return False
    parsed = urlparse(url)
    return bool(parsed.netloc)


def read_text_lines(path: Path) -> list[str]:
    """Read a text list using common Windows and Unicode encodings."""
    data = path.read_bytes()
    encodings = ("utf-16", "utf-8-sig", "cp949") if data.startswith((b"\xff\xfe", b"\xfe\xff")) else ("utf-8-sig", "cp949")
    for encoding in encodings:
        try:
            text = data.decode(encoding)
            return [
                line.strip()
                for line in text.splitlines()
                if line.strip() and not line.lstrip().startswith("#")
            ]
        except UnicodeDecodeError:
            continue
    raise ValueError(
        "The selected file is not a supported text URL list. "
        "Use UTF-8, UTF-16, or CP949 text."
    )


def aria2_base(output: Path) -> list[str] | None:
    aria2 = require_tool("aria2c", "Torrent and Magnet downloads")
    if not aria2:
        return None
    return [
        aria2,
        "--dir",
        str(output),
        "--continue=true",
        "--max-connection-per-server=8",
        "--split=8",
        "--min-split-size=1M",
        "--file-allocation=none",
        "--auto-file-renaming=true",
        "--console-log-level=notice",
        "--summary-interval=15",
    ]



def aria2_version(path: str | None = None) -> str | None:
    """Report the installed aria2 version without touching the network."""
    executable = path or tool_path("aria2c")
    if not executable:
        return None
    try:
        result = subprocess.run([executable, "--version"], capture_output=True, text=True,
                                errors="replace", timeout=10, check=False)
        match = re.search(r"aria2 version (\d+\.\d+\.\d+)", result.stdout)
        return match.group(1) if result.returncode == 0 and match else None
    except (OSError, subprocess.TimeoutExpired):
        return None


def torrent_engine() -> str:
    """Explicit user preference; aria2 remains the cross-platform terminal default."""
    value = load_settings().get("torrent_engine", "aria2")
    return value if value in ("aria2", "qbittorrent") else "aria2"


def torrent_idle_timeout() -> int:
    """Stop inactive aria2 sessions, retaining data and .aria2 resume files."""
    value = load_settings().get("torrent_idle_timeout", TORRENT_IDLE_TIMEOUT_DEFAULT)
    try:
        integer = int(value)
        if str(value).strip() != str(integer) or integer < 0 or integer > 3600:
            raise ValueError
        return integer
    except (ValueError, TypeError):
        return TORRENT_IDLE_TIMEOUT_DEFAULT


def configure_torrent_engine() -> None:
    """Switch modern BitTorrent backend without impacting YouTube or other settings."""
    print("\nTorrent download engine")
    print("  1. aria2 (terminal progress; supports v1 and compatible hybrid torrents)")
    print("  2. qBittorrent (libtorrent engine; progress continues in qBittorrent)")
    print(f"  Current: {torrent_engine()}")
    selection = ask("Select engine (1 or 2)", "1" if torrent_engine() == "aria2" else "2")
    if selection not in ("1", "2"):
        print("[CANCELLED] Invalid engine selection; no settings were changed.")
        return
    chosen = "aria2" if selection == "1" else "qbittorrent"
    if chosen == "qbittorrent" and not find_qbittorrent():
        print("[WARNING] qBittorrent is not installed or cannot be found.")
        print("[INFO] Install the current release from https://www.qbittorrent.org/ first.")
        return
    raw_timeout = ask("aria2 inactivity stop (seconds: 0=off, max=3600)", str(torrent_idle_timeout()))
    if not re.fullmatch(r"(?:0|[1-9]\d{0,3})", raw_timeout) or int(raw_timeout) > 3600:
        print("[CANCELLED] Invalid inactivity timeout; no settings were changed.")
        return
    if ask("Save Torrent engine settings? (y/N)", "N").lower() != "y":
        print("[CANCELLED] No settings were changed.")
        return
    settings = load_settings()
    settings["torrent_engine"] = chosen
    settings["torrent_idle_timeout"] = int(raw_timeout)
    if save_settings(settings):
        print(f"[DONE] Torrent engine: {chosen}; aria2 inactivity stop: {raw_timeout}s")
        print("[INFO] Existing downloads and resume files were not changed.")


def refresh_torrent_engine() -> None:
    """Opt-in package-manager upgrade; never touch torrents or resume metadata."""
    existing = aria2_version()
    print("\nTorrent Engine Refresh (manual)")
    print(f"[INFO] Current aria2: {existing or 'not detected'}")
    print("[INFO] Current official aria2 release at build time: 1.37.0")
    print("[INFO] Installed qBittorrent is maintained by its own updater.")
    print("[INFO] This does not modify downloads, .aria2 files, or credentials.")
    if ask("Upgrade aria2 using your system package manager? (y/N)", "N").lower() != "y":
        print("[CANCELLED] Nothing changed.")
        return
    if os.name == "nt":
        winget = tool_path("winget")
        if not winget:
            print("[ERROR] Windows App Installer (winget) is unavailable; use Windows Update or install aria2 manually.")
            return
        cmd = [winget, "upgrade", "--id", "aria2.aria2", "--exact",
               "--accept-source-agreements", "--accept-package-agreements", "--silent"]
        print("[INFO] winget may report no upgrade when the current release is installed.")
        ok = run(cmd)
    else:
        apt = shutil.which("apt-get")
        sudo = shutil.which("sudo")
        if not apt or not sudo:
            print("[ERROR] apt-get/sudo is unavailable; use your distribution package manager.")
            return
        ok = run([sudo, apt, "update"]) and run([sudo, apt, "install", "--only-upgrade", "-y", "aria2"])
    found = aria2_version()
    print(f"[INFO] aria2 after refresh: {found or 'not detected'}")
    if found and tuple(map(int, found.split('.'))) < ARIA2_RECOMMENDED_VERSION:
        print("[WARNING] Your system package manager offers an older aria2 release.")
        print("[INFO] qBittorrent/libtorrent may handle difficult Torrent swarms or v2 better.")
    if not ok:
        print("[WARNING] Package upgrade did not complete; existing downloads are unchanged.")


def add_torrent_options(
    command: list[str], sources: list[str], concurrent: int, output: Path | None = None,
    preferences: dict | None = None, selected_files: str | None = None,
) -> list[str]:
    """Return one resumable aria2 command that schedules multiple Torrent jobs."""
    settings = dict(torrent_preferences() if preferences is None else preferences)
    settings["torrent_concurrent"] = concurrent
    torrent_options = [
        "--bt-enable-lpd=true",
        "--enable-dht=true",
        "--enable-peer-exchange=true",
        "--bt-save-metadata=true",  # Preserve fetched Magnet metadata for later use.
        # Verify already present pieces, rather than overwriting good downloads.
        "--check-integrity=true",
        "--continue=true",
        "--allow-overwrite=true",
        "--auto-file-renaming=false",
        "--bt-hash-check-seed=false",
        "--bt-remove-unselected-file=false",  # Never automatically delete files.
        "--bt-tracker-connect-timeout=15",
        f"--bt-stop-timeout={torrent_idle_timeout()}",
        *torrent_runtime_options(settings),
    ]
    if selected_files is not None:
        if len(sources) != 1 or not sources[0].lower().endswith(".torrent"):
            raise ValueError("File selection is supported only for a single local .torrent file")
        validated_selection = parse_torrent_file_selection(selected_files)
        if validated_selection:
            torrent_options.append(f"--select-file={validated_selection}")
    if output is not None:
        torrent_options.extend([
            f"--log={output / 'xget-aria2.log'}",
            "--log-level=notice",
        ])
    return command + torrent_options + sources


# User-adjustable Torrent controls, inspired by useful download-manager options.
# They are applied to aria2, not to YouTube or direct HTTP downloads.
TORRENT_DEFAULTS = {
    "torrent_concurrent": 3,
    "torrent_download_limit": "0",
    "torrent_upload_limit": "0",
    "torrent_seed_time": 0,
    "torrent_seed_ratio": "1.0",
    "torrent_max_peers": 55,
}


def validate_torrent_setting(key: str, value: object) -> object:
    """Normalize a Torrent setting or raise ValueError for unsafe/invalid input."""
    if key not in TORRENT_DEFAULTS:
        raise ValueError(f"Unknown Torrent setting: {key}")
    raw = str(value).strip()
    if key in {"torrent_download_limit", "torrent_upload_limit"}:
        if not re.fullmatch(r"(?:0|[1-9]\d{0,8}(?:[KkMm])?)", raw):
            raise ValueError("Enter 0 (unlimited), or a speed such as 500K or 2M")
        return raw.upper()
    if key == "torrent_seed_ratio":
        try:
            ratio = float(raw)
        except ValueError as exc:
            raise ValueError("Seed ratio must be a number from 0 to 100") from exc
        if not 0 <= ratio <= 100 or not (ratio < float("inf")):
            raise ValueError("Seed ratio must be a number from 0 to 100")
        return f"{ratio:g}"
    if not raw.isascii() or not raw.isdecimal():
        raise ValueError("Enter a whole number")
    number = int(raw)
    limits = {
        "torrent_concurrent": (1, 10),
        "torrent_seed_time": (0, 10080),
        "torrent_max_peers": (1, 1000),
    }
    minimum, maximum = limits[key]
    if not minimum <= number <= maximum:
        raise ValueError(f"Value must be between {minimum} and {maximum}")
    return number


def torrent_preferences() -> dict:
    saved = load_settings()
    preferences = dict(TORRENT_DEFAULTS)
    for key in TORRENT_DEFAULTS:
        if key in saved:
            try:
                preferences[key] = validate_torrent_setting(key, saved[key])
            except ValueError:
                print(f"[WARNING] Invalid saved {key}; using safe default")
    return preferences


def configure_torrent_preferences() -> None:
    """Persist torrent-only controls without touching other download settings."""
    labels = (
        ("torrent_concurrent", "Concurrent Torrent jobs (1-10)"),
        ("torrent_download_limit", "Overall Torrent download speed (0/500K/2M)"),
        ("torrent_upload_limit", "Overall Torrent upload speed (0/100K/1M)"),
        ("torrent_seed_time", "Seed duration in minutes (0 = no seeding)"),
        ("torrent_seed_ratio", "Seed ratio limit (e.g. 1.0)"),
        ("torrent_max_peers", "Maximum peers per Torrent (1-1000)"),
    )
    current = torrent_preferences()
    print("\nTorrent preferences (aria2) — press Enter to keep each value")
    proposed = {}
    for key, label in labels:
        value = ask(label, str(current[key]))
        try:
            proposed[key] = validate_torrent_setting(key, value)
        except ValueError as exc:
            print(f"[ERROR] {label}: {exc}. No settings were changed.")
            return
    print("\nSettings affect future Torrent jobs only. Download files will not be modified.")
    if ask("Save Torrent preferences? (y/N)", "N").lower() != "y":
        print("[CANCELLED] Torrent preferences were not changed.")
        return
    updated = load_settings()
    updated.update(proposed)
    if save_settings(updated):
        print("[DONE] Torrent preferences saved in xget-settings.json")


def torrent_runtime_options(preferences: dict) -> list[str]:
    """Construct aria2 options from validated settings, not arbitrary CLI text."""
    values = {
        key: validate_torrent_setting(key, preferences.get(key, default))
        for key, default in TORRENT_DEFAULTS.items()
    }
    return [
        f"--max-concurrent-downloads={values['torrent_concurrent']}",
        f"--max-overall-download-limit={values['torrent_download_limit']}",
        f"--max-overall-upload-limit={values['torrent_upload_limit']}",
        f"--seed-time={values['torrent_seed_time']}",
        f"--seed-ratio={values['torrent_seed_ratio']}",
        f"--bt-max-peers={values['torrent_max_peers']}",
    ]


def torrent_file_preview(aria2: str, torrent: str) -> bool:
    """Show verified .torrent metadata without downloading any payload."""
    print(f"\n[TORRENT FILES] {torrent}")
    try:
        result = subprocess.run(
            [aria2, "--show-files=true", torrent],
            capture_output=True, text=True, errors="replace", timeout=30, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        print(f"[WARNING] Cannot inspect Torrent metadata: {exc}")
        return False
    if result.returncode:
        print(f"[WARNING] Could not read Torrent metadata: {(result.stderr or result.stdout).strip()[:500]}")
        return False
    print(result.stdout.strip() or "(No file details returned)")
    return True


def valid_magnet_uri(source: str) -> bool:
    """Accept Magnet URIs irrespective of their query-parameter order."""
    parsed = urlparse(source.strip())
    if parsed.scheme.lower() != "magnet":
        return False
    xt_values = parse_qs(parsed.query, keep_blank_values=False).get("xt", [])
    return any(re.match(r"^urn:(?:btih|btmh):[^\s&]+$", xt, re.IGNORECASE) for xt in xt_values)


def parse_torrent_file_selection(value: str) -> str | None:
    """Accept aria2 file indexes like 1,3,5-8; blank selects all files."""
    if not value.strip():
        return None
    compact = re.sub(r"\s+", "", value)
    if not re.fullmatch(r"[0-9]+(?:-[0-9]+)?(?:,[0-9]+(?:-[0-9]+)?)*", compact):
        raise ValueError("Use file indexes such as 1,3,5-8 (or Enter for all)")
    for segment in compact.split(","):
        parts = segment.split("-")
        if any(int(item) < 1 for item in parts) or (len(parts) == 2 and int(parts[0]) > int(parts[1])):
            raise ValueError("Torrent file indexes must be positive, ascending numbers")
    return compact


def inspect_torrent_version(path: Path) -> str:
    """Identify v1, v2-only or hybrid metainfo without installing a decoder.

    Refuse oversized/untrusted bencoded inputs rather than loading an arbitrary
    amount of memory or recursing indefinitely. Detection never modifies files.
    """
    try:
        if path.stat().st_size > 16 * 1024 * 1024:
            return "unknown"
        blob = path.read_bytes()
    except OSError:
        return "unknown"
    position = 0
    budget = [100000]

    def parse(depth: int = 0):
        nonlocal position
        budget[0] -= 1
        if budget[0] < 0 or depth > 64 or position >= len(blob):
            raise ValueError("Invalid torrent metadata")
        kind = blob[position:position + 1]
        position += 1
        if kind == b"i":
            end = blob.find(b"e", position)
            if end < 0 or end - position > 24:
                raise ValueError("Malformed bencode integer")
            value = int(blob[position:end])
            position = end + 1
            return value
        if kind == b"l":
            entries = []
            while position < len(blob) and blob[position:position + 1] != b"e":
                entries.append(parse(depth + 1))
            if position >= len(blob):
                raise ValueError("Unterminated list")
            position += 1
            return entries
        if kind == b"d":
            entries = {}
            while position < len(blob) and blob[position:position + 1] != b"e":
                key = parse(depth + 1)
                if not isinstance(key, bytes):
                    raise ValueError("Invalid dictionary key")
                entries[key] = parse(depth + 1)
            if position >= len(blob):
                raise ValueError("Unterminated dictionary")
            position += 1
            return entries
        if b"0" <= kind <= b"9":
            colon = blob.find(b":", position - 1)
            if colon < 0 or colon - position > 19:
                raise ValueError("Invalid string length")
            length = int(blob[position - 1:colon])
            position = colon + 1
            if length < 0 or length > len(blob) - position:
                raise ValueError("Out-of-bounds metadata string")
            value = blob[position:position + length]
            position += length
            return value
        raise ValueError("Unknown bencode element")

    try:
        root = parse()
        if position != len(blob) or not isinstance(root, dict):
            return "invalid"
        info = root.get(b"info")
        if not isinstance(info, dict):
            return "invalid"
        if info.get(b"meta version") == 2:
            return "hybrid" if isinstance(info.get(b"pieces"), bytes) else "v2"
        return "v1" if isinstance(info.get(b"pieces"), bytes) else "unknown"
    except (ValueError, TypeError, RecursionError, OverflowError):
        return "invalid"


def magnet_version(uri: str) -> str:
    """Interpret v1 (btih), v2 (btmh), and hybrid magnet hashes."""
    try:
        hashes = parse_qs(urlparse(uri).query).get("xt", [])
    except ValueError:
        return "unknown"
    v1 = any(h.lower().startswith("urn:btih:") for h in hashes)
    v2 = any(h.lower().startswith("urn:btmh:") for h in hashes)
    return "hybrid" if v1 and v2 else ("v2" if v2 else ("v1" if v1 else "unknown"))


def find_qbittorrent() -> str | None:
    """Locate an installed qBittorrent GUI; do not install or start a daemon."""
    override = os.environ.get("XGET_QBITTORRENT", "")
    if override:
        candidate = Path(os.path.expandvars(override)).expanduser()
        if candidate.is_file():
            return str(candidate)
    found = shutil.which("qbittorrent") or shutil.which("qbittorrent.exe")
    if found:
        return found
    if os.name == "nt":
        for root in (os.environ.get("PROGRAMFILES"), os.environ.get("PROGRAMFILES(X86)")):
            if root:
                candidate = Path(root) / "qBittorrent" / "qbittorrent.exe"
                if candidate.is_file():
                    return str(candidate)
    return None


def handoff_to_qbittorrent(sources: list[str], output: Path) -> bool:
    """Explicit user-selected handoff; qBittorrent controls actual transfer."""
    executable = find_qbittorrent()
    if not executable:
        print("[ERROR] qBittorrent was not found. Install it from https://www.qbittorrent.org/")
        print("[INFO] Portable users can set XGET_QBITTORRENT to the qbittorrent.exe path.")
        return False
    try:
        subprocess.Popen(
            [executable, f"--save-path={output}", *sources],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=(os.name != "nt"),
        )
    except OSError as exc:
        print(f"[ERROR] Could not open qBittorrent: {exc}")
        return False
    print(f"[HANDOFF] Sent {len(sources)} source(s) to qBittorrent. Destination: {output}")
    print("[INFO] Transfer progress, peers, and completion are managed in qBittorrent.")
    return True


def aria2_torrent_guidance(log_path: Path) -> None:
    """Explain common aria2 failures without pretending to know the root cause."""
    try:
        with log_path.open("rb") as log:
            log.seek(max(0, log.seek(0, 2) - 16_384))
            tail = log.read().decode("utf-8", "replace").lower()
    except OSError:
        tail = ""
    if "bencode" in tail or "unsupported" in tail or "errorcode=25" in tail:
        print("[HINT] Metadata could be corrupt, unsupported, or BitTorrent v2-only.")
        print("[HINT] Retry with a verified .torrent or use a current qBittorrent client.")
    elif "timeout" in tail or "tracker" in tail and "failed" in tail:
        print("[HINT] Tracker/DHT connectivity may be blocked or the swarm may be unavailable.")
        print("[HINT] Check firewall, UDP/DHT access and network policies; retry later.")
    else:
        print("[HINT] Check the log, peer/seed availability, Tracker/DHT, and disk space.")
        print("[HINT] Some Torrent v2-only content requires qBittorrent/libtorrent.")
    print(f"[HINT] aria2 log: {log_path}")


def convert_cloud_download_url(url: str) -> str:
    """Convert supported cloud-viewer URLs into direct-download URLs."""
    parsed = urlparse(url)
    query = parse_qs(parsed.query)
    if parsed.netloc.lower().endswith("onedrive.live.com"):
        resid = next((v[0] for k, v in query.items() if k.lower() == "resid" and v), "")
        authkey = next((v[0] for k, v in query.items() if k.lower() == "authkey" and v), "")
        if resid:
            direct_query = {"resid": resid}
            if authkey:
                direct_query["authkey"] = authkey
            return f"https://onedrive.live.com/download?{urlencode(direct_query)}"
    return url


def response_filename(response, requested_url: str) -> str:
    disposition = response.headers.get("content-disposition", "")
    utf_match = re.search(r"filename\*=UTF-8''([^;]+)", disposition, re.IGNORECASE)
    plain_match = re.search(r'filename="?([^";]+)"?', disposition, re.IGNORECASE)
    if utf_match:
        name = unquote(utf_match.group(1))
    elif plain_match:
        name = plain_match.group(1).strip()
    else:
        name = unquote(Path(urlparse(response.url or requested_url).path).name)
    name = safe_segment(name or "download.bin")
    if name.lower() in ("download", "doc2.aspx", "view.aspx"):
        name = "download.bin"
    return name


def format_bytes(value: int) -> str:
    amount = float(value)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if amount < 1024 or unit == "TB":
            return f"{amount:.1f} {unit}"
        amount /= 1024
    return f"{amount:.1f} TB"


def browser_headers(url: str) -> dict[str, str]:
    parsed = urlparse(url)
    origin = f"{parsed.scheme}://{parsed.netloc}/"
    return {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/131.0.0.0 Safari/537.36"
        ),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,"
        "image/avif,image/webp,image/apng,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
        "Cache-Control": "no-cache",
        "Referer": origin,
        "Upgrade-Insecure-Requests": "1",
    }


def open_http_response(session, url: str, extra_headers: dict | None = None):
    """Follow redirects and retry a 403 after a normal browser-like site visit."""
    headers = browser_headers(url)
    if extra_headers:
        headers.update(extra_headers)
    response = session.get(
        url, stream=True, timeout=(20, 120), allow_redirects=True, headers=headers,
    )
    if response.status_code != 403:
        return response
    response.close()
    parsed = urlparse(url)
    home = f"{parsed.scheme}://{parsed.netloc}/"
    try:
        landing = session.get(home, timeout=(20, 30), headers=browser_headers(home))
        landing.close()
    except Exception:
        pass
    return session.get(
        url, stream=True, timeout=(20, 120), allow_redirects=True, headers=headers,
    )


INSTALLER_SUFFIXES = {
    ".exe", ".msi", ".msix", ".appx", ".zip", ".7z", ".rar",
    ".deb", ".rpm", ".dmg", ".pkg", ".iso", ".apk", ".tar",
    ".gz", ".xz", ".whl", ".AppImage".lower(),
}


def unexpected_html_file(url: str, filename: str, content_type: str) -> bool:
    """Never silently save a login/error page as a requested installer/archive."""
    if "text/html" not in content_type.lower():
        return False
    request_suffix = Path(urlparse(url).path).suffix.lower()
    result_suffix = Path(filename).suffix.lower()
    return request_suffix in INSTALLER_SUFFIXES or result_suffix in INSTALLER_SUFFIXES


def http_retry_wait(response, attempt: int) -> float:
    """Honor Retry-After seconds with an upper bound to avoid endless waiting."""
    value = response.headers.get("retry-after", "").strip()
    if value.isdigit():
        return min(10.0, max(0.0, float(value)))
    return min(8.0, 2 ** attempt)


def download_http_file(url: str, output: Path) -> tuple[bool, str]:
    """Download a file with bounded retries and safe, validator-backed resume.

    The .part file survives failures. Resume uses If-Range with the original ETag
    or Last-Modified header and accepts only a matching HTTP 206 response.
    """
    modules = ensure_web_modules()
    if not modules:
        return False, "The HTTP download modules are unavailable."
    requests, _ = modules
    requested_url = convert_cloud_download_url(url)
    try:
        output.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return False, f"Download directory is not writable: {exc}"
    session = requests.Session()
    last_error = "Download failed."
    for attempt in range(3):
        try:
            with open_http_response(session, requested_url) as response:
                if response.status_code == 403:
                    return False, (
                        "403 Forbidden: the site may require authentication or block automated "
                        "downloads. Use its official direct file URL; xGet cannot bypass logins."
                    )
                if response.status_code in (408, 429, 500, 502, 503, 504):
                    last_error = f"HTTP {response.status_code} (temporary server/rate-limit error)"
                    if attempt < 2:
                        time.sleep(http_retry_wait(response, attempt))
                        continue
                    return False, last_error
                response.raise_for_status()
                content_type = response.headers.get("content-type", "").lower()
                filename = response_filename(response, requested_url)
                if unexpected_html_file(requested_url, filename, content_type):
                    return False, (
                        "The server returned HTML instead of the expected software/archive. "
                        "This may be a download page, login, or anti-bot challenge. "
                        "Use the site's direct download link."
                    )
                if "text/html" in content_type and not Path(filename).suffix:
                    filename += ".html"
                elif "text/html" in content_type and filename == "download.bin":
                    filename = "index.html"

                target = output / filename
                part = output / (filename + ".part")
                sidecar = output / (filename + ".part.json")
                etag = response.headers.get("etag")
                modified = response.headers.get("last-modified")
                total = int(response.headers.get("content-length", "0") or 0)
                offset = 0
                validator = etag or modified
                if part.is_file() and sidecar.is_file() and validator:
                    try:
                        old = json.loads(sidecar.read_text(encoding="utf-8"))
                        size = part.stat().st_size
                        if (
                            old.get("url") == requested_url and old.get("filename") == filename
                            and old.get("validator") == validator
                            and size > 0 and (not total or size < total)
                        ):
                            offset = size
                    except (OSError, ValueError, TypeError):
                        pass
                if offset:
                    response.close()
                    with open_http_response(
                        session, requested_url,
                        {"Range": f"bytes={offset}-", "If-Range": validator},
                    ) as resumed:
                        if resumed.status_code == 206:
                            range_value = resumed.headers.get("content-range", "")
                            match = re.fullmatch(r"bytes\s+(\d+)-(\d+)/(\d+)", range_value, re.I)
                            if not match:
                                return False, "Invalid Content-Range from server; partial data kept."
                            first, last, full_size = (int(x) for x in match.groups())
                            if (
                                first != offset or last < first or last >= full_size
                                or (total and full_size != total)
                                or (resumed.headers.get("content-length", "").isdigit()
                                    and int(resumed.headers["content-length"]) != last - first + 1)
                            ):
                                return False, "Conflicting Content-Range from server; partial data kept."
                            if etag and resumed.headers.get("etag") and resumed.headers["etag"] != etag:
                                return False, "ETag changed during resume; partial data kept."
                            return _write_http_stream(
                                resumed, target, part, sidecar, requested_url, filename,
                                validator, offset, full_size,
                            )
                        if resumed.status_code == 200:
                            # Server ignored Range, or If-Range detected a changed file.
                            # Restart from zero, never append unrelated bytes.
                            return _write_http_stream(
                                resumed, target, part, sidecar, requested_url, filename,
                                resumed.headers.get("etag") or resumed.headers.get("last-modified"),
                                0, int(resumed.headers.get("content-length", "0") or 0),
                            )
                        if resumed.status_code in (408, 429, 500, 502, 503, 504):
                            last_error = f"HTTP {resumed.status_code} during resume"
                            if attempt < 2:
                                time.sleep(http_retry_wait(resumed, attempt))
                                continue
                            return False, last_error
                        resumed.raise_for_status()
                        return False, f"Resume rejected: HTTP {resumed.status_code}. Partial data kept."
                return _write_http_stream(
                    response, target, part, sidecar, requested_url, filename,
                    validator, 0, total,
                )
        except KeyboardInterrupt:
            print()
            return False, "Download interrupted. Partial data was kept."
        except (requests.exceptions.RequestException, OSError, ValueError) as exc:
            last_error = str(exc)
            if attempt < 2:
                time.sleep(min(8, 2 ** attempt))
                continue
    return False, f"Download failed after 3 attempts: {last_error}. Partial data was kept."


def _write_http_stream(
    response, target: Path, part: Path, sidecar: Path,
    url: str, filename: str, validator: str | None, offset: int, total: int,
) -> tuple[bool, str]:
    """Write only to a .part file, then atomically finalize after size checks."""
    expected = total or 0
    if offset and expected and offset > expected:
        return False, "Partial file exceeds expected size. Nothing was overwritten."
    sidecar.write_text(json.dumps({
        "url": url, "filename": filename, "validator": validator,
    }), encoding="utf-8")
    downloaded = offset
    with part.open("ab" if offset else "wb") as stream:
        for chunk in response.iter_content(chunk_size=1024 * 256):
            if not chunk:
                continue
            stream.write(chunk)
            downloaded += len(chunk)
            if expected:
                info = f"{format_bytes(downloaded)} / {format_bytes(expected)}"
                pct = progress_text(downloaded * 100 / expected)
            else:
                info, pct = format_bytes(downloaded), progress_text(None)
            print(
                f"\r{green_bold('[DOWNLOAD] ' + pct)} - {filename} ({info})",
                end="", flush=True,
            )
    print()
    if expected and downloaded != expected:
        raise OSError(
            f"Server sent {downloaded} bytes, expected {expected}; saved for resume"
        )
    if target.exists():
        stem, suffix = target.stem, target.suffix
        n = 1
        while target.exists():
            target = target.with_name(f"{stem} ({n}){suffix}")
            n += 1
    part.replace(target)
    try:
        sidecar.unlink(missing_ok=True)
    except OSError:
        pass
    if "text/html" in response.headers.get("content-type", "").lower():
        return True, f"Web page saved as HTML: {target}. Use menu 3 to mirror pages."
    return True, str(target)

def direct_download() -> None:
    url = ask("Direct HTTP/HTTPS file or public sharing URL")
    if not valid_http_url(url):
        print("[ERROR] Enter a valid HTTP/HTTPS URL.")
        return
    success, message = download_http_file(url, downloads_dir())
    print(f"[{'DONE' if success else 'FAILED'}] {message}")


def url_list_download() -> None:
    raw = choose_file(
        "Select a URL list or Torrent file",
        [
            ("URL lists", "*.txt"),
            ("Torrent files", "*.torrent"),
            ("All files", "*.*"),
        ],
    )
    if not raw:
        return
    list_path = Path(raw).expanduser().resolve()
    if not list_path.is_file():
        print("[ERROR] The URL list file was not found.")
        return
    if list_path.suffix.lower() == ".torrent":
        print("[INFO] Torrent file detected. Opening the Torrent downloader.")
        torrent_download(str(list_path))
        return
    try:
        urls = read_text_lines(list_path)
    except (OSError, ValueError) as exc:
        print(f"[ERROR] {exc}")
        return
    if not urls:
        print("[ERROR] The selected URL list is empty.")
        return
    batch_http_download(urls, downloads_dir())


def batch_http_download(urls: list[str], output: Path, session: Path | None = None) -> None:
    valid_urls = [url for url in urls if valid_http_url(url)]
    failed: list[str] = []
    for index, url in enumerate(valid_urls, 1):
        print(f"\n[{index}/{len(valid_urls)}] {url}")
        success, message = download_http_file(url, output)
        print(f"[{'DONE' if success else 'FAILED'}] {message}")
        if not success:
            failed.append(url)
    session_path = session or (output / "xget.session")
    if failed:
        session_path.write_text("\n".join(failed) + "\n", encoding="utf-8")
        print(f"\nFailed URLs were saved to: {session_path}")
    elif session_path.exists():
        session_path.unlink()
    print(f"\nBatch result: {len(valid_urls) - len(failed)} succeeded / {len(failed)} failed")


def clean_url(url: str) -> str:
    parsed = urlparse(url)
    return urlunparse((parsed.scheme, parsed.netloc, parsed.path or "/", "", parsed.query, ""))


def safe_segment(value: str) -> str:
    value = unquote(value).strip().replace("\\", "_")
    value = re.sub(r'[<>:"|?*\x00-\x1f]', "_", value)
    return value[:120] or "_"


def url_to_local(root: Path, url: str, content_type: str = "") -> Path:
    parsed = urlparse(url)
    host = safe_segment(parsed.netloc.replace(":", "_"))
    parts = [safe_segment(item) for item in parsed.path.split("/") if item not in ("", ".", "..")]
    trailing_dir = parsed.path.endswith("/") or not parts
    suffix = Path(parts[-1]).suffix.lower() if parts else ""
    html_type = "text/html" in content_type
    if trailing_dir:
        parts.append("index.html")
    elif html_type and suffix not in (".html", ".htm"):
        parts[-1] += ".html"
    if parsed.query:
        digest = hashlib.sha1(parsed.query.encode("utf-8")).hexdigest()[:8]
        item = Path(parts[-1])
        parts[-1] = f"{item.stem}-{digest}{item.suffix}"
    return root / host / Path(*parts)


def relative_link(from_file: Path, to_file: Path) -> str:
    return Path(os.path.relpath(to_file, from_file.parent)).as_posix()


def website_clone() -> None:
    modules = ensure_web_modules()
    if not modules:
        return
    requests, BeautifulSoup = modules
    start_url = ask("Web page or website URL to mirror")
    if not valid_http_url(start_url):
        print("[ERROR] Enter a valid HTTP/HTTPS URL.")
        return
    start_url = clean_url(start_url)
    output = home_dir()
    parsed_start = urlparse(start_url)
    clone_root = output / f"{safe_segment(parsed_start.netloc)}-mirror"
    clone_root.mkdir(parents=True, exist_ok=True)
    print("\nMirror scope")
    print("  1. Mirror only pages below the entered path")
    print("  2. Mirror the entire website on the same domain (recommended)")
    whole_domain = ask("Select", "2") == "2"
    raw_limit = ask("Maximum number of HTML pages", "500")
    page_limit = max(1, min(5000, int(raw_limit) if raw_limit.isdigit() else 500))

    session = requests.Session()
    session.headers.update(browser_headers(start_url))
    queue = deque([start_url])
    visited_pages: set[str] = set()
    downloaded: dict[str, Path] = {}
    failures: list[tuple[str, str]] = []

    def allowed_page(url: str) -> bool:
        parsed = urlparse(url)
        if parsed.netloc != parsed_start.netloc:
            return False
        if whole_domain:
            return True
        base = posixpath.dirname(parsed_start.path.rstrip("/")) or "/"
        return parsed.path.startswith(base)

    def fetch_asset(asset_url: str) -> Path | None:
        asset_url = clean_url(asset_url)
        if asset_url in downloaded:
            return downloaded[asset_url]
        try:
            response = session.get(asset_url, timeout=30)
            response.raise_for_status()
            content_type = response.headers.get("content-type", "")
            target = url_to_local(clone_root, asset_url, content_type)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(response.content)
            downloaded[asset_url] = target
            print(f"  [FILE] {asset_url}")
            return target
        except Exception as exc:
            failures.append((asset_url, str(exc)))
            return None

    while queue and len(visited_pages) < page_limit:
        page_url = clean_url(queue.popleft())
        if page_url in visited_pages:
            continue
        visited_pages.add(page_url)
        try:
            response = session.get(page_url, timeout=30)
            response.raise_for_status()
            content_type = response.headers.get("content-type", "")
            if "text/html" not in content_type:
                fetch_asset(page_url)
                continue
            page_file = url_to_local(clone_root, page_url, content_type)
            downloaded[page_url] = page_file
            soup = BeautifulSoup(response.content, "html.parser")

            for tag, attribute in (
                ("img", "src"),
                ("script", "src"),
                ("link", "href"),
                ("source", "src"),
                ("video", "poster"),
            ):
                for node in soup.find_all(tag):
                    raw = node.get(attribute)
                    if not raw or raw.startswith(("data:", "javascript:", "mailto:", "#")):
                        continue
                    absolute = clean_url(urljoin(page_url, raw))
                    if not valid_http_url(absolute):
                        continue
                    asset_file = fetch_asset(absolute)
                    if asset_file:
                        node[attribute] = relative_link(page_file, asset_file)

            for anchor in soup.find_all("a", href=True):
                raw = anchor.get("href", "")
                if raw.startswith(("javascript:", "mailto:", "tel:", "#")):
                    continue
                absolute = clean_url(urljoin(page_url, raw))
                if not valid_http_url(absolute) or not allowed_page(absolute):
                    continue
                queue.append(absolute)
                destination = url_to_local(clone_root, absolute, "text/html")
                anchor["href"] = relative_link(page_file, destination)

            page_file.parent.mkdir(parents=True, exist_ok=True)
            page_file.write_text(str(soup), encoding="utf-8")
            print(f"[PAGE {len(visited_pages)}/{page_limit}] {page_url}")
        except Exception as exc:
            failures.append((page_url, str(exc)))
            print(f"[FAILED] {page_url}: {exc}")

    print("\n" + "=" * 64)
    print(f"[DONE] HTML pages: {len(visited_pages)}, total saved files: {len(downloaded)}")
    print(f"Destination: {clone_root}")
    if failures:
        print(f"Failed URLs: {len(failures)}")


def read_youtube_urls() -> list[str]:
    print("\nYou can enter multiple URLs separated by commas or spaces.")
    print("Press Enter without typing a URL to use multi-line input mode.")
    print("Or enter @/path/to/youtube-urls.txt to load a large URL list.")
    first = ask("YouTube URL")
    raw_lines: list[str] = []
    if first:
        raw_lines.append(first)
    else:
        print("\nEnter one URL per line. Submit a blank line when finished.")
        index = 1
        while True:
            line = ask(f"URL {index}")
            if not line:
                break
            raw_lines.append(line)
            index += 1

    # A plain TXT file of URLs is convenient for very large batches; avoid
    # treating it as a command to execute. Prefix the path with @.
    if len(raw_lines) == 1 and raw_lines[0].startswith("@"):
        file_path = Path(raw_lines[0][1:].strip().strip('"')).expanduser()
        try:
            raw_lines = read_text_lines(file_path)
            print(f"[INFO] Loaded {len(raw_lines)} URL line(s) from {file_path}")
        except (OSError, ValueError) as exc:
            print(f"[ERROR] Could not read YouTube URL list: {exc}")
            return []
    candidates = re.split(r"[,\s]+", "\n".join(raw_lines).strip())
    urls = []
    for value in candidates:
        if not value or not valid_http_url(value):
            continue
        host = (urlparse(value).hostname or "").lower()
        if host in {"youtube.com", "youtu.be"} or host.endswith(".youtube.com"):
            urls.append(value)
    rejected = len([value for value in candidates if value]) - len(urls)
    if rejected:
        print(f"[INFO] Ignored {rejected} item(s) that were not valid YouTube URLs.")
    return list(dict.fromkeys(urls))


class YoutubeRunStopped(RuntimeError):
    """Raised when repeated YouTube errors trip the large-run circuit breaker."""


class YoutubeRunMonitor:
    """Track completed items and stop a large run after persistent errors."""

    def __init__(
        self,
        error_limit: int = YOUTUBE_ERROR_LIMIT,
        audio_format: str | None = None,
    ) -> None:
        self.error_limit = error_limit
        self.completed = 0
        self.consecutive_errors = 0
        self.stopped = False
        self.stop_message = ""
        self.audio_format = audio_format
        self._conversion_events: dict[str, threading.Event] = {}
        self._conversion_started: dict[str, float] = {}
        self._conversion_owners: dict[str, int] = {}
        self._lock = threading.Lock()

    def progress_hook(self, status: dict) -> None:
        state = status.get("status")
        info = status.get("info_dict") or {}
        label = self._item_label(info)
        if state == "downloading":
            downloaded = status.get("downloaded_bytes") or 0
            total = status.get("total_bytes") or status.get("total_bytes_estimate")
            percent = (downloaded * 100 / total) if total else None
            extras = []
            speed = status.get("speed")
            eta = status.get("eta")
            if speed:
                extras.append(f"{format_bytes(int(speed))}/s")
            if eta is not None:
                minutes, seconds = divmod(max(0, int(eta)), 60)
                extras.append(f"ETA {minutes:02d}:{seconds:02d}")
            suffix = f" | {' | '.join(extras)}" if extras else ""
            print(
                f"\r{green_bold('[DOWNLOAD] ' + progress_text(percent))} - {label}{suffix}   ",
                end="",
                flush=True,
            )
            return
        if state != "finished":
            return
        print(f"\r{green_bold('[DOWNLOAD] ' + progress_text(100))} - {label}{' ' * 18}")
        with self._lock:
            self.completed += 1

    @staticmethod
    def _item_label(info: dict) -> str:
        index = info.get("playlist_index")
        total = info.get("n_entries") or info.get("playlist_count")
        if index and total:
            return f"item {index}/{total}"
        if index:
            return f"item {index}"
        return "current item"

    def _conversion_heartbeat(
        self,
        key: str,
        event: threading.Event,
        label: str,
    ) -> None:
        spinner = "|/-\\"
        step = 0
        while not event.wait(1.0):
            with self._lock:
                started = self._conversion_started.get(key, time.monotonic())
            elapsed = max(0, int(time.monotonic() - started))
            minutes, seconds = divmod(elapsed, 60)
            print(
                f"\r[MP3 CONVERSION] {label} {spinner[step % len(spinner)]} "
                f"working ({minutes:02d}:{seconds:02d} elapsed)   ",
                end="",
                flush=True,
            )
            step += 1

    def postprocessor_hook(self, status: dict) -> None:
        """Show MP3 conversion activity while FFmpeg is working silently."""
        if self.audio_format != "mp3" or status.get("postprocessor") != "ExtractAudio":
            return
        info = status.get("info_dict") or {}
        key = str(info.get("id") or info.get("filepath") or id(info))
        label = self._item_label(info)
        state = status.get("status")
        if state == "started":
            event = threading.Event()
            with self._lock:
                self._conversion_events[key] = event
                self._conversion_started[key] = time.monotonic()
                self._conversion_owners[key] = threading.get_ident()
            print(f"\n{green_bold('[MP3 CONVERSION] ' + progress_text(0))} - {label} | FFmpeg conversion started")
            threading.Thread(
                target=self._conversion_heartbeat,
                args=(key, event, label),
                daemon=True,
            ).start()
        elif state == "finished":
            with self._lock:
                event = self._conversion_events.pop(key, None)
                started = self._conversion_started.pop(key, time.monotonic())
                self._conversion_owners.pop(key, None)
            if event:
                event.set()
            elapsed = max(0, int(time.monotonic() - started))
            minutes, seconds = divmod(elapsed, 60)
            print(
                f"\r{green_bold('[MP3 CONVERSION] ' + progress_text(100))} - {label} | completed "
                f"({minutes:02d}:{seconds:02d}){' ' * 12}"
            )

    def stop_thread_conversions(self) -> None:
        """Stop orphaned activity indicators after a conversion error."""
        owner = threading.get_ident()
        with self._lock:
            keys = [key for key, value in self._conversion_owners.items() if value == owner]
            events = [self._conversion_events.pop(key, None) for key in keys]
            for key in keys:
                self._conversion_started.pop(key, None)
                self._conversion_owners.pop(key, None)
        if any(events):
            for event in events:
                if event:
                    event.set()
            print("\r[MP3 CONVERSION] stopped because conversion did not complete.      ")

    def record_error(self, message: str) -> None:
        with self._lock:
            if self.stopped:
                raise YoutubeRunStopped(self.stop_message)
            self.consecutive_errors += 1
            if self.consecutive_errors >= self.error_limit:
                self.stopped = True
                self.stop_message = (
                    f"Stopped because {self.consecutive_errors} download errors occurred. "
                    "Run xGet again later with the same URL; completed items will be skipped."
                )
                raise YoutubeRunStopped(self.stop_message)


class YoutubeMonitorLogger:
    def __init__(self, monitor: YoutubeRunMonitor) -> None:
        self.monitor = monitor

    def debug(self, message: str) -> None:
        print(message)

    def warning(self, message: str) -> None:
        print(message, file=sys.stderr)

    def error(self, message: str) -> None:
        print(message, file=sys.stderr)
        youtube_403_guidance(message)
        self.monitor.record_error(message)


def youtube_options(
    output: Path,
    audio_format: str | None,
    cookie_file: Path | None,
    monitor: YoutubeRunMonitor | None = None,
) -> dict:
    ffmpeg_available = bool(tool_path("ffmpeg"))
    if audio_format:
        postprocessors = []
        if ffmpeg_available:
            postprocessors = [{
                "key": "FFmpegExtractAudio",
                "preferredcodec": audio_format,
                **({"preferredquality": "192"} if audio_format == "mp3" else {}),
            }]
        format_selector = (
            "bestaudio[ext=m4a]/bestaudio" if audio_format == "m4a"
            else "bestaudio/best"
        )
    else:
        postprocessors = []
        format_selector = (
            "bestvideo[height<=1080]+bestaudio/"
            "best[height<=1080]/best"
            if ffmpeg_available
            else "best[ext=mp4]/best"
        )

    options = {
        "format": format_selector,
        "outtmpl": {
            "default": str(output / "%(title).180B [%(id)s].%(ext)s"),
            "playlist": str(
                output / "%(playlist_title).120B"
                / "%(playlist_index)03d-%(title).150B [%(id)s].%(ext)s"
            ),
        },
        "ignoreerrors": True,
        # yt-dlp counts failed playlist entries itself and skips the rest as
        # soon as the fifth extraction fails. This is the authoritative stop
        # rule for a single large playlist.
        "skip_playlist_after_errors": YOUTUBE_ERROR_LIMIT,
        "continuedl": True,
        "nopart": False,
        # No artificial time delay. A circuit breaker below stops persistent
        # failures after a large run instead of slowing every download.
        "retries": 3,
        "fragment_retries": 3,
        "extractor_retries": 2,
        "concurrent_fragment_downloads": 4,
        # Completed video IDs are recorded so restarting a large playlist
        # skips successful items and continues from the remaining entries.
        "download_archive": str(output / ".xget-youtube-archive.txt"),
        "windowsfilenames": True,
        "noplaylist": False,
        "writethumbnail": False,
        "writesubtitles": False,
        "postprocessors": postprocessors,
        "quiet": True,
        "no_warnings": False,
    }
    deno = tool_path("deno")
    if deno:
        options["js_runtimes"] = {"deno": {"path": deno}}
    if monitor:
        options["progress_hooks"] = [monitor.progress_hook]
        options["postprocessor_hooks"] = [monitor.postprocessor_hook]
        options["logger"] = YoutubeMonitorLogger(monitor)
    if not audio_format and ffmpeg_available:
        options["merge_output_format"] = "mp4"
    if cookie_file and cookie_file.is_file():
        options["cookiefile"] = str(cookie_file)
    return options


def sync_youtube_archive(output: Path) -> tuple[int, Path]:
    """Add IDs found in completed filenames to yt-dlp's download archive."""
    archive = output / ".xget-youtube-archive.txt"
    existing: set[str] = set()
    if archive.is_file():
        existing = {
            line.strip()
            for line in archive.read_text(encoding="utf-8", errors="ignore").splitlines()
            if line.strip()
        }

    completed_extensions = {".mp3", ".m4a", ".mp4", ".mkv", ".opus", ".webm"}
    found: set[str] = set()
    for path in output.rglob("*"):
        if not path.is_file() or path.suffix.lower() not in completed_extensions:
            continue
        for video_id in re.findall(r"\[([A-Za-z0-9_-]{11})\]", path.name):
            found.add(f"youtube {video_id}")

    additions = sorted(found - existing)
    if additions:
        archive.parent.mkdir(parents=True, exist_ok=True)
        with archive.open("a", encoding="utf-8", newline="\n") as handle:
            if archive.stat().st_size and not archive.read_bytes().endswith(b"\n"):
                handle.write("\n")
            handle.write("\n".join(additions) + "\n")
    return len(additions), archive


def download_one_youtube(
    url: str,
    output: Path,
    audio_format: str | None,
    cookie_file: Path | None,
    worker: int,
    monitor: YoutubeRunMonitor | None = None,
) -> tuple[str, bool, str]:
    YoutubeDL = get_youtube_dl()
    if not YoutubeDL:
        return url, False, "The yt_dlp module is not installed."
    print(f"\n[JOB {worker}] Starting download: {url}")
    try:
        with YoutubeDL(youtube_options(output, audio_format, cookie_file, monitor)) as ydl:
            error_code = ydl.download([url])
        if error_code == 0:
            return url, True, "Completed"
        return url, False, f"yt-dlp exit code {error_code}"
    except Exception as exc:
        youtube_403_guidance(str(exc))
        return url, False, str(exc)
    finally:
        if monitor:
            monitor.stop_thread_conversions()


def youtube_download() -> None:
    if not youtube_preflight():
        return
    urls = read_youtube_urls()
    if not urls:
        print("[ERROR] No valid YouTube URL was entered.")
        return
    output = downloads_dir()

    print("\nDownload format")
    print("  1. MP4 video (up to 1080p)")
    print("  2. M4A audio (default)")
    print("  3. MP3 audio")
    mode = ask("Select", "2")
    audio_format = {"2": "m4a", "3": "mp3"}.get(mode)

    cookie_default = Path(__file__).resolve().parent / "cookies.txt"
    cookie_file: Path | None = cookie_default if cookie_default.is_file() else None
    if cookie_file:
        print(f"[INFO] Using cookies.txt: {cookie_file}")

    archived_count, archive_path = sync_youtube_archive(output)
    if archived_count:
        print(f"[INFO] Added {archived_count} existing download(s) to the resume archive.")
    print(f"[INFO] Resume archive: {archive_path}")

    workers = 1
    if len(urls) > 1:
        raw_workers = ask("Concurrent downloads (1-2; 1 recommended)", "1")
        workers = max(1, min(2, int(raw_workers) if raw_workers.isdigit() else 1))
        if workers > 1:
            print("[WARNING] Concurrent YouTube jobs increase the rate-limit risk.")

    monitor = YoutubeRunMonitor(audio_format=audio_format)
    print(f"\nTotal URLs: {len(urls)} / Concurrent jobs: {workers}")
    print(f"Destination: {output}")
    print("Fast mode: artificial request and per-video delays are disabled")
    print(f"Auto-stop: after {monitor.error_limit} download errors")
    results: list[tuple[str, bool, str]] = []
    # Admit no more than 'workers' URLs at a time. Submitting the entire list
    # up front would allow queued jobs to start after the error limit trips.
    with ThreadPoolExecutor(max_workers=workers) as executor:
        next_item = iter(enumerate(urls, 1))
        active = {}

        def submit_one() -> bool:
            if monitor.stopped:
                return False
            try:
                index, url = next(next_item)
            except StopIteration:
                return False
            job = executor.submit(
                download_one_youtube, url, output, audio_format, cookie_file, index, monitor
            )
            active[job] = url
            return True

        for _ in range(workers):
            if not submit_one():
                break
        while active:
            completed_jobs, _ = wait(tuple(active), return_when=FIRST_COMPLETED)
            for future in completed_jobs:
                url = active.pop(future)
                try:
                    result = future.result()
                except Exception as exc:
                    result = (url, False, f"Unexpected worker error: {exc}")
                results.append(result)
            if not monitor.stopped:
                for _ in completed_jobs:
                    submit_one()

    success = sum(1 for _, ok, _ in results if ok)
    print("\n" + "=" * 64)
    print(f"Download results: {success} succeeded / {len(results) - success} failed")
    for url, ok, message in results:
        print(f"  {'[SUCCESS]' if ok else '[FAILED]'} {url}")
        if not ok:
            print(f"         {message}")
    if monitor.stopped:
        print(f"\n[STOPPED] {monitor.stop_message}")


def cleanup_incomplete() -> None:
    target = downloads_dir()
    if not target.is_dir():
        print("[ERROR] The directory was not found.")
        return
    # .aria2 control files are essential for resuming interrupted Torrent jobs.
    # Do not remove them through ordinary cleanup.
    patterns = ("*.part", "*.ytdl", "*.temp", "*.part-Frag*")
    matches: list[Path] = []
    for pattern in patterns:
        matches.extend(Path(item) for item in glob.glob(str(target / "**" / pattern), recursive=True))
    unique_files = sorted({path for path in matches if path.is_file()})
    if not unique_files:
        print("[DONE] No incomplete download files were found.")
        return
    print(f"\nFound {len(unique_files)} incomplete file(s).")
    if ask("Delete these files? (y/N)", "N").lower() != "y":
        print("[CANCELLED] No files were deleted.")
        return
    deleted = 0
    for path in unique_files:
        try:
            path.unlink()
            deleted += 1
            print(f"Deleted: {path}")
        except OSError as exc:
            print(f"Delete failed: {path} ({exc})")
    print(f"[DONE] Deleted {deleted} file(s).")


def torrent_download(selected_source: str | None = None) -> None:
    if selected_source:
        sources = [selected_source]
    else:
        print("\nTorrent source")
        print("  1. Enter Magnet URL(s) with the keyboard")
        print("  2. Enter .torrent file path(s) with the keyboard")
        print("  3. Select one or more .torrent files in a file window")
        source_type = ask("Select", "2")
        if source_type == "1":
            sources = read_sources_from_keyboard("Magnet URL")
        elif source_type == "2":
            sources = read_sources_from_keyboard("Torrent file path")
        elif source_type == "3":
            sources = choose_files(
                "Select Torrent files (Ctrl/Shift selects multiple)",
                [("Torrent files", "*.torrent"), ("All files", "*.*")],
            )
        else:
            print("[ERROR] Invalid Torrent source selection")
            return
    if not sources:
        print("[CANCELLED] No Torrent or Magnet source was entered.")
        return

    resolved_sources: list[str] = []
    for source in dict.fromkeys(sources):
        if valid_magnet_uri(source):
            resolved_sources.append(source)
            continue
        torrent_path = Path(source).expanduser()
        if torrent_path.is_file() and torrent_path.suffix.lower() == ".torrent":
            resolved_sources.append(str(torrent_path.resolve()))
        else:
            print(f"[WARNING] Ignored invalid Torrent source: {source}")
    if not resolved_sources:
        print("[ERROR] No valid Magnet URL or .torrent file remains.")
        return

    # aria2 can process traditional v1 torrents, but v2-only metadata may
    # fail. Avoid a costly download that cannot possibly parse the source.
    source_versions = [
        magnet_version(source) if valid_magnet_uri(source)
        else inspect_torrent_version(Path(source))
        for source in resolved_sources
    ]
    for source, version in zip(resolved_sources, source_versions):
        print(f"[TORRENT] {version.upper()} — {source[:150]}")
    if "invalid" in source_versions:
        print("[ERROR] A .torrent file is malformed or not a real torrent. No job started.")
        return
    if "v2" in source_versions:
        print("[WARNING] BitTorrent v2-only input is not supported by the aria2 backend.")
        print("[INFO] qBittorrent/libtorrent can handle BitTorrent v2.")
        if torrent_engine() == "qbittorrent" or ask("Send these Torrent sources to qBittorrent? (y/N)", "N").lower() == "y":
            handoff_to_qbittorrent(resolved_sources, downloads_dir())
        else:
            print("[CANCELLED] No Torrent job started. Your files were not changed.")
        return
    if "hybrid" in source_versions:
        print("[INFO] Hybrid Torrent found; aria2 may use its v1 compatibility data.")

    if torrent_engine() == "qbittorrent":
        print("[INFO] qBittorrent/libtorrent selected; file transfers will be managed in its window.")
        handoff_to_qbittorrent(resolved_sources, downloads_dir())
        return

    version = aria2_version()
    if version and tuple(map(int, version.split("."))) < ARIA2_RECOMMENDED_VERSION:
        print(f"[WARNING] aria2 {version} is older than the recommended 1.37.0 release.")
        print("[INFO] Menu 13 can refresh the Torrent engine.")
    preferences = torrent_preferences()
    concurrent_default = str(min(preferences["torrent_concurrent"], len(resolved_sources)))
    concurrent_raw = ask("Concurrent Torrent jobs (1-10)", concurrent_default)
    try:
        concurrent = validate_torrent_setting("torrent_concurrent", concurrent_raw)
    except ValueError as exc:
        print(f"[ERROR] {exc}")
        return
    output = downloads_dir()
    command = aria2_base(output)
    if not command:
        return

    selected_files: str | None = None
    if len(resolved_sources) == 1 and resolved_sources[0].lower().endswith(".torrent"):
        if torrent_file_preview(command[0], resolved_sources[0]):
            print("[INFO] To download only certain files, enter their INDEX numbers above.")
            try:
                selected_files = parse_torrent_file_selection(ask("File indexes (Enter = all)", ""))
            except ValueError as exc:
                print(f"[ERROR] {exc}. Download was cancelled.")
                return
    elif len(resolved_sources) == 1 and valid_magnet_uri(resolved_sources[0]):
        print("[INFO] Magnet file selection needs metadata first. All files are selected.")
        print("[INFO] Fetched Magnet metadata will be saved for reuse when available.")
    else:
        print("[INFO] Batch mode: downloading all files in each Torrent.")
        print("[INFO] For selective download, open a single .torrent file.")

    command = add_torrent_options(
        command, resolved_sources, concurrent, output,
        preferences=preferences, selected_files=selected_files,
    )
    print(f"[INFO] Torrent sources: {len(resolved_sources)} / Concurrent jobs: {concurrent}")
    print("[INFO] Existing files are hash-checked; missing/damaged data can be resumed.")
    print(f"[INFO] Download cap: {preferences['torrent_download_limit']} | Upload cap: {preferences['torrent_upload_limit']}")
    print(f"[INFO] Seed time: {preferences['torrent_seed_time']} min | Ratio: {preferences['torrent_seed_ratio']}")
    print(f"[INFO] aria2 log: {output / 'xget-aria2.log'}")
    timeout = torrent_idle_timeout()
    print(f"[INFO] No-transfer timeout: {timeout}s" if timeout else "[INFO] Inactivity timeout disabled.")
    print("[INFO] CN = peer connections; SD = seeders. 0B/s over several minutes may mean no accessible seeders.")
    print("[INFO] Press Ctrl+C to stop; use the same Torrent/Magnet and folder to resume later.")
    if not run(command, torrent_job=True):
        aria2_torrent_guidance(output / "xget-aria2.log")


def resume_session() -> None:
    raw = choose_file(
        "Select an xGet session file",
        [
            ("xGet session", "xget.session"),
            ("Session files", "*.session"),
            ("Torrent files", "*.torrent"),
            ("All files", "*.*"),
        ],
    )
    if not raw:
        return
    session = Path(raw).expanduser().resolve()
    if not session.is_file():
        print("[ERROR] The session file was not found.")
        return
    if session.suffix.lower() == ".torrent":
        print("[INFO] Torrent file detected. Opening the Torrent downloader.")
        torrent_download(str(session))
        return
    try:
        urls = read_text_lines(session)
    except (OSError, ValueError) as exc:
        print(f"[ERROR] {exc}")
        return
    if not urls:
        print("[ERROR] The selected session file is empty.")
        return
    batch_http_download(urls, downloads_dir(), session)


def diagnostics() -> None:
    print(f"\n{APP_NAME} {VERSION} dependency status")
    for name, purpose in (
        ("aria2c", "Torrent and Magnet downloads"),
        ("ffmpeg", "video and audio merging/conversion"),
        ("deno", "YouTube JavaScript challenge solving"),
    ):
        path = tool_path(name)
        print(f"  {'[OK]' if path else '[MISSING]'} {name:<8} {purpose}")
        if path:
            print(f"           {path}")
            if name == "aria2c":
                version = aria2_version(path)
                print(f"           aria2 version: {version or 'unknown'}")
                if version and tuple(map(int, version.split('.'))) < ARIA2_RECOMMENDED_VERSION:
                    print("           [WARNING] Older than recommended 1.37.0; use menu 13 to refresh.")
    print(f"  {'[OK]' if find_qbittorrent() else '[OPTIONAL]'} qBittorrent  Modern libtorrent backend")
    print(f"  [INFO] Torrent engine: {torrent_engine()} (menu 12 changes it)")
    print(f"  [INFO] Inactivity stop: {torrent_idle_timeout()} seconds")
    try:
        import yt_dlp
        from yt_dlp.version import __version__ as ytdlp_version

        print(f"  [OK] yt_dlp   YouTube Python module ({ytdlp_version})")
    except (ImportError, AttributeError):
        print("  [MISSING] yt_dlp   YouTube Python module")
    try:
        ejs_version = importlib.metadata.version("yt-dlp-ejs")
        print(f"  [OK] yt-dlp-ejs  YouTube challenge scripts ({ejs_version})")
    except importlib.metadata.PackageNotFoundError:
        print("  [MISSING] yt-dlp-ejs  Run menu 9: Refresh YouTube components")
    try:
        import requests
        from bs4 import BeautifulSoup  # noqa: F401

        print(f"  [OK] requests  website mirror module ({requests.__version__})")
    except ImportError:
        print("  [MISSING] requests/bs4 website mirror modules")


def youtube_refresh_pip_command() -> list[str]:
    return [
        sys.executable,
        "-m",
        "pip",
        "install",
        "--upgrade",
        "--pre",
        "yt-dlp[default]",
        "yt-dlp-ejs",
    ]


def make_tool_available(path: str) -> None:
    """Expose a newly installed executable to child processes in this run."""
    directory = str(Path(path).resolve().parent)
    current = os.environ.get("PATH", "")
    entries = current.split(os.pathsep) if current else []
    if directory not in entries:
        os.environ["PATH"] = directory + (os.pathsep + current if current else "")


def refresh_deno() -> bool:
    """Install or update Deno without touching cookies or download state."""
    deno = tool_path("deno")
    if deno:
        make_tool_available(deno)
        print(f"[INFO] Updating Deno: {deno}")
        if run([deno, "upgrade"]):
            version = deno_version(deno)
            if version and tuple(map(int, version.split("."))) >= DENO_MIN_VERSION:
                return True
        if os.name == "nt":
            return False

    if os.name == "nt":
        winget = tool_path("winget")
        if not winget:
            print("[ERROR] Deno is missing and winget is unavailable.")
            print("Install Microsoft App Installer, then run YouTube Refresh again.")
            return False
        print("[INFO] Deno is missing. Installing it with winget...")
        installed = run([
            winget,
            "install",
            "--id",
            "DenoLand.Deno",
            "--exact",
            "--accept-source-agreements",
            "--accept-package-agreements",
            "--silent",
        ])
        if installed:
            deno = tool_path("deno")
            if deno:
                make_tool_available(deno)
            else:
                print("[INFO] Reopen xGet once so Windows can load the new Deno path.")
        return installed

    # Use a user-owned installation even when a system binary cannot upgrade.
    import tempfile
    from urllib.request import urlopen
    try:
        with urlopen("https://deno.land/install.sh", timeout=30) as response:
            script = response.read()
        with tempfile.TemporaryDirectory() as directory:
            installer = Path(directory) / "install-deno.sh"
            installer.write_bytes(script)
            env = dict(os.environ, DENO_INSTALL=str(Path.home() / ".deno"))
            result = subprocess.run(["sh", str(installer), "--no-modify-path"], env=env)
        local = Path.home() / ".deno/bin/deno"
        version = deno_version(str(local))
        if result.returncode == 0 and version and tuple(map(int, version.split("."))) >= DENO_MIN_VERSION:
            make_tool_available(str(local))
            return True
    except (OSError, ValueError) as exc:
        print(f"[ERROR] Deno installation failed: {exc}")
    return False


def refresh_youtube_components() -> None:
    print("\nYouTube Refresh")
    print("  - Installs or updates Deno")
    print("  - Updates yt-dlp Nightly and yt-dlp-ejs")
    print("  - Does NOT change cookies.txt")
    print("  - Does NOT change downloads or the resume archive")
    if ask("Run YouTube Refresh now? (y/N)", "N").lower() != "y":
        print("[CANCELLED] Nothing was changed.")
        return

    cookie_path = APP_DIR / "cookies.txt"
    cookie_before = cookie_path.read_bytes() if cookie_path.is_file() else None
    deno_ok = refresh_deno()

    print("\n[INFO] Updating yt-dlp Nightly and EJS challenge scripts...")
    ytdlp_ok = run(youtube_refresh_pip_command())

    cookie_after = cookie_path.read_bytes() if cookie_path.is_file() else None
    if cookie_before != cookie_after:
        print("[ERROR] cookies.txt changed unexpectedly. Restore it from your backup.")
    else:
        print("[OK] cookies.txt was not changed.")

    ready = youtube_preflight()
    if deno_ok and ytdlp_ok and ready:
        print("\n[DONE] YouTube Refresh completed successfully.")
        print("Return to the menu and retry the same URL.")
    elif ytdlp_ok:
        print("\n[PARTIAL] Components were updated, but the environment is not ready. See diagnostics above.")
    else:
        print("\n[FAILED] YouTube Refresh could not be completed.")


def menu() -> int:
    actions = {
        "1": direct_download,
        "2": url_list_download,
        "3": website_clone,
        "4": youtube_download,
        "5": torrent_download,
        "6": resume_session,
        "7": diagnostics,
        "8": cleanup_incomplete,
        "9": refresh_youtube_components,
        "10": set_storage_locations,
        "11": configure_torrent_preferences,
        "12": configure_torrent_engine,
        "13": refresh_torrent_engine,
    }
    while True:
        clear()
        print("=" * 64)
        print(f"  {APP_NAME} {VERSION} - Integrated Terminal Downloader")
        print("=" * 64)
        print(f"  Download folder: {configured_path('download_dir', default_download_dir())}")
        print(f"  Mirror folder  : {configured_path('mirror_dir', default_home_dir())}")
        print("-" * 64)
        print("  1. Download a direct HTTP/HTTPS file")
        print("  2. Download files from a URL list")
        print("  3. Mirror a web page or website")
        print("  4. Download YouTube video or audio")
        print("  5. Download a Torrent or Magnet link")
        print("  6. Resume an interrupted URL-list download")
        print("  7. Check dependency status")
        print("  8. Clean incomplete download files")
        print("  9. Refresh YouTube components (manual)")
        print(" 10. Set storage locations")
        print(" 11. Set Torrent preferences (limits, seeding, peers)")
        print(" 12. Choose Torrent engine (aria2 / qBittorrent)")
        print(" 13. Refresh Torrent engine (manual)")
        print("  0. Exit")
        print("=" * 64)
        choice = ask("Select a menu option")
        if choice == "0":
            return 0
        action = actions.get(choice)
        if not action:
            print("[ERROR] Select a valid menu number.")
        else:
            try:
                action()
            except KeyboardInterrupt:
                print("\n[STOPPED] The operation was cancelled by the user.")
            except Exception as exc:
                print(f"\n[ERROR] The operation could not be completed: {exc}")
        pause()


def main() -> int:
    parser = argparse.ArgumentParser(description="xGet terminal download manager")
    parser.add_argument("--version", action="version", version=f"%(prog)s {VERSION}")
    parser.add_argument("--check", action="store_true", help="check dependency status")
    args = parser.parse_args()
    if args.check:
        diagnostics()
        return 0
    return menu()


if __name__ == "__main__":
    raise SystemExit(main())
