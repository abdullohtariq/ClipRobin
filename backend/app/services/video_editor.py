import logging
import os
import re
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from app.services.ass_captions import generate_ass_subtitles, stage_caption_fonts
from app.services.caption_styles import get_caption_animation, get_caption_style
from app.services.process_utils import get_no_window_subprocess_kwargs

logger = logging.getLogger(__name__)

_ASS_FILTER_SUPPORT: dict[str, bool] = {}
_AUDIO_STREAM_CACHE: dict[tuple[str, int, int], bool] = {}
_VIDEO_DURATION_CACHE: dict[tuple[str, int, int], float] = {}
_PROBE_CACHE_LOCK = threading.Lock()


def _file_stat_key(path: Path) -> tuple[str, int, int] | None:
    try:
        resolved = path.resolve()
        st = resolved.stat()
        return (str(resolved), st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def _detect_letterbox_vertical_crop(
    source_path: Path,
    start_time: float,
    end_time: float,
    crop_w: int,
    crop_h: int,
    ffmpeg_path: str,
) -> tuple[int, int, int, int]:
    """Detect burned-in top/bottom letterbox bars in a 16:9 segment for true_9_16 mode.

    Returns (adjusted_crop_w, adjusted_crop_h, y_offset, x_inset).
    """
    try:
        if not source_path.is_file() or source_path.stat().st_size < 100_000:
            return crop_w, crop_h, 0, 0
        sample_ts = max(0.0, start_time + min(1.5, (end_time - start_time) * 0.5))
        cmd = [
            ffmpeg_path,
            "-hide_banner",
            "-ss", f"{sample_ts:.2f}",
            "-i", str(source_path),
            "-t", "0.8",
            "-an",
            "-vf", "cropdetect=24:2:0",
            "-f", "null",
            "-",
        ]
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=5,
            **get_no_window_subprocess_kwargs(),
        )
        matches = re.findall(r"crop=(\d+):(\d+):(\d+):(\d+)", proc.stderr or "")
        if not matches:
            return crop_w, crop_h, 0, 0
        _, h_str, _, y_str = matches[-1]
        active_h = int(h_str)
        active_y = int(y_str)
        bottom_bar = crop_h - (active_y + active_h)
        if (
            active_y >= 16
            and bottom_bar >= 16
            and int(crop_h * 0.65) <= active_h <= int(crop_h * 0.94)
        ):
            new_h = active_h - (active_h % 2)
            new_w = int(round(new_h * 9 / 16))
            new_w = new_w - (new_w % 2)
            x_inset = max(0, (crop_w - new_w) // 2)
            return new_w, new_h, active_y, x_inset
    except Exception:
        pass
    return crop_w, crop_h, 0, 0


def has_ass_filter(ffmpeg_path: str | None = None) -> bool:
    """Check if the provided FFmpeg binary supports the libass 'ass' filter."""
    try:
        path = ffmpeg_path or find_ffmpeg()
        if not path:
            return False
        if path in _ASS_FILTER_SUPPORT:
            return _ASS_FILTER_SUPPORT[path]

        result = subprocess.run(
            [path, "-filters"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=5,
            **get_no_window_subprocess_kwargs(),
        )
        supported = False
        for line in result.stdout.splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[1] == "ass":
                supported = True
                break
        _ASS_FILTER_SUPPORT[path] = supported
        return supported
    except Exception as error:
        logger.warning("Could not detect FFmpeg filters: %s", error)
        return False


def _generate_rounded_corner_mask(
    destination_directory: Path,
    size: int | None = None,
    width: int = 660,
    height: int = 660,
    radius: int = 36,
    filename: str = "rounded-mask.png",
) -> Path:
    if size is not None:
        width = size
        height = size
    mask_file = destination_directory / filename
    cache_dir = Path(tempfile.gettempdir()) / "cliprobin_masks"
    cached_mask = cache_dir / f"mask_{width}x{height}_r{radius}.png"

    try:
        if cached_mask.is_file() and cached_mask.stat().st_size > 0:
            mask_file.unlink(missing_ok=True)
            try:
                os.link(cached_mask, mask_file)
            except OSError:
                shutil.copyfile(cached_mask, mask_file)
            return mask_file
    except OSError:
        pass

    scale = 4
    high_w = width * scale
    high_h = height * scale
    high_radius = radius * scale
    img = Image.new("L", (high_w, high_h), 0)
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle((0, 0, high_w, high_h), radius=high_radius, fill=255)
    img = img.resize((width, height), Image.Resampling.LANCZOS)
    img.save(mask_file)

    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
        tmp_cached = cache_dir / f"mask_{width}x{height}_r{radius}.{os.getpid()}.{threading.get_ident()}.tmp.png"
        shutil.copyfile(mask_file, tmp_cached)
        os.replace(tmp_cached, cached_mask)
    except OSError:
        pass

    return mask_file


class VideoEditorError(Exception):
    """Raised when FFmpeg cannot create a clip."""


class ClipGenerationCancelled(Exception):
    """Raised when clip rendering is cancelled by the user."""


def _prepend_to_path(folder: Path | str) -> None:
    folder_str = str(folder)
    current_path = os.environ.get("PATH", "")
    paths = current_path.split(os.pathsep) if current_path else []
    if folder_str not in paths:
        os.environ["PATH"] = folder_str + (os.pathsep + current_path if current_path else "")


def _auto_download_ffmpeg() -> str | None:
    """Download standalone static FFmpeg essentials on Windows if missing entirely."""
    if os.name != "nt":
        return None

    target_dir = Path(os.environ.get("LOCALAPPDATA", Path.home() / ".cliprobin")) / "ClipRobin" / "bin"
    target_ffmpeg = target_dir / "ffmpeg.exe"
    target_ffprobe = target_dir / "ffprobe.exe"
    if target_ffmpeg.is_file() and target_ffmpeg.stat().st_size > 1_000_000:
        _prepend_to_path(target_dir)
        return str(target_ffmpeg)

    target_dir.mkdir(parents=True, exist_ok=True)
    urls = [
        "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip",
        "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-gpl.zip",
    ]

    import urllib.request
    import zipfile

    for url in urls:
        try:
            logger.info("Attempting to download FFmpeg static build from %s...", url)
            with tempfile.NamedTemporaryFile(delete=False, suffix=".zip") as tmp:
                tmp_path = Path(tmp.name)
            req = urllib.request.Request(url, headers={"User-Agent": "ClipRobin/1.0"})
            with urllib.request.urlopen(req, timeout=90) as response, open(tmp_path, "wb") as out:
                shutil.copyfileobj(response, out)

            with zipfile.ZipFile(tmp_path) as z:
                for name in z.namelist():
                    norm = name.replace("\\", "/").lower()
                    if norm.endswith("/ffmpeg.exe") or norm == "ffmpeg.exe":
                        with z.open(name) as src, open(target_ffmpeg, "wb") as dst:
                            shutil.copyfileobj(src, dst)
                    elif norm.endswith("/ffprobe.exe") or norm == "ffprobe.exe":
                        with z.open(name) as src, open(target_ffprobe, "wb") as dst:
                            shutil.copyfileobj(src, dst)

            tmp_path.unlink(missing_ok=True)

            if target_ffmpeg.is_file() and target_ffmpeg.stat().st_size > 1_000_000:
                _prepend_to_path(target_dir)
                logger.info("Successfully installed static FFmpeg to %s", target_ffmpeg)
                return str(target_ffmpeg)
        except Exception as exc:
            logger.warning("Failed downloading FFmpeg from %s: %s", url, exc)
            continue

    return None


def find_ffmpeg(auto_download: bool = True) -> str:
    # 1. System PATH
    executable = shutil.which("ffmpeg")
    if executable:
        _prepend_to_path(Path(executable).parent)
        return executable

    # 2. Explicit environment variables
    for env_var in ("CLIPROBIN_FFMPEG_PATH", "FFMPEG_PATH"):
        candidate = os.environ.get(env_var)
        if candidate and Path(candidate).is_file():
            _prepend_to_path(Path(candidate).parent)
            return candidate

    for env_var in ("CLIPROBIN_FFMPEG_DIR", "CLIPROBIN_RESOURCE_DIR"):
        candidate_dir = os.environ.get(env_var)
        if candidate_dir:
            p = Path(candidate_dir)
            for sub in (p, p / "bin", p / "resources" / "bin"):
                cand = sub / ("ffmpeg.exe" if os.name == "nt" else "ffmpeg")
                if cand.is_file():
                    _prepend_to_path(cand.parent)
                    return str(cand)

    # 3. Bundled executable / PyInstaller paths
    import sys
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        p = Path(meipass)
        for cand in (p / "bin" / "ffmpeg.exe", p / "ffmpeg.exe"):
            if cand.is_file():
                _prepend_to_path(cand.parent)
                return str(cand)

    exe_parent = Path(sys.executable).parent
    for sub in (exe_parent, exe_parent / "bin", exe_parent / "resources" / "bin"):
        cand = sub / ("ffmpeg.exe" if os.name == "nt" else "ffmpeg")
        if cand.is_file():
            _prepend_to_path(cand.parent)
            return str(cand)

    # 4. Project workspace directory paths
    current_file = Path(__file__).resolve()
    backend_bin = current_file.parents[2] / "bin" / ("ffmpeg.exe" if os.name == "nt" else "ffmpeg")
    if backend_bin.is_file():
        _prepend_to_path(backend_bin.parent)
        return str(backend_bin)

    cwd_bin = Path.cwd() / "backend" / "bin" / ("ffmpeg.exe" if os.name == "nt" else "ffmpeg")
    if cwd_bin.is_file():
        _prepend_to_path(cwd_bin.parent)
        return str(cwd_bin)

    # 5. LocalAppData ClipRobin bin
    local_app_bin = Path(os.environ.get("LOCALAPPDATA", Path.home() / ".cliprobin")) / "ClipRobin" / "bin" / ("ffmpeg.exe" if os.name == "nt" else "ffmpeg")
    if local_app_bin.is_file():
        _prepend_to_path(local_app_bin.parent)
        return str(local_app_bin)

    # 6. Package managers & common locations on Windows
    if os.name == "nt":
        winget_packages = Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WinGet" / "Packages"
        if winget_packages.is_dir():
            for match in winget_packages.glob("Gyan.FFmpeg*/**/ffmpeg.exe"):
                if match.is_file():
                    _prepend_to_path(match.parent)
                    return str(match)

        common_candidates = [
            Path("C:/ProgramData/chocolatey/bin/ffmpeg.exe"),
            Path.home() / "scoop" / "shims" / "ffmpeg.exe",
            Path.home() / "scoop" / "apps" / "ffmpeg" / "current" / "bin" / "ffmpeg.exe",
            Path("C:/Program Files/ffmpeg/bin/ffmpeg.exe"),
            Path("C:/Program Files (x86)/ffmpeg/bin/ffmpeg.exe"),
            Path("C:/ffmpeg/bin/ffmpeg.exe"),
        ]
        for candidate in common_candidates:
            if candidate.is_file():
                _prepend_to_path(candidate.parent)
                return str(candidate)

    # 7. Common Unix paths
    if os.name != "nt":
        for unix_cand in (Path("/usr/local/bin/ffmpeg"), Path("/opt/homebrew/bin/ffmpeg"), Path("/usr/bin/ffmpeg")):
            if unix_cand.is_file():
                _prepend_to_path(unix_cand.parent)
                return str(unix_cand)

    # 8. Auto-download static build if missing
    if auto_download:
        downloaded = _auto_download_ffmpeg()
        if downloaded:
            return downloaded

    raise VideoEditorError(
        "FFmpeg was not found. Install FFmpeg and restart the backend."
    )


def find_ffprobe(ffmpeg_path: str | None = None) -> str | None:
    """Find ffprobe binary if available."""
    executable = shutil.which("ffprobe")
    if executable:
        return executable

    if ffmpeg_path:
        cand = Path(ffmpeg_path).with_name("ffprobe.exe" if os.name == "nt" else "ffprobe")
        if cand.is_file():
            return str(cand)

    try:
        ff = find_ffmpeg(auto_download=False)
        cand = Path(ff).with_name("ffprobe.exe" if os.name == "nt" else "ffprobe")
        if cand.is_file():
            return str(cand)
    except Exception:
        pass

    if os.name == "nt":
        winget_packages = Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WinGet" / "Packages"
        if winget_packages.is_dir():
            for match in winget_packages.glob("Gyan.FFmpeg*/**/ffprobe.exe"):
                if match.is_file():
                    return str(match)

    return None


def has_audio_stream(source_path: Path, ffmpeg_path: str | None = None) -> bool:
    stat_key = _file_stat_key(source_path)
    if stat_key is not None:
        with _PROBE_CACHE_LOCK:
            if stat_key in _AUDIO_STREAM_CACHE:
                return _AUDIO_STREAM_CACHE[stat_key]

    resolved_ffmpeg = ffmpeg_path
    if resolved_ffmpeg is None:
        try:
            resolved_ffmpeg = find_ffmpeg()
        except VideoEditorError:
            resolved_ffmpeg = None

    ffprobe_path = find_ffprobe(resolved_ffmpeg)
    detected: bool | None = None
    if ffprobe_path:
        try:
            probe_res = subprocess.run(
                [
                    ffprobe_path,
                    "-v", "error",
                    "-select_streams", "a",
                    "-show_entries", "stream=index",
                    "-of", "csv=p=0",
                    str(source_path),
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                timeout=5,
                **get_no_window_subprocess_kwargs(),
            )
            if probe_res.returncode == 0:
                detected = bool(probe_res.stdout.strip())
        except Exception:
            detected = None

    if detected is None and resolved_ffmpeg:
        try:
            result = subprocess.run(
                [resolved_ffmpeg, "-i", str(source_path)],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                timeout=5,
                **get_no_window_subprocess_kwargs(),
            )
            detected = "Audio:" in result.stderr
        except Exception:
            detected = True
    elif detected is None:
        detected = True

    if stat_key is not None:
        with _PROBE_CACHE_LOCK:
            if len(_AUDIO_STREAM_CACHE) > 256:
                _AUDIO_STREAM_CACHE.clear()
            _AUDIO_STREAM_CACHE[stat_key] = detected
    return detected


def probe_video_duration(source_path: Path, ffmpeg_path: str | None = None) -> float:
    """Probe the duration of a video in seconds using ffprobe or ffmpeg."""
    stat_key = _file_stat_key(source_path)
    if stat_key is not None:
        with _PROBE_CACHE_LOCK:
            if stat_key in _VIDEO_DURATION_CACHE:
                return _VIDEO_DURATION_CACHE[stat_key]

    ffprobe_path = find_ffprobe(ffmpeg_path)
    duration = 0.0

    if ffprobe_path:
        try:
            cmd = [
                ffprobe_path,
                "-v", "error",
                "-show_entries", "format=duration",
                "-of", "json",
                str(source_path),
            ]
            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=10,
                **get_no_window_subprocess_kwargs(),
            )
            if result.returncode == 0:
                import json
                data = json.loads(result.stdout)
                dur = float(data.get("format", {}).get("duration", 0))
                if dur > 0:
                    duration = dur
        except Exception as e:
            logger.warning("ffprobe duration check failed: %s", e)

    if duration <= 0:
        # Fallback to ffmpeg -i inspection
        ff_exec = ffmpeg_path or shutil.which("ffmpeg") or "ffmpeg"
        try:
            res = subprocess.run(
                [ff_exec, "-i", str(source_path)],
                capture_output=True,
                text=True,
                timeout=10,
                **get_no_window_subprocess_kwargs(),
            )
            import re
            match = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", res.stderr)
            if match:
                h, m, s = float(match.group(1)), float(match.group(2)), float(match.group(3))
                duration = h * 3600.0 + m * 60.0 + s
        except Exception:
            pass

    if duration > 0 and stat_key is not None:
        with _PROBE_CACHE_LOCK:
            if len(_VIDEO_DURATION_CACHE) > 256:
                _VIDEO_DURATION_CACHE.clear()
            _VIDEO_DURATION_CACHE[stat_key] = duration

    return duration


get_media_duration = probe_video_duration


def _resolve_watermark_coords(position: str = "top_right") -> tuple[str, str]:
    pos = (position or "top_right").lower().strip()
    if pos == "top_left":
        return "44", "round(H*0.06)"
    elif pos == "bottom_right":
        return "W-w-44", "H-h-round(H*0.06)"
    elif pos == "bottom_left":
        return "44", "H-h-round(H*0.06)"
    elif pos == "center":
        return "(W-w)/2", "(H-h)/2"
    else:  # top_right
        return "W-w-44", "round(H*0.06)"


def find_watermark_file(custom_path: str | Path | None = None) -> Path | None:
    if custom_path:
        cp = Path(custom_path)
        if cp.is_file():
            return cp.resolve()

    # Check for custom uploaded watermark in persistent user data directory
    custom_dirs: list[Path] = []
    try:
        from app.routes.watermark import get_watermarks_dir
        custom_dirs.append(get_watermarks_dir())
    except Exception:
        pass
    legacy_custom_dir = Path(__file__).resolve().parents[2] / "data" / "watermarks"
    if legacy_custom_dir not in custom_dirs:
        custom_dirs.append(legacy_custom_dir)

    for custom_dir in custom_dirs:
        if custom_dir.is_dir():
            for ext in [".png", ".jpg", ".jpeg", ".webp"]:
                custom_candidate = custom_dir / f"custom_watermark{ext}"
                if custom_candidate.is_file() and custom_candidate.stat().st_size > 0:
                    return custom_candidate.resolve()

    env_path = os.environ.get("CLIPROBIN_WATERMARK_PATH")
    if env_path and Path(env_path).is_file():
        return Path(env_path).resolve()

    # Support PyInstaller frozen bundle
    import sys
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        meipass = Path(sys._MEIPASS)
        meipass_candidates = [
            meipass / "assets" / "clip_robin_watermark.png",
            meipass / "clip_robin_watermark.png",
            meipass / "assets" / "watermark.png",
            meipass / "watermark.png",
        ]
        for candidate in meipass_candidates:
            if candidate.is_file():
                return candidate.resolve()

    root = Path(__file__).resolve().parents[3]
    backend_assets = Path(__file__).resolve().parents[2] / "assets"
    candidates = [
        root / "clip_robin_watermark.png",
        backend_assets / "clip_robin_watermark.png",
        root / "watermark.png",
        root / "frontend" / "public" / "watermark.png",
        Path("clip_robin_watermark.png").resolve(),
        Path("watermark.png").resolve(),
    ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate.resolve()
    return None


def _copy_font_file(destination_directory: Path) -> str | None:
    if os.name == "nt":
        windows_dir = Path(os.environ.get("SystemRoot", r"C:\Windows"))
        candidates = [
            windows_dir / "Fonts" / "segoeuib.ttf",
            windows_dir / "Fonts" / "arialbd.ttf",
            windows_dir / "Fonts" / "segoeui.ttf",
            windows_dir / "Fonts" / "arial.ttf",
        ]
    else:
        candidates = [
            Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
            Path("/usr/share/fonts/truetype/liberation2/LiberationSans-Bold.ttf"),
            Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
            Path("/usr/share/fonts/truetype/liberation2/LiberationSans-Regular.ttf"),
        ]

    for candidate in candidates:
        if candidate.is_file():
            font_file = destination_directory / "subtitle-font.ttf"
            font_file.unlink(missing_ok=True)
            try:
                os.link(candidate, font_file)
            except OSError:
                shutil.copyfile(candidate, font_file)
            return font_file.name
    return None


def _layout_subtitle_words(
    segment: dict[str, object],
    start_time: float,
    end_time: float,
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    max_width: float,
) -> list[dict[str, object]]:
    segment_start = max(start_time, float(segment.get("start", start_time)))
    segment_end = min(end_time, float(segment.get("end", end_time)))
    if segment_end <= segment_start:
        return []

    source_words = segment.get("words")
    timed_words = (
        [
            word
            for word in source_words
            if isinstance(word, dict)
            and isinstance(word.get("start"), (int, float))
            and isinstance(word.get("end"), (int, float))
            and isinstance(word.get("text"), str)
            and word["text"].strip()
        ]
        if isinstance(source_words, list)
        else []
    )
    if timed_words:
        caption_words = [
            {
                "text": word["text"].strip(),
                "start": max(segment_start, float(word["start"])),
                "end": min(segment_end, float(word["end"])),
            }
            for word in timed_words
            if float(word["end"]) > segment_start
            and float(word["start"]) < segment_end
        ]
    else:
        text = str(segment.get("text", "")).strip()
        fallback_words = text.split()
        word_duration = (segment_end - segment_start) / max(len(fallback_words), 1)
        caption_words = [
            {
                "text": word,
                "start": segment_start + index * word_duration,
                "end": segment_start + (index + 1) * word_duration,
            }
            for index, word in enumerate(fallback_words)
        ]

    lines: list[dict[str, object]] = []
    line_words: list[dict[str, object]] = []
    line_width = 0.0
    space_width = float(font.getlength(" "))
    for word in caption_words:
        if word["end"] <= word["start"]:
            continue
        word_width = float(font.getlength(word["text"]))
        next_width = line_width + (space_width if line_words else 0.0) + word_width
        if line_words and (len(line_words) >= 2 or next_width > max_width):
            lines.append({"words": line_words, "width": line_width})
            line_words = []
            line_width = 0.0
        word_x = line_width + (space_width if line_words else 0.0)
        line_words.append({**word, "x": word_x, "width": word_width})
        line_width = word_x + word_width

    if line_words:
        lines.append({"words": line_words, "width": line_width})
    return lines


_LEGACY_DRAWTEXT_PROFILES: dict[str, tuple[bool, int, int, str, str, int]] = {
    "bold_emerald": (
        True,
        36,
        8,
        "fontsize=36:fontcolor=white:borderw=4:bordercolor=black@0.95:shadowcolor=black@0.85:shadowx=3:shadowy=3",
        "0x10b981",
        4,
    ),
    "robin": (
        True,
        36,
        8,
        "fontsize=36:fontcolor=white:borderw=4:bordercolor=black@0.95:shadowcolor=black@0.85:shadowx=3:shadowy=3",
        "0x34d399",
        4,
    ),
    "punch": (
        True,
        38,
        8,
        "fontsize=38:fontcolor=white:borderw=4:bordercolor=black@0.95:shadowcolor=black@0.9:shadowx=3:shadowy=3",
        "0xf7c204",
        4,
    ),
    "clean_gold": (
        False,
        33,
        5,
        "fontsize=33:fontcolor=white:borderw=2:bordercolor=black@0.85:shadowcolor=black@0.7:shadowx=2:shadowy=2",
        "0xfbbf24",
        2,
    ),
    "clean": (
        False,
        33,
        4,
        "fontsize=33:fontcolor=0xcccccc:borderw=2:bordercolor=black@0.85:shadowcolor=black@0.7:shadowx=2:shadowy=2",
        "white",
        2,
    ),
    "pill": (
        False,
        34,
        6,
        "fontsize=34:fontcolor=white:borderw=3:bordercolor=black@0.95:shadowcolor=black@0.85:shadowx=2:shadowy=2:box=1:boxcolor=black@0.65:boxborderw=10",
        "0x34d399",
        3,
    ),
    "karaoke": (
        False,
        35,
        6,
        "fontsize=35:fontcolor=0x999999:borderw=3:bordercolor=black@0.95:shadowcolor=black@0.85:shadowx=2:shadowy=2",
        "0x34d399",
        3,
    ),
    "classic": (
        False,
        34,
        7,
        "fontsize=34:fontcolor=white:borderw=3:bordercolor=black@0.95:shadowcolor=black@0.9:shadowx=2:shadowy=2:box=1:boxcolor=black@0.55:boxborderw=10",
        "yellow",
        3,
    ),
}


def _to_ffmpeg_color(hex_color: str) -> str:
    return f"0x{hex_color.lstrip('#').lower()}"


def _drawtext_style_profile(style: str) -> tuple[bool, int, int, str, str, int]:
    """Return drawtext (uppercase, font_size, pop_delta, base_fragment, highlight_color, highlight_borderw)."""
    normalized = (style or "classic").lower().strip()
    if normalized in _LEGACY_DRAWTEXT_PROFILES:
        return _LEGACY_DRAWTEXT_PROFILES[normalized]

    try:
        style_def = get_caption_style(normalized)
    except ValueError:
        return _LEGACY_DRAWTEXT_PROFILES["classic"]

    uppercase = style_def.text_case == "upper"
    font_size = max(30, min(40, round(style_def.font_size * 0.66)))
    pop_font_delta = 7 if uppercase else 5
    primary = _to_ffmpeg_color(style_def.primary_color)
    accent = _to_ffmpeg_color(style_def.accent_color or style_def.primary_color)
    border_w = 0 if style_def.border_style == 3 else max(2, min(5, style_def.outline_width))
    border_color = _to_ffmpeg_color(style_def.outline_color)
    shadow_color = _to_ffmpeg_color(style_def.shadow_color)
    shadow_d = max(0, style_def.shadow_depth)
    base_parts = [
        f"fontsize={font_size}",
        f"fontcolor={primary}",
        f"borderw={border_w}",
        f"bordercolor={border_color}@0.95",
        f"shadowcolor={shadow_color}@0.85",
        f"shadowx={shadow_d}",
        f"shadowy={shadow_d}",
    ]
    if style_def.border_style == 3 and style_def.box_opacity > 0:
        box_hex = _to_ffmpeg_color(style_def.box_color)
        base_parts.append(f"box=1:boxcolor={box_hex}@{style_def.box_opacity:.2f}:boxborderw=10")
    return uppercase, font_size, pop_font_delta, ":".join(base_parts), accent, border_w


def _build_subtitle_filters(
    start_time: float,
    end_time: float,
    subtitle_segments: list[dict[str, object]] | None = None,
    show_subtitles: bool = True,
    subtitle_directory: Path | None = None,
    font_file: str | None = None,
    framing_mode: str = "standard",
    caption_style: str = "classic",
) -> list[str]:
    if not show_subtitles or not subtitle_segments or subtitle_directory is None:
        return []

    font_fragment = f"fontfile='{font_file}':" if font_file else ""
    subtitle_filters = []

    uppercase, font_size, pop_font_delta, base_style_fragment, highlight_color, highlight_borderw = (
        _drawtext_style_profile(caption_style)
    )

    font_path = subtitle_directory / font_file if font_file else None
    try:
        font = (
            ImageFont.truetype(str(font_path), font_size)
            if font_path
            else ImageFont.load_default(size=font_size)
        )
    except OSError:
        font = ImageFont.load_default(size=font_size)

    for segment in subtitle_segments:
        if not isinstance(segment, dict):
            continue
        if uppercase:
            segment_for_layout: dict[str, object] = {
                **segment,
                "text": str(segment.get("text", "")).upper(),
            }
            raw_words = segment.get("words")
            if isinstance(raw_words, list):
                segment_for_layout["words"] = [
                    {**w, "text": str(w.get("text", "")).upper()}
                    for w in raw_words
                    if isinstance(w, dict)
                ]
        else:
            segment_for_layout = segment
        lines = _layout_subtitle_words(segment_for_layout, start_time, end_time, font, max_width=640)
        if not lines:
            continue

        segment_start = max(
            0.0,
            max(start_time, float(segment.get("start", start_time))) - start_time,
        )
        raw_segment_end = min(end_time, float(segment.get("end", end_time))) - start_time
        # Hold segment for an extra 0.8s so captions don't disappear for less than a second
        segment_end = min(max(0.1, end_time - start_time), raw_segment_end + 0.80)
        line_height = 48
        for line_index, line in enumerate(lines):
            line_words = line["words"]
            line_width = float(line["width"])
            text = " ".join(str(word["text"]) for word in line_words)
            text_file = subtitle_directory / f"subtitle-{len(subtitle_filters)}.txt"
            text_file.write_text(text, encoding="utf-8")
            if framing_mode == "square_rounded":
                y_position = f"1010+{line_index * line_height}"
            elif framing_mode == "gaming_split":
                start_baseline = 640 - ((len(lines) - 1) * line_height) // 2 + 14
                y_position = str(start_baseline + line_index * line_height)
            else:
                y_position = f"h-340-{(len(lines) - line_index - 1) * line_height}"
            subtitle_filters.append(
                "drawtext=textfile='{}':{}expansion=none:{}:y_align=baseline:"
                "x=(w-text_w)/2:y={}:enable='between(t,{:.3f},{:.3f})'".format(
                    text_file.name,
                    font_fragment,
                    base_style_fragment,
                    y_position,
                    segment_start,
                    max(segment_start + 0.05, segment_end),
                )
            )
            for word_idx, word in enumerate(line_words):
                highlight_file = subtitle_directory / f"subtitle-word-{len(subtitle_filters)}.txt"
                highlight_file.write_text(str(word["text"]), encoding="utf-8")
                word_start = max(0.0, float(word["start"]) - start_time)
                # If last word in line, hold highlight until segment_end
                if word_idx == len(line_words) - 1:
                    word_end = max(word_start + 0.08, segment_end)
                else:
                    next_w = line_words[word_idx + 1]
                    word_end = max(word_start + 0.08, float(next_w["start"]) - start_time)
                pop_font_size = font_size + pop_font_delta
                word_x = (
                    f"(w-{line_width:.3f})/2+{float(word['x']):.3f}"
                    f"-(text_w-{float(word['width']):.3f})/2"
                )
                subtitle_filters.append(
                    "drawtext=textfile='{}':{}expansion=none:"
                    "fontsize='if(lt(t,{:.3f}),{}, {})':fontcolor={}:"
                    "borderw={}:bordercolor=black@0.95:shadowcolor=black@0.9:shadowx=2:shadowy=2:"
                    "x={}:y={}:y_align=baseline:enable='between(t,{:.3f},{:.3f})'".format(
                        highlight_file.name,
                        font_fragment,
                        word_start + 0.12,
                        pop_font_size,
                        font_size,
                        highlight_color,
                        highlight_borderw,
                        word_x,
                        y_position,
                        word_start,
                        word_end,
                    )
                )

    return subtitle_filters


def _build_top_line_filters(
    top_line: str | None,
    subtitle_directory: Path,
    font_file: str | None = None,
    has_watermark: bool = False,
    framing_mode: str = "standard",
) -> list[str]:
    if not top_line or not top_line.strip():
        return []

    cleaned_text = top_line.strip()
    words = cleaned_text.split()
    if not words:
        return []

    # Maximum 15 words limit for social safe zones & punchy headlines
    if len(words) > 15:
        words = words[:15]

    # Split into up to 2 lines respecting safe social margin (approx 28 chars per line)
    import textwrap

    if "\n" in cleaned_text:
        candidate_lines = [line.strip() for line in cleaned_text.split("\n") if line.strip()]
        wrapped_lines: list[str] = []
        for cand in candidate_lines:
            wrapped_lines.extend(textwrap.wrap(cand, width=28))
        raw_lines = wrapped_lines[:2]
    else:
        full_text = " ".join(words)
        wrapped_lines = textwrap.wrap(full_text, width=28)
        if len(wrapped_lines) > 2:
            mid = (len(words) + 1) // 2
            raw_lines = [" ".join(words[:mid]), " ".join(words[mid:])]
        else:
            raw_lines = wrapped_lines

    font_fragment = f"fontfile='{font_file}':" if font_file else ""
    filters: list[str] = []

    # Safe vertical position:
    # 720x1280 vertical video. 16:9 video content begins at Y=438.
    # When watermark is present with top line, watermark is shifted up to Y=90 (7% of H) and ends at Y~169.
    # The top line is placed at Y=260-306 in standard mode.
    # In square_rounded mode, square video begins at Y=310, so top line is at Y=205 (with watermark) or Y=190.
    if framing_mode == "square_rounded":
        base_y = 205 if has_watermark else 190
        line_spacing = 42
    elif framing_mode in {"true_9_16", "gaming_split"}:
        base_y = 175 if has_watermark else 150
        line_spacing = 42
    else:
        base_y = 260 if has_watermark else 240
        line_spacing = 46

    if len(raw_lines) == 1:
        y_positions = [base_y + 15]
    else:
        y_positions = [base_y, base_y + line_spacing]

    for line_index, line_text in enumerate(raw_lines):
        line_file = subtitle_directory / f"top-line-{line_index}.txt"
        line_file.write_text(line_text, encoding="utf-8")
        y_pos = y_positions[line_index]
        filters.append(
            "drawtext=textfile='{}':{}expansion=none:fontsize=32:fontcolor=white:"
            "borderw=3:bordercolor=black@0.95:shadowcolor=black@0.9:shadowx=2:shadowy=2:"
            "y_align=baseline:fix_bounds=true:"
            "x=(w-text_w)/2:y={}".format(
                line_file.name,
                font_fragment,
                y_pos,
            )
        )

    return filters


def _build_filter_graph(
    start_time: float,
    end_time: float,
    subtitle_segments: list[dict[str, object]] | None = None,
    show_subtitles: bool = True,
    subtitle_directory: Path | None = None,
    font_file: str | None = None,
    framing_mode: str = "standard",
    caption_style: str = "classic",
    caption_animation: str | None = None,
) -> str:
    if framing_mode == "square_rounded" and subtitle_directory is not None:
        _generate_rounded_corner_mask(subtitle_directory)
        base_filter = (
            "color=c=black:s=720x1280:r=30[bg];"
            "[0:v]crop=min(iw\\,ih):min(iw\\,ih),scale=660:660,format=yuva420p[sq];"
            "movie=rounded-mask.png:loop=0,setpts=N/FRAME_RATE/TB[mask];"
            "[sq][mask]alphamerge[rounded];"
            "[bg][rounded]overlay=x=(W-w)/2:y=(H-h)/2:shortest=1,format=yuv420p"
        )
    elif framing_mode == "true_9_16":
        base_filter = (
            "crop=w=min(iw\\,ih*9/16):h=ih:x=(iw-ow)/2:y=0,scale=720:1280,format=yuv420p"
        )
    elif framing_mode == "gaming_split":
        base_filter = (
            "[0:v]split=2[v_game_src][v_cam_src];"
            "[v_game_src]crop=w=min(iw\\,ih*9/8):h=min(ih\\,iw*8/9):x=(iw-ow)/2:y=(ih-oh)/2,scale=720:640,setsar=1[v_top];"
            "[v_cam_src]crop=w=min(iw\\,ih*9/8)/3:h=min(ih\\,iw*8/9)/3:x=0:y=ih-oh,scale=720:640,setsar=1[v_bot];"
            "[v_top][v_bot]vstack=inputs=2,drawbox=x=0:y=639:w=720:h=2:color=black@0.85:t=fill,format=yuv420p"
        )
    elif subtitle_directory is not None:
        _generate_rounded_corner_mask(
            subtitle_directory,
            width=672,
            height=378,
            radius=28,
            filename="rounded-mask-16-9.png",
        )
        base_filter = (
            "color=c=black:s=720x1280:r=30[bg];"
            "[0:v]scale=672:378:force_original_aspect_ratio=increase,crop=672:378,format=yuva420p[card];"
            "movie=rounded-mask-16-9.png:loop=0,setpts=N/FRAME_RATE/TB[mask];"
            "[card][mask]alphamerge[rounded];"
            "[bg][rounded]overlay=x=(W-w)/2:y=(H-h)/2:shortest=1,format=yuv420p"
        )
    else:
        base_filter = (
            "scale=720:1280:force_original_aspect_ratio=decrease,"
            "pad=720:1280:(ow-iw)/2:(oh-ih)/2:black,format=yuv420p"
        )
    subtitle_filters = _build_subtitle_filters(
        start_time,
        end_time,
        subtitle_segments=subtitle_segments,
        show_subtitles=show_subtitles,
        subtitle_directory=subtitle_directory,
        font_file=font_file,
        framing_mode=framing_mode,
        caption_style=caption_style,
    )
    if not subtitle_filters:
        return base_filter
    return base_filter + "," + ",".join(subtitle_filters)


def create_clip(
    source_path: Path,
    output_path: Path,
    start_time: float,
    end_time: float,
    subtitle_segments: list[dict[str, object]] | None = None,
    show_subtitles: bool = True,
    show_watermark: bool = False,
    top_line: str | None = None,
    cancel_event: threading.Event | None = None,
    framing_mode: str = "standard",
    caption_style: str = "classic",
    caption_animation: str | None = None,
    face_tracking: bool = True,
    language: str | None = None,
    tracking_mode: str | None = None,
    crop_anchor_x: float = 0.5,
    webcam_preset: str = "auto",
    webcam_x: float = 0.0,
    webcam_y: float = 1.0,
    webcam_zoom: float = 3.0,
) -> Path:
    if start_time < 0 or end_time <= start_time:
        raise VideoEditorError("Clip start must be before clip end")
    if not source_path.is_file():
        raise VideoEditorError("Source video not found")
    ffmpeg_path = find_ffmpeg()

    output_path.parent.mkdir(parents=True, exist_ok=True)
    source_path = source_path.resolve()
    output_path = output_path.resolve()
    watermark_path = find_watermark_file() if show_watermark else None

    wm_position = "top_right"
    wm_opacity = 100
    if watermark_path and watermark_path.is_file():
        try:
            from app.routes.watermark import get_watermark_settings
            wm_settings = get_watermark_settings()
            wm_position = str(wm_settings.get("position", "top_right"))
            wm_opacity = int(wm_settings.get("opacity", 100))
        except Exception:
            wm_position = "top_right"
            wm_opacity = 100
    wm_x, wm_y = _resolve_watermark_coords(wm_position)
    wm_scale_filter = (
        f"[1:v]scale=220:-2,format=rgba,colorchannelmixer=aa={max(10, min(100, wm_opacity)) / 100.0:.2f}[wm]"
        if wm_opacity < 100
        else "[1:v]scale=220:-2[wm]"
    )

    try:
        with tempfile.TemporaryDirectory(
            prefix="cliprobin-subtitles-",
            dir=output_path.parent,
        ) as temporary_directory:
            subtitle_directory = Path(temporary_directory)
            normalized_style = (caption_style or "classic").lower().strip()
            use_ass = (normalized_style != "classic") and has_ass_filter(ffmpeg_path)
            if normalized_style != "classic" and not use_ass:
                logger.warning("FFmpeg libass filter 'ass' not found. Falling back to drawtext filter.")

            ass_filter: str | None = None
            if use_ass and ((show_subtitles and subtitle_segments) or (top_line and top_line.strip())):
                stage_caption_fonts(subtitle_directory)
                ass_content = generate_ass_subtitles(
                    subtitle_segments=subtitle_segments if show_subtitles else None,
                    clip_start=start_time,
                    clip_end=end_time,
                    style=caption_style,
                    animation=caption_animation,
                    framing_mode=framing_mode,
                    top_line=top_line,
                    has_watermark=bool(watermark_path and watermark_path.is_file()),
                    language=language,
                )
                ass_file = subtitle_directory / "captions.ass"
                ass_file.write_text(ass_content, encoding="utf-8")
                ass_filter = "ass=captions.ass:fontsdir=fonts"

            if not use_ass:
                font_file = (
                    _copy_font_file(subtitle_directory)
                    if ((show_subtitles and subtitle_segments) or (top_line and top_line.strip()))
                    else None
                )
                subtitle_filters = _build_subtitle_filters(
                    start_time,
                    end_time,
                    subtitle_segments=subtitle_segments,
                    show_subtitles=show_subtitles,
                    subtitle_directory=subtitle_directory,
                    font_file=font_file,
                    framing_mode=framing_mode,
                    caption_style=caption_style,
                )
                top_line_filters = _build_top_line_filters(
                    top_line,
                    subtitle_directory=subtitle_directory,
                    font_file=font_file,
                    has_watermark=bool(watermark_path and watermark_path.is_file()),
                    framing_mode=framing_mode,
                )
                all_text_filters = top_line_filters + subtitle_filters
            else:
                all_text_filters = [ass_filter] if ass_filter else []

            has_audio = has_audio_stream(source_path, ffmpeg_path)

            if framing_mode == "true_9_16":
                from app.services.smart_framing import analyze_speaker_tracking, get_crop_filter_for_clip
                project_dir = output_path.parent.parent if output_path.parent.name == "clips" else source_path.parent
                try:
                    tracking_data = analyze_speaker_tracking(
                        project_directory=project_dir,
                        ffmpeg_path=ffmpeg_path,
                        cancel_event=cancel_event,
                        max_duration=end_time + 1.0,
                        face_tracking=face_tracking,
                        tracking_mode=tracking_mode,
                        crop_anchor_x=crop_anchor_x,
                    )
                    crop_w, crop_h, x_expr = get_crop_filter_for_clip(tracking_data, start_time, end_time)
                except Exception:
                    crop_w = int(round(1080 * 9 / 16))
                    crop_h = 1080
                    x_expr = "(in_w-out_w)/2"
                    tracking_data = {}

                if tracking_data.get("already_vertical"):
                    base_filter = (
                        "scale=720:1280:force_original_aspect_ratio=decrease,"
                        "pad=720:1280:(ow-iw)/2:(oh-ih)/2:black,format=yuv420p"
                    )
                else:
                    adj_w, adj_h, y_off, x_inset = _detect_letterbox_vertical_crop(
                        source_path, start_time, end_time, crop_w, crop_h, ffmpeg_path
                    )
                    if y_off > 0:
                        adj_x = f"({x_expr})+{x_inset}" if x_inset > 0 else x_expr
                        base_filter = (
                            f"crop=w={adj_w}:h={adj_h}:x='{adj_x}':y={y_off},"
                            f"scale=720:1280,setsar=1,format=yuv420p"
                        )
                    else:
                        base_filter = f"crop=w={crop_w}:h={crop_h}:x='{x_expr}':y=0,scale=720:1280,format=yuv420p"

                if watermark_path and watermark_path.is_file():
                    input_args = ["-i", str(source_path), "-i", str(watermark_path)]
                    if use_ass and ass_filter:
                        base_filter_complex = (
                            f"[0:v]{base_filter},{ass_filter}[base];"
                            f"{wm_scale_filter};"
                            f"[base][wm]overlay={wm_x}:{wm_y}"
                        )
                    else:
                        base_filter_complex = (
                            f"[0:v]{base_filter}[base];"
                            f"{wm_scale_filter};"
                            f"[base][wm]overlay={wm_x}:{wm_y}"
                        )
                    if (not use_ass) and all_text_filters:
                        filter_graph = base_filter_complex + "," + ",".join(all_text_filters) + "[v]"
                    else:
                        filter_graph = base_filter_complex + "[v]"
                else:
                    input_args = ["-i", str(source_path)]
                    if use_ass and ass_filter:
                        filter_graph = f"[0:v]{base_filter},{ass_filter}[v]"
                    elif (not use_ass) and all_text_filters:
                        filter_graph = f"[0:v]{base_filter}," + ",".join(all_text_filters) + "[v]"
                    else:
                        filter_graph = f"[0:v]{base_filter}[v]"

            elif framing_mode == "square_rounded":
                _generate_rounded_corner_mask(subtitle_directory, size=660, radius=36)
                bg_and_square = (
                    "color=c=black:s=720x1280:r=30[bg];"
                    "[0:v]crop=min(iw\\,ih):min(iw\\,ih),scale=660:660,format=yuva420p[sq];"
                    "movie=rounded-mask.png:loop=0,setpts=N/FRAME_RATE/TB[mask];"
                    "[sq][mask]alphamerge[rounded];"
                    "[bg][rounded]overlay=x=(W-w)/2:y=(H-h)/2:shortest=1,format=yuv420p"
                )
                if watermark_path and watermark_path.is_file():
                    input_args = ["-i", str(source_path), "-i", str(watermark_path)]
                    if use_ass and ass_filter:
                        base_filter_complex = (
                            f"{bg_and_square},{ass_filter}[base];"
                            f"{wm_scale_filter};"
                            f"[base][wm]overlay={wm_x}:{wm_y}"
                        )
                    else:
                        base_filter_complex = (
                            f"{bg_and_square}[base];"
                            f"{wm_scale_filter};"
                            f"[base][wm]overlay={wm_x}:{wm_y}"
                        )
                    if (not use_ass) and all_text_filters:
                        filter_graph = base_filter_complex + "," + ",".join(all_text_filters) + "[v]"
                    else:
                        filter_graph = base_filter_complex + "[v]"
                else:
                    input_args = ["-i", str(source_path)]
                    if use_ass and ass_filter:
                        filter_graph = f"{bg_and_square},{ass_filter}[v]"
                    elif (not use_ass) and all_text_filters:
                        filter_graph = bg_and_square + "," + ",".join(all_text_filters) + "[v]"
                    else:
                        filter_graph = bg_and_square + "[v]"

            elif framing_mode == "gaming_split":
                from app.services.smart_framing import (
                    analyze_gaming_webcam,
                    compute_gaming_game_crop,
                    compute_manual_webcam_crop,
                    get_gaming_split_regions_for_clip,
                )
                project_dir = output_path.parent.parent if output_path.parent.name == "clips" else source_path.parent
                try:
                    webcam_data = analyze_gaming_webcam(
                        project_directory=project_dir,
                        ffmpeg_path=ffmpeg_path,
                        cancel_event=cancel_event,
                        max_duration=end_time + 1.0,
                        webcam_preset=webcam_preset,
                        webcam_x=webcam_x,
                        webcam_y=webcam_y,
                        webcam_zoom=webcam_zoom,
                    )
                    regions = get_gaming_split_regions_for_clip(
                        webcam_data, start_time, end_time, crop_anchor_x=crop_anchor_x
                    )
                    game_w = regions["game_w"]
                    game_h = regions["game_h"]
                    game_x = regions["game_x"]
                    game_y = regions["game_y"]
                    cam_w = regions["cam_w"]
                    cam_h = regions["cam_h"]
                    cam_x_expr = regions["cam_x_expr"]
                    cam_y_expr = regions["cam_y_expr"]
                except Exception:
                    game_w, game_h, game_x, game_y = compute_gaming_game_crop(1920, 1080, crop_anchor_x)
                    cam_w, cam_h, cx_fb, cy_fb, _, _, _ = compute_manual_webcam_crop(
                        1920, 1080, webcam_preset, webcam_x, webcam_y, webcam_zoom
                    )
                    cam_x_expr = str(cx_fb)
                    cam_y_expr = str(cy_fb)

                split_and_stack = (
                    f"[0:v]split=2[v_game_src][v_cam_src];"
                    f"[v_game_src]crop=w={game_w}:h={game_h}:x={game_x}:y={game_y},scale=720:640,setsar=1[v_top];"
                    f"[v_cam_src]crop=w={cam_w}:h={cam_h}:x='{cam_x_expr}':y='{cam_y_expr}',scale=720:640,setsar=1[v_bot];"
                    f"[v_top][v_bot]vstack=inputs=2,drawbox=x=0:y=639:w=720:h=2:color=black@0.85:t=fill,format=yuv420p"
                )
                if watermark_path and watermark_path.is_file():
                    input_args = ["-i", str(source_path), "-i", str(watermark_path)]
                    if use_ass and ass_filter:
                        base_filter_complex = (
                            f"{split_and_stack},{ass_filter}[base];"
                            f"{wm_scale_filter};"
                            f"[base][wm]overlay={wm_x}:{wm_y}"
                        )
                    else:
                        base_filter_complex = (
                            f"{split_and_stack}[base];"
                            f"{wm_scale_filter};"
                            f"[base][wm]overlay={wm_x}:{wm_y}"
                        )
                    if (not use_ass) and all_text_filters:
                        filter_graph = base_filter_complex + "," + ",".join(all_text_filters) + "[v]"
                    else:
                        filter_graph = base_filter_complex + "[v]"
                else:
                    input_args = ["-i", str(source_path)]
                    if use_ass and ass_filter:
                        filter_graph = f"{split_and_stack},{ass_filter}[v]"
                    elif (not use_ass) and all_text_filters:
                        filter_graph = split_and_stack + "," + ",".join(all_text_filters) + "[v]"
                    else:
                        filter_graph = split_and_stack + "[v]"

            else:  # standard (16:9 rounded card in 9:16 vertical)
                _generate_rounded_corner_mask(
                    subtitle_directory,
                    width=672,
                    height=378,
                    radius=28,
                    filename="rounded-mask-16-9.png",
                )
                bg_and_video = (
                    "color=c=black:s=720x1280:r=30[bg];"
                    "[0:v]scale=672:378:force_original_aspect_ratio=increase,crop=672:378,format=yuva420p[card];"
                    "movie=rounded-mask-16-9.png:loop=0,setpts=N/FRAME_RATE/TB[mask];"
                    "[card][mask]alphamerge[rounded];"
                    "[bg][rounded]overlay=x=(W-w)/2:y=(H-h)/2:shortest=1,format=yuv420p"
                )
                if watermark_path and watermark_path.is_file():
                    input_args = ["-i", str(source_path), "-i", str(watermark_path)]
                    if use_ass and ass_filter:
                        base_filter_complex = (
                            f"{bg_and_video},{ass_filter}[base];"
                            f"{wm_scale_filter};"
                            f"[base][wm]overlay={wm_x}:{wm_y}"
                        )
                    else:
                        base_filter_complex = (
                            f"{bg_and_video}[base];"
                            f"{wm_scale_filter};"
                            f"[base][wm]overlay={wm_x}:{wm_y}"
                        )
                    if (not use_ass) and all_text_filters:
                        filter_graph = base_filter_complex + "," + ",".join(all_text_filters) + "[v]"
                    else:
                        filter_graph = base_filter_complex + "[v]"
                else:
                    input_args = ["-i", str(source_path)]
                    if use_ass and ass_filter:
                        filter_graph = f"{bg_and_video},{ass_filter}[v]"
                    elif (not use_ass) and all_text_filters:
                        filter_graph = bg_and_video + "," + ",".join(all_text_filters) + "[v]"
                    else:
                        filter_graph = bg_and_video + "[v]"

            filter_script = subtitle_directory / "filter-complex.txt"
            filter_script.write_text(filter_graph, encoding="utf-8")

            command = [
                ffmpeg_path,
                "-y",
                "-ss",
                str(start_time),
                *input_args,
                "-t",
                str(end_time - start_time),
                "-/filter_complex",
                filter_script.name,
                "-map",
                "[v]",
                "-c:v",
                "libx264",
                "-preset",
                "medium",
                "-crf",
                "23",
            ]

            if has_audio:
                command.extend([
                    "-map",
                    "0:a?",
                    "-c:a",
                    "aac",
                    "-b:a",
                    "192k",
                ])
            else:
                command.extend(["-an"])

            command.extend([
                "-movflags",
                "+faststart",
                str(output_path),
            ])
            if cancel_event is not None and cancel_event.is_set():
                raise ClipGenerationCancelled("Clip generation was cancelled")
            process = subprocess.Popen(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                cwd=Path(temporary_directory),
                **get_no_window_subprocess_kwargs(),
            )
            while True:
                try:
                    _, stderr = process.communicate(timeout=0.2)
                    break
                except subprocess.TimeoutExpired:
                    if cancel_event is None or not cancel_event.is_set():
                        continue
                    process.terminate()
                    try:
                        _, stderr = process.communicate(timeout=5)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        _, stderr = process.communicate()
                    if output_path.exists():
                        output_path.unlink()
                    raise ClipGenerationCancelled("Clip generation was cancelled")
            if cancel_event is not None and cancel_event.is_set():
                if output_path.exists():
                    output_path.unlink()
                raise ClipGenerationCancelled("Clip generation was cancelled")
            if process.returncode:
                raise subprocess.CalledProcessError(
                    process.returncode,
                    command,
                    stderr=stderr,
                )
    except subprocess.CalledProcessError as error:
        stderr_lines = (error.stderr or "").strip().splitlines()
        useful_lines = [
            line.strip()
            for line in stderr_lines
            if any(marker in line for marker in ("Error", "Stray %", "Conversion failed"))
        ]
        detail = "\n".join(useful_lines[-5:]) or "\n".join(stderr_lines[-8:])
        detail = detail or "FFmpeg failed to create the clip"
        raise VideoEditorError(detail) from error
    return output_path
