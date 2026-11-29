import json
from pathlib import Path
import threading
import pytest

from app.services.clip_generator import generate_clips, render_single_clip
from app.services.video_editor import ClipGenerationCancelled, VideoEditorError


def test_generate_clips_missing_source_video(tmp_path: Path):
    with pytest.raises(FileNotFoundError, match="Source video not found"):
        generate_clips(tmp_path)


def test_generate_clips_preserves_existing_clips_on_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    # Setup project with source video and transcript
    (tmp_path / "source.mp4").write_bytes(b"mock video")
    clips_dir = tmp_path / "clips"
    clips_dir.mkdir()
    existing_clip = clips_dir / "clip_old.mp4"
    existing_clip.write_bytes(b"previous working clip")

    # Add analysis
    analysis_file = tmp_path / "analysis.json"
    analysis_file.write_text(
        json.dumps({
            "clips": [
                {"id": "clip_001", "title": "Clip 1", "start": 0.0, "end": 10.0, "reason": "Test"},
                {"id": "clip_002", "title": "Clip 2", "start": 10.0, "end": 20.0, "reason": "Test"},
            ]
        }),
        encoding="utf-8",
    )

    # Mock create_clip to fail on clip 2
    def mock_create_clip(source, output, start, end, **kwargs):
        if "clip_002" in output.name:
            raise VideoEditorError("Simulated FFmpeg failure")
        output.write_bytes(b"rendered clip 1")

    monkeypatch.setattr("app.services.clip_generator.create_clip", mock_create_clip)

    with pytest.raises(VideoEditorError, match="Simulated FFmpeg failure"):
        generate_clips(tmp_path)

    # Verify original clip was NOT purged when render failed
    assert existing_clip.is_file()
    assert existing_clip.read_bytes() == b"previous working clip"


def test_generate_clips_cancellation_preserves_existing_clips(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    (tmp_path / "source.mp4").write_bytes(b"mock video")
    clips_dir = tmp_path / "clips"
    clips_dir.mkdir()
    existing_clip = clips_dir / "clip_old.mp4"
    existing_clip.write_bytes(b"previous working clip")

    analysis_file = tmp_path / "analysis.json"
    analysis_file.write_text(
        json.dumps({
            "clips": [
                {"id": "clip_001", "title": "Clip 1", "start": 0.0, "end": 10.0, "reason": "Test"}
            ]
        }),
        encoding="utf-8",
    )

    cancel_event = threading.Event()
    cancel_event.set()

    with pytest.raises(ClipGenerationCancelled):
        generate_clips(tmp_path, cancel_event=cancel_event)

    assert existing_clip.is_file()
    assert existing_clip.read_bytes() == b"previous working clip"


def test_generate_clips_successful_atomic_swap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    (tmp_path / "source.mp4").write_bytes(b"mock video")
    clips_dir = tmp_path / "clips"
    clips_dir.mkdir()
    existing_clip = clips_dir / "clip_old.mp4"
    existing_clip.write_bytes(b"old clip")

    analysis_file = tmp_path / "analysis.json"
    analysis_file.write_text(
        json.dumps({
            "clips": [
                {"id": "clip_001", "title": "Clip 1", "start": 0.0, "end": 15.0, "reason": "Test"}
            ]
        }),
        encoding="utf-8",
    )

    def mock_create_clip(source, output, start, end, **kwargs):
        output.write_bytes(b"new clip content")

    monkeypatch.setattr("app.services.clip_generator.create_clip", mock_create_clip)

    results = generate_clips(tmp_path)
    assert len(results) == 1
    assert results[0]["id"] == "clip_001"
    assert results[0]["status"] == "ready"

    # Old clip should now be gone, and new clip in place
    assert not existing_clip.is_file()
    new_clip = clips_dir / "clip_001.mp4"
    assert new_clip.is_file()
    assert new_clip.read_bytes() == b"new clip content"


def test_generate_clips_passes_show_watermark(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    (tmp_path / "source.mp4").write_bytes(b"mock video")
    analysis_file = tmp_path / "analysis.json"
    analysis_file.write_text(
        json.dumps({
            "clips": [
                {"id": "clip_001", "title": "Clip 1", "start": 0.0, "end": 10.0, "reason": "Test"}
            ]
        }),
        encoding="utf-8",
    )

    captured_kwargs = {}

    def mock_create_clip(source, output, start, end, **kwargs):
        captured_kwargs.update(kwargs)
        output.write_bytes(b"content")

    monkeypatch.setattr("app.services.clip_generator.create_clip", mock_create_clip)

    generate_clips(tmp_path, show_watermark=True)
    assert captured_kwargs.get("show_watermark") is True


def test_render_single_clip_updates_analysis_and_creates_clip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from app.services.clip_generator import render_single_clip

    (tmp_path / "source.mp4").write_bytes(b"mock video")
    analysis_file = tmp_path / "analysis.json"
    analysis_file.write_text(
        json.dumps({
            "clips": [
                {"id": "clip_001", "title": "Clip 1", "start": 0.0, "end": 10.0, "reason": "Test"}
            ],
            "generation_options": {"show_subtitles": True, "show_watermark": True},
        }),
        encoding="utf-8",
    )

    captured = {}

    def mock_create_clip(source_path, output_path, start_time, end_time, **kwargs):
        captured["source"] = source_path
        captured["output"] = output_path
        captured["start"] = start_time
        captured["end"] = end_time
        captured["kwargs"] = kwargs
        output_path.write_bytes(b"single clip with top line")

    monkeypatch.setattr("app.services.clip_generator.create_clip", mock_create_clip)

    result = render_single_clip(
        tmp_path,
        "clip_001",
        top_line="POV: When the code works on first try",
    )

    assert result["id"] == "clip_001"
    assert result["top_line"] == "POV: When the code works on first try"
    assert result["file"] == "clip_001.mp4"
    assert (tmp_path / "clips" / "clip_001.mp4").is_file()
    assert captured["kwargs"]["top_line"] == "POV: When the code works on first try"
    assert captured["kwargs"]["show_watermark"] is True

    # Check analysis.json was persisted
    saved_analysis = json.loads(analysis_file.read_text(encoding="utf-8"))
    assert saved_analysis["clips"][0]["top_line"] == "POV: When the code works on first try"


def test_render_single_clip_enforces_word_limit(tmp_path: Path):
    from app.services.clip_generator import render_single_clip

    (tmp_path / "source.mp4").write_bytes(b"mock video")
    analysis_file = tmp_path / "analysis.json"
    analysis_file.write_text(
        json.dumps({
            "clips": [
                {"id": "clip_001", "title": "Clip 1", "start": 0.0, "end": 10.0, "reason": "Test"}
            ]
        }),
        encoding="utf-8",
    )

    sixteen_words = "one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen"
    with pytest.raises(ValueError, match="15 words or fewer"):
        render_single_clip(tmp_path, "clip_001", top_line=sixteen_words)


def test_render_single_clip_preserves_passed_show_watermark(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from app.services.clip_generator import render_single_clip

    (tmp_path / "source.mp4").write_bytes(b"mock video")
    analysis_file = tmp_path / "analysis.json"
    analysis_file.write_text(
        json.dumps({
            "clips": [
                {"id": "clip_001", "title": "Clip 1", "start": 0.0, "end": 10.0, "reason": "Test"}
            ]
        }),
        encoding="utf-8",
    )

    captured = {}

    def mock_create_clip(source_path, output_path, start_time, end_time, **kwargs):
        captured.update(kwargs)
        output_path.write_bytes(b"single clip with top line")

    monkeypatch.setattr("app.services.clip_generator.create_clip", mock_create_clip)

    result = render_single_clip(
        tmp_path,
        "clip_001",
        top_line="POV: Coding",
        show_watermark=True,
    )

    assert result["top_line"] == "POV: Coding"
    assert captured.get("show_watermark") is True
    saved = json.loads(analysis_file.read_text(encoding="utf-8"))
    assert saved.get("generation_options", {}).get("show_watermark") is True


def test_render_subtitles_and_top_line_with_special_characters(tmp_path: Path):
    from app.services.video_editor import _build_subtitle_filters, _build_top_line_filters
    sub_dir = tmp_path / "subtitles"
    sub_dir.mkdir()

    # Test top line with ', %, :, \
    tricky_top_line = "POV: It's 100% true (C:\\test)!"
    filters = _build_top_line_filters(tricky_top_line, sub_dir, font_file="subtitle-font.ttf")
    assert len(filters) > 0
    line_file = sub_dir / "top-line-0.txt"
    assert line_file.is_file()
    assert "100%" in line_file.read_text(encoding="utf-8")
    assert "drawtext=textfile=" in filters[0]
    assert "expansion=none" in filters[0]

    # Test subtitle segments with tricky quotes, colons, percentages, and backslashes
    segments = [{
        "start": 0.0,
        "end": 4.0,
        "text": "He said: 'It's 100% fine\\good'!",
        "words": [
            {"start": 0.0, "end": 1.0, "text": "He"},
            {"start": 1.0, "end": 2.0, "text": "said:"},
            {"start": 2.0, "end": 3.0, "text": "'It's"},
            {"start": 3.0, "end": 4.0, "text": "100%\\fine"},
        ]
    }]
    sub_filters = _build_subtitle_filters(
        0.0,
        5.0,
        subtitle_segments=segments,
        show_subtitles=True,
        subtitle_directory=sub_dir,
    )
    assert len(sub_filters) > 0
    assert any("expansion=none" in f for f in sub_filters)


def test_generate_rounded_corner_mask(tmp_path: Path):
    from app.services.video_editor import _generate_rounded_corner_mask
    from PIL import Image

    mask_path = _generate_rounded_corner_mask(tmp_path, size=660, radius=36)
    assert mask_path.is_file()
    assert mask_path.name == "rounded-mask.png"

    with Image.open(mask_path) as img:
        assert img.size == (660, 660)
        # Center should be fully opaque (255)
        assert img.getpixel((330, 330)) == 255
        # Outer corner (0, 0) should be transparent/black (0)
        assert img.getpixel((0, 0)) == 0


def test_generate_clips_with_square_rounded_framing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    (tmp_path / "source.mp4").write_bytes(b"mock video")
    analysis_file = tmp_path / "analysis.json"
    analysis_file.write_text(
        json.dumps({
            "clips": [
                {"id": "clip_001", "title": "Clip 1", "start": 0.0, "end": 15.0, "reason": "Test"}
            ]
        }),
        encoding="utf-8",
    )

    captured = {}

    def mock_create_clip(source, output, start, end, **kwargs):
        captured.update(kwargs)
        output.write_bytes(b"square clip content")

    monkeypatch.setattr("app.services.clip_generator.create_clip", mock_create_clip)

    results = generate_clips(tmp_path, framing_mode="square_rounded")
    assert len(results) == 1
    assert captured.get("framing_mode") == "square_rounded"

    saved_analysis = json.loads(analysis_file.read_text(encoding="utf-8"))
    assert saved_analysis.get("generation_options", {}).get("framing_mode") == "square_rounded"


def test_render_single_clip_square_rounded_framing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from app.services.clip_generator import render_single_clip

    (tmp_path / "source.mp4").write_bytes(b"mock video")
    analysis_file = tmp_path / "analysis.json"
    analysis_file.write_text(
        json.dumps({
            "clips": [
                {"id": "clip_001", "title": "Clip 1", "start": 0.0, "end": 10.0, "reason": "Test"}
            ],
            "generation_options": {
                "framing_mode": "square_rounded"
            }
        }),
        encoding="utf-8",
    )

    captured = {}

    def mock_create_clip(source_path, output_path, start_time, end_time, **kwargs):
        captured.update(kwargs)
        output_path.write_bytes(b"square single clip")

    monkeypatch.setattr("app.services.clip_generator.create_clip", mock_create_clip)

    result = render_single_clip(tmp_path, "clip_001")
    assert captured.get("framing_mode") == "square_rounded"
    saved = json.loads(analysis_file.read_text(encoding="utf-8"))
    assert saved.get("generation_options", {}).get("framing_mode") == "square_rounded"


def test_generate_clips_with_true_9_16_framing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    (tmp_path / "source.mp4").write_bytes(b"mock video")
    analysis_file = tmp_path / "analysis.json"
    analysis_file.write_text(
        json.dumps({
            "clips": [
                {"id": "clip_001", "title": "Clip 1", "start": 0.0, "end": 15.0, "reason": "Test"}
            ]
        }),
        encoding="utf-8",
    )

    captured = {}

    def mock_create_clip(source, output, start, end, **kwargs):
        captured.update(kwargs)
        output.write_bytes(b"true 9:16 clip content")

    monkeypatch.setattr("app.services.clip_generator.create_clip", mock_create_clip)

    results = generate_clips(tmp_path, framing_mode="true_9_16")
    assert len(results) == 1
    assert captured.get("framing_mode") == "true_9_16"
    assert results[0].get("framing_mode") == "true_9_16"

    saved_analysis = json.loads(analysis_file.read_text(encoding="utf-8"))
    assert saved_analysis.get("generation_options", {}).get("framing_mode") == "true_9_16"


def test_render_single_clip_true_9_16_framing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from app.services.clip_generator import render_single_clip

    (tmp_path / "source.mp4").write_bytes(b"mock video")
    analysis_file = tmp_path / "analysis.json"
    analysis_file.write_text(
        json.dumps({
            "clips": [
                {"id": "clip_001", "title": "Clip 1", "start": 0.0, "end": 10.0, "reason": "Test"}
            ],
            "generation_options": {
                "framing_mode": "true_9_16"
            }
        }),
        encoding="utf-8",
    )

    captured = {}

    def mock_create_clip(source_path, output_path, start_time, end_time, **kwargs):
        captured.update(kwargs)
        output_path.write_bytes(b"true 9:16 single clip")

    monkeypatch.setattr("app.services.clip_generator.create_clip", mock_create_clip)

    result = render_single_clip(tmp_path, "clip_001")
    assert captured.get("framing_mode") == "true_9_16"
    assert result.get("framing_mode") == "true_9_16"
    saved = json.loads(analysis_file.read_text(encoding="utf-8"))
    assert saved.get("generation_options", {}).get("framing_mode") == "true_9_16"


def test_create_clip_true_9_16_audio_mapping_with_watermark(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from app.services.video_editor import create_clip

    source = tmp_path / "source.mp4"
    source.write_bytes(b"dummy")
    output = tmp_path / "output.mp4"
    watermark = tmp_path / "watermark.png"
    watermark.write_bytes(b"dummy_wm")

    monkeypatch.setattr("app.services.video_editor.find_ffmpeg", lambda: "ffmpeg")
    monkeypatch.setattr("app.services.video_editor.has_audio_stream", lambda *args: True)
    monkeypatch.setattr("app.services.video_editor.find_watermark_file", lambda: watermark)
    monkeypatch.setattr(
        "app.services.smart_framing.analyze_speaker_tracking",
        lambda *args, **kwargs: {"crop_width": 404, "crop_height": 720, "shots": [{"start": 0.0, "end": 10.0, "x": 100}]},
    )

    captured_command = []

    class MockProcess:
        returncode = 0
        def communicate(self, timeout=None):
            return ("", "")

    def mock_popen(cmd, *args, **kwargs):
        captured_command.extend(cmd)
        output.write_bytes(b"rendered")
        return MockProcess()

    monkeypatch.setattr("subprocess.Popen", mock_popen)

    create_clip(
        source_path=source,
        output_path=output,
        start_time=0.0,
        end_time=5.0,
        show_watermark=True,
        framing_mode="true_9_16",
    )

    # When watermark is present and has_audio is True, -map 0:a? MUST be present alongside -map [v]
    assert "-map" in captured_command
    assert "[v]" in captured_command
    assert "0:a?" in captured_command
    assert "aac" in captured_command


def test_generate_rounded_corner_mask_16_9(tmp_path: Path):
    from app.services.video_editor import _generate_rounded_corner_mask
    from PIL import Image

    mask_path = _generate_rounded_corner_mask(
        tmp_path,
        width=672,
        height=378,
        radius=28,
        filename="rounded-mask-16-9.png",
    )
    assert mask_path.is_file()
    assert mask_path.name == "rounded-mask-16-9.png"

    with Image.open(mask_path) as img:
        assert img.size == (672, 378)
        # Center should be fully opaque (255)
        assert img.getpixel((336, 189)) == 255
        # Outer corner (0, 0) should be transparent/black (0)
        assert img.getpixel((0, 0)) == 0


def test_create_clip_standard_16_9_rounded_framing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from app.services.video_editor import create_clip

    source = tmp_path / "source.mp4"
    source.write_bytes(b"dummy")
    output = tmp_path / "output.mp4"

    monkeypatch.setattr("app.services.video_editor.find_ffmpeg", lambda: "ffmpeg")
    monkeypatch.setattr("app.services.video_editor.has_audio_stream", lambda *args: True)
    monkeypatch.setattr("app.services.video_editor.find_watermark_file", lambda: None)

    captured_command = []
    captured_filter_content = []

    class MockProcess:
        returncode = 0
        def communicate(self, timeout=None):
            return ("", "")

    def mock_popen(cmd, *args, **kwargs):
        captured_command.extend(cmd)
        cwd = kwargs.get("cwd")
        if cwd and (Path(cwd) / "filter-complex.txt").is_file():
            captured_filter_content.append((Path(cwd) / "filter-complex.txt").read_text(encoding="utf-8"))
        output.write_bytes(b"rendered")
        return MockProcess()

    monkeypatch.setattr("subprocess.Popen", mock_popen)

    create_clip(
        source_path=source,
        output_path=output,
        start_time=0.0,
        end_time=5.0,
        framing_mode="standard",
    )

    # Standard mode now uses 16:9 rounded corners with filter_complex
    assert "-/filter_complex" in captured_command
    assert "-map" in captured_command
    assert "[v]" in captured_command
    assert "0:a?" in captured_command
    assert "aac" in captured_command

    # Check filter content includes 16:9 scale and rounded mask
    assert len(captured_filter_content) == 1
    filter_text = captured_filter_content[0]
    assert "scale=672:378" in filter_text
    assert "rounded-mask-16-9.png" in filter_text
    assert "alphamerge" in filter_text
    assert "overlay=x=(W-w)/2:y=(H-h)/2" in filter_text


def test_create_clip_standard_16_9_rounded_framing_with_watermark(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from app.services.video_editor import create_clip

    source = tmp_path / "source.mp4"
    source.write_bytes(b"dummy")
    output = tmp_path / "output.mp4"
    watermark = tmp_path / "watermark.png"
    watermark.write_bytes(b"dummy_wm")

    monkeypatch.setattr("app.services.video_editor.find_ffmpeg", lambda: "ffmpeg")
    monkeypatch.setattr("app.services.video_editor.has_audio_stream", lambda *args: True)
    monkeypatch.setattr("app.services.video_editor.find_watermark_file", lambda: watermark)

    captured_command = []
    captured_filter_content = []

    class MockProcess:
        returncode = 0
        def communicate(self, timeout=None):
            return ("", "")

    def mock_popen(cmd, *args, **kwargs):
        captured_command.extend(cmd)
        cwd = kwargs.get("cwd")
        if cwd and (Path(cwd) / "filter-complex.txt").is_file():
            captured_filter_content.append((Path(cwd) / "filter-complex.txt").read_text(encoding="utf-8"))
        output.write_bytes(b"rendered")
        return MockProcess()

    monkeypatch.setattr("subprocess.Popen", mock_popen)

    create_clip(
        source_path=source,
        output_path=output,
        start_time=0.0,
        end_time=5.0,
        show_watermark=True,
        framing_mode="standard",
    )

    assert "-/filter_complex" in captured_command
    assert "-map" in captured_command
    assert "[v]" in captured_command
    assert "0:a?" in captured_command
    assert len(captured_filter_content) == 1
    assert "rounded-mask-16-9.png" in captured_filter_content[0]
    assert "scale=220:-2[wm]" in captured_filter_content[0]
    assert "overlay=W-w-44:" in captured_filter_content[0]


def test_build_subtitle_filters_caption_styles(tmp_path: Path):
    from app.services.video_editor import _build_subtitle_filters

    segments = [
        {
            "start": 0.0,
            "end": 2.0,
            "text": "Hello world test",
            "words": [
                {"start": 0.0, "end": 0.5, "text": "Hello"},
                {"start": 0.5, "end": 1.0, "text": "world"},
                {"start": 1.0, "end": 2.0, "text": "test"},
            ],
        }
    ]

    # 1. Classic style
    classic_filters = _build_subtitle_filters(
        0.0, 2.0, subtitle_segments=segments, subtitle_directory=tmp_path, caption_style="classic"
    )
    assert any("box=1:boxcolor=black@0.55" in f for f in classic_filters)
    assert any("fontcolor=yellow" in f for f in classic_filters)
    assert any("fontsize=34" in f for f in classic_filters)

    # 2. Bold Emerald style
    emerald_filters = _build_subtitle_filters(
        0.0, 2.0, subtitle_segments=segments, subtitle_directory=tmp_path, caption_style="bold_emerald"
    )
    assert any("fontcolor=0x10b981" in f for f in emerald_filters)
    assert any("borderw=4" in f for f in emerald_filters)
    assert any("fontsize=36" in f for f in emerald_filters)
    assert not any("box=1" in f for f in emerald_filters)

    # 3. Clean Gold style
    gold_filters = _build_subtitle_filters(
        0.0, 2.0, subtitle_segments=segments, subtitle_directory=tmp_path, caption_style="clean_gold"
    )
    assert any("fontcolor=0xfbbf24" in f for f in gold_filters)
    assert any("borderw=2" in f for f in gold_filters)
    assert any("fontsize=33" in f for f in gold_filters)
    assert not any("box=1" in f for f in gold_filters)


def test_generate_and_render_clip_caption_style(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    (tmp_path / "source.mp4").write_bytes(b"dummy")
    analysis_file = tmp_path / "analysis.json"
    analysis_file.write_text(
        json.dumps({
            "clips": [
                {"id": "clip_001", "title": "Clip 1", "start": 0.0, "end": 5.0, "reason": "Test"}
            ],
            "generation_options": {}
        }),
        encoding="utf-8",
    )

    captured_generate = {}
    def mock_create_clip_gen(source_path, output_path, start_time, end_time, **kwargs):
        captured_generate.update(kwargs)
        output_path.write_bytes(b"generated clip")

    monkeypatch.setattr("app.services.clip_generator.create_clip", mock_create_clip_gen)

    clips = generate_clips(tmp_path, caption_style="bold_emerald")
    assert len(clips) == 1
    assert clips[0]["caption_style"] == "bold_emerald"
    assert captured_generate.get("caption_style") == "bold_emerald"

    saved = json.loads(analysis_file.read_text(encoding="utf-8"))
    assert saved.get("generation_options", {}).get("caption_style") == "bold_emerald"

    # Now render_single_clip with clean_gold
    captured_render = {}
    def mock_create_clip_render(source_path, output_path, start_time, end_time, **kwargs):
        captured_render.update(kwargs)
        output_path.write_bytes(b"re-rendered clip")

    monkeypatch.setattr("app.services.clip_generator.create_clip", mock_create_clip_render)

    updated = render_single_clip(tmp_path, "clip_001", caption_style="clean_gold")
    assert updated["caption_style"] == "clean_gold"
    assert captured_render.get("caption_style") == "clean_gold"

    saved2 = json.loads(analysis_file.read_text(encoding="utf-8"))
    assert saved2.get("generation_options", {}).get("caption_style") == "clean_gold"


def test_generate_and_render_clip_caption_animation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    (tmp_path / "source.mp4").write_bytes(b"dummy")
    analysis_file = tmp_path / "analysis.json"
    analysis_file.write_text(
        json.dumps({
            "clips": [
                {"id": "clip_001", "title": "Clip 1", "start": 0.0, "end": 5.0, "reason": "Test"}
            ],
            "generation_options": {}
        }),
        encoding="utf-8",
    )

    captured_generate = {}

    def mock_create_clip_gen(source_path, output_path, start_time, end_time, **kwargs):
        captured_generate.update(kwargs)
        output_path.write_bytes(b"generated clip")

    monkeypatch.setattr("app.services.clip_generator.create_clip", mock_create_clip_gen)

    clips = generate_clips(tmp_path, caption_style="punch", caption_animation="pop")
    assert len(clips) == 1
    assert clips[0]["caption_style"] == "punch"
    assert clips[0]["caption_animation"] == "pop"
    assert captured_generate.get("caption_style") == "punch"
    assert captured_generate.get("caption_animation") == "pop"

    saved = json.loads(analysis_file.read_text(encoding="utf-8"))
    assert saved.get("generation_options", {}).get("caption_style") == "punch"
    assert saved.get("generation_options", {}).get("caption_animation") == "pop"

    # Now render_single_clip with sweep
    captured_render = {}

    def mock_create_clip_render(source_path, output_path, start_time, end_time, **kwargs):
        captured_render.update(kwargs)
        output_path.write_bytes(b"re-rendered clip")

    monkeypatch.setattr("app.services.clip_generator.create_clip", mock_create_clip_render)

    updated = render_single_clip(tmp_path, "clip_001", caption_style="karaoke", caption_animation="sweep")
    assert updated["caption_style"] == "karaoke"
    assert updated["caption_animation"] == "sweep"
    assert captured_render.get("caption_style") == "karaoke"
    assert captured_render.get("caption_animation") == "sweep"

    saved2 = json.loads(analysis_file.read_text(encoding="utf-8"))
    assert saved2.get("generation_options", {}).get("caption_style") == "karaoke"
    assert saved2.get("generation_options", {}).get("caption_animation") == "sweep"


def test_create_clip_integration_with_ass(tmp_path: Path):
    import subprocess
    from app.services.video_editor import create_clip, find_ffmpeg, has_ass_filter

    ffmpeg_path = find_ffmpeg()
    if not ffmpeg_path or not has_ass_filter(ffmpeg_path):
        pytest.skip("FFmpeg with libass not available")

    source_path = tmp_path / "source.mp4"
    output_path = tmp_path / "output.mp4"

    # Generate a tiny 0.5s source video
    cmd = [
        ffmpeg_path,
        "-y",
        "-f", "lavfi", "-i", "testsrc=size=640x360:rate=10",
        "-f", "lavfi", "-i", "sine=frequency=1000:sample_rate=48000",
        "-t", "0.5",
        "-c:v", "libx264",
        "-c:a", "aac",
        str(source_path),
    ]
    subprocess.run(cmd, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    subtitles = [
        {
            "start": 0.0,
            "end": 0.5,
            "words": [
                {"start": 0.0, "end": 0.25, "text": "Clip"},
                {"start": 0.25, "end": 0.5, "text": "Robin"},
            ],
        }
    ]

    create_clip(
        source_path=source_path,
        output_path=output_path,
        start_time=0.0,
        end_time=0.5,
        subtitle_segments=subtitles,
        show_subtitles=True,
        caption_style="robin",
        caption_animation="grow",
        top_line="Testing ASS",
    )

    assert output_path.is_file()
    assert output_path.stat().st_size > 1000


def test_create_clip_classic_drawtext_regression(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from app.services.video_editor import create_clip

    source = tmp_path / "source.mp4"
    source.write_bytes(b"dummy")
    output = tmp_path / "output.mp4"

    monkeypatch.setattr("app.services.video_editor.find_ffmpeg", lambda: "ffmpeg")
    monkeypatch.setattr("app.services.video_editor.has_audio_stream", lambda *args: True)
    monkeypatch.setattr("app.services.video_editor.find_watermark_file", lambda: None)
    monkeypatch.setattr("app.services.video_editor.has_ass_filter", lambda *args: True)

    captured_filter_content = []

    class MockProcess:
        returncode = 0
        def communicate(self, timeout=None):
            return ("", "")

    def mock_popen(cmd, *args, **kwargs):
        cwd = kwargs.get("cwd")
        if cwd and (Path(cwd) / "filter-complex.txt").is_file():
            captured_filter_content.append((Path(cwd) / "filter-complex.txt").read_text(encoding="utf-8"))
        elif cwd and (Path(cwd) / "video-filters.txt").is_file():
            captured_filter_content.append((Path(cwd) / "video-filters.txt").read_text(encoding="utf-8"))
        output.write_bytes(b"rendered")
        return MockProcess()

    monkeypatch.setattr("subprocess.Popen", mock_popen)

    subtitles = [
        {
            "start": 0.0,
            "end": 2.0,
            "text": "Hello world",
            "words": [
                {"start": 0.0, "end": 1.0, "text": "Hello"},
                {"start": 1.0, "end": 2.0, "text": "world"},
            ],
        }
    ]

    create_clip(
        source_path=source,
        output_path=output,
        start_time=0.0,
        end_time=2.0,
        subtitle_segments=subtitles,
        show_subtitles=True,
        caption_style="classic",
    )

    assert len(captured_filter_content) == 1
    filter_text = captured_filter_content[0]
    # Classic MUST use drawtext, never ass
    assert "ass=" not in filter_text
    assert "captions.ass" not in filter_text
    assert "drawtext=" in filter_text
    assert "box=1:boxcolor=black@0.55" in filter_text
    assert "fontcolor=yellow" in filter_text
    assert "fontsize=34" in filter_text


def test_create_clip_true_9_16_without_watermark_retains_audio(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from app.services.video_editor import create_clip

    source = tmp_path / "source.mp4"
    source.write_bytes(b"dummy_source")
    output = tmp_path / "output.mp4"

    monkeypatch.setattr("app.services.video_editor.find_ffmpeg", lambda: "ffmpeg")
    monkeypatch.setattr("app.services.video_editor.has_audio_stream", lambda *args: True)
    monkeypatch.setattr("app.services.video_editor.find_watermark_file", lambda: None)
    monkeypatch.setattr("app.services.video_editor.has_ass_filter", lambda *args: True)

    captured_command = []

    class MockProcess:
        returncode = 0
        def communicate(self, timeout=None):
            return ("", "")

    def mock_popen(cmd, *args, **kwargs):
        captured_command.extend(cmd)
        output.write_bytes(b"rendered")
        return MockProcess()

    monkeypatch.setattr("subprocess.Popen", mock_popen)

    create_clip(
        source_path=source,
        output_path=output,
        start_time=0.0,
        end_time=4.0,
        framing_mode="true_9_16",
        caption_style="robin",
        show_subtitles=True,
        subtitle_segments=[{"start": 0.0, "end": 2.0, "text": "test", "words": [{"start": 0.0, "end": 2.0, "text": "test"}]}],
    )

    # Audio MUST NOT be dropped when watermark is absent and ASS subtitles are enabled in true_9_16!
    assert "-map" in captured_command
    assert "[v]" in captured_command
    assert "0:a?" in captured_command
    assert "aac" in captured_command


def test_create_clip_all_caption_styles_retain_audio(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from app.services.video_editor import create_clip

    source = tmp_path / "source.mp4"
    source.write_bytes(b"dummy")

    monkeypatch.setattr("app.services.video_editor.find_ffmpeg", lambda: "ffmpeg")
    monkeypatch.setattr("app.services.video_editor.has_audio_stream", lambda *args: True)
    monkeypatch.setattr("app.services.video_editor.has_ass_filter", lambda *args: True)

    from app.services.caption_styles import CAPTION_STYLES

    for style in CAPTION_STYLES:
        for framing in ["true_9_16", "square_rounded", "standard"]:
            output = tmp_path / f"out_{style}_{framing}.mp4"
            captured = []

            class MockProcess:
                returncode = 0
                def communicate(self, timeout=None):
                    return ("", "")

            def mock_popen(cmd, *args, **kwargs):
                captured.extend(cmd)
                output.write_bytes(b"data")
                return MockProcess()

            monkeypatch.setattr("subprocess.Popen", mock_popen)

            create_clip(
                source_path=source,
                output_path=output,
                start_time=0.0,
                end_time=3.0,
                framing_mode=framing,
                caption_style=style,
                show_subtitles=True,
                subtitle_segments=[{"start": 0.0, "end": 1.5, "text": "hello", "words": [{"start": 0.0, "end": 1.5, "text": "hello"}]}],
            )

            assert "0:a?" in captured, f"Missing audio mapping for style {style} in framing {framing}"
            assert "aac" in captured, f"Missing aac audio codec for style {style} in framing {framing}"
            assert "[v]" in captured, f"Missing video stream mapping for style {style} in framing {framing}"


def test_create_clip_no_audio_stream_adds_an(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from app.services.video_editor import create_clip

    source = tmp_path / "source.mp4"
    source.write_bytes(b"dummy")
    output = tmp_path / "output_no_audio.mp4"

    monkeypatch.setattr("app.services.video_editor.find_ffmpeg", lambda: "ffmpeg")
    monkeypatch.setattr("app.services.video_editor.has_audio_stream", lambda *args: False)

    captured = []

    class MockProcess:
        returncode = 0
        def communicate(self, timeout=None):
            return ("", "")

    def mock_popen(cmd, *args, **kwargs):
        captured.extend(cmd)
        output.write_bytes(b"data")
        return MockProcess()

    monkeypatch.setattr("subprocess.Popen", mock_popen)

    create_clip(
        source_path=source,
        output_path=output,
        start_time=0.0,
        end_time=3.0,
        framing_mode="true_9_16",
    )

    assert "-an" in captured
    assert "0:a?" not in captured


def test_youtube_download_failure_message(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from app.routes.download import run_background_download, DOWNLOAD_JOBS, DOWNLOAD_JOBS_LOCK

    project_dir = tmp_path / "project_fail"
    project_dir.mkdir()
    output_file = project_dir / "source.mp4"

    def mock_download_fail(*args, **kwargs):
        raise RuntimeError("HTTP 403: Forbidden - anti-bot challenge")

    monkeypatch.setattr("app.routes.download.download_video", mock_download_fail)

    with DOWNLOAD_JOBS_LOCK:
        DOWNLOAD_JOBS["test_fail_proj"] = {"status": "queued"}

    run_background_download("test_fail_proj", "https://youtube.com/watch?v=123", output_file, project_dir)

    with DOWNLOAD_JOBS_LOCK:
        job = DOWNLOAD_JOBS["test_fail_proj"]

    assert job["status"] == "failed"
    assert "unavailable to download" in job["error"].lower()
    assert "local video file" in job["error"].lower()


def test_build_subtitle_filters_all_six_styles(tmp_path: Path):
    from app.services.video_editor import _build_subtitle_filters

    segments = [
        {
            "start": 0.0,
            "end": 2.0,
            "text": "Hello world",
            "words": [
                {"start": 0.0, "end": 1.0, "text": "Hello"},
                {"start": 1.0, "end": 2.0, "text": "world"},
            ],
        }
    ]

    robin_dir = tmp_path / "robin"
    robin_dir.mkdir()
    robin_filters = _build_subtitle_filters(
        0.0, 2.0, subtitle_segments=segments, subtitle_directory=robin_dir, caption_style="robin"
    )
    assert any("fontcolor=0x34d399" in f for f in robin_filters)
    assert not any("box=1" in f for f in robin_filters)
    assert (robin_dir / "subtitle-0.txt").read_text(encoding="utf-8") == "HELLO WORLD"

    punch_dir = tmp_path / "punch"
    punch_dir.mkdir()
    punch_filters = _build_subtitle_filters(
        0.0, 2.0, subtitle_segments=segments, subtitle_directory=punch_dir, caption_style="punch"
    )
    assert any("fontcolor=0xf7c204" in f for f in punch_filters)
    assert not any("box=1" in f for f in punch_filters)
    assert (punch_dir / "subtitle-0.txt").read_text(encoding="utf-8") == "HELLO WORLD"

    clean_dir = tmp_path / "clean"
    clean_dir.mkdir()
    clean_filters = _build_subtitle_filters(
        0.0, 2.0, subtitle_segments=segments, subtitle_directory=clean_dir, caption_style="clean"
    )
    assert any("fontcolor=white" in f for f in clean_filters)
    assert any("fontcolor=0xcccccc" in f for f in clean_filters)
    assert not any("box=1" in f for f in clean_filters)

    pill_dir = tmp_path / "pill"
    pill_dir.mkdir()
    pill_filters = _build_subtitle_filters(
        0.0, 2.0, subtitle_segments=segments, subtitle_directory=pill_dir, caption_style="pill"
    )
    assert any("fontcolor=0x34d399" in f for f in pill_filters)
    assert any("box=1:boxcolor=black@0.65" in f for f in pill_filters)

    karaoke_dir = tmp_path / "karaoke"
    karaoke_dir.mkdir()
    karaoke_filters = _build_subtitle_filters(
        0.0, 2.0, subtitle_segments=segments, subtitle_directory=karaoke_dir, caption_style="karaoke"
    )
    assert any("fontcolor=0x34d399" in f for f in karaoke_filters)
    assert any("fontcolor=0x999999" in f for f in karaoke_filters)
    assert not any("box=1" in f for f in karaoke_filters)

    marker_dir = tmp_path / "marker"
    marker_dir.mkdir()
    marker_filters = _build_subtitle_filters(
        0.0, 2.0, subtitle_segments=segments, subtitle_directory=marker_dir, caption_style="marker"
    )
    assert any("box=1:boxcolor=0xfacc15@0.96" in f for f in marker_filters)
    assert any("fontcolor=0xdc2626" in f for f in marker_filters)
    assert (marker_dir / "subtitle-0.txt").read_text(encoding="utf-8") == "HELLO WORLD"


def test_render_single_clip_respects_saved_watermark_false_when_not_overridden(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    (tmp_path / "source.mp4").write_bytes(b"mock video")
    analysis_file = tmp_path / "analysis.json"
    analysis_file.write_text(
        json.dumps({
            "clips": [
                {"id": "clip_001", "title": "Clip 1", "start": 0.0, "end": 10.0, "reason": "Test"}
            ],
            "generation_options": {
                "show_subtitles": True,
                "show_watermark": False,
                "framing_mode": "standard",
                "caption_style": "robin",
            },
        }),
        encoding="utf-8",
    )

    captured = {}

    def mock_create_clip(source_path, output_path, start_time, end_time, **kwargs):
        captured.update(kwargs)
        output_path.write_bytes(b"single clip without watermark")

    monkeypatch.setattr("app.services.clip_generator.create_clip", mock_create_clip)

    result = render_single_clip(
        tmp_path,
        "clip_001",
        top_line="POV: Watermark stays off",
    )
    assert result["top_line"] == "POV: Watermark stays off"
    assert captured.get("show_watermark") is False


def test_generate_clips_reanalyzes_when_duration_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    (tmp_path / "source.mp4").write_bytes(b"mock video")
    (tmp_path / "transcript.json").write_text(
        json.dumps({
            "segments": [
                {"start": 0.0, "end": 30.0, "text": "First thirty seconds"},
                {"start": 30.0, "end": 60.0, "text": "Second thirty seconds"},
            ]
        }),
        encoding="utf-8",
    )
    analysis_file = tmp_path / "analysis.json"
    analysis_file.write_text(
        json.dumps({
            "clips": [
                {"id": "clip_001", "title": "Old 30s Clip", "start": 0.0, "end": 30.0}
            ],
            "generation_options": {
                "clip_duration_seconds": 30,
            },
        }),
        encoding="utf-8",
    )

    reanalyzed = {"called": False, "max_clip_seconds": None}

    def mock_create_analysis(proj_dir, max_clip_seconds=30.0, max_clips=None):
        reanalyzed["called"] = True
        reanalyzed["max_clip_seconds"] = max_clip_seconds
        return {
            "clips": [
                {"id": "clip_001", "title": "New 15s Clip", "start": 0.0, "end": 15.0}
            ]
        }

    monkeypatch.setattr("app.services.clip_generator.create_mock_analysis", mock_create_analysis)
    monkeypatch.setattr(
        "app.services.clip_generator.create_clip",
        lambda src, out, s, e, **kw: out.write_bytes(b"rendered"),
    )

    results = generate_clips(tmp_path, max_clip_seconds=15)
    assert reanalyzed["called"] is True
    assert reanalyzed["max_clip_seconds"] == 15
    assert results[0]["duration"] == 15.0

def test_find_ffmpeg_priority(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import os
    from app.services.video_editor import find_ffmpeg, find_ffprobe, VideoEditorError

    # 1. shutil.which priority
    monkeypatch.setattr("shutil.which", lambda cmd: "/custom/path/ffmpeg" if cmd == "ffmpeg" else None)
    assert find_ffmpeg() == "/custom/path/ffmpeg"

    # 2. Env var priority
    monkeypatch.setattr("shutil.which", lambda cmd: None)
    dummy_ffmpeg = tmp_path / "env_ffmpeg.exe"
    dummy_ffmpeg.write_bytes(b"exe")
    monkeypatch.setenv("CLIPROBIN_FFMPEG_PATH", str(dummy_ffmpeg))
    assert find_ffmpeg() == str(dummy_ffmpeg)

    # 3. Resource dir priority
    monkeypatch.delenv("CLIPROBIN_FFMPEG_PATH")
    res_dir = tmp_path / "resources"
    (res_dir / "bin").mkdir(parents=True)
    res_ffmpeg = res_dir / "bin" / ("ffmpeg.exe" if os.name == "nt" else "ffmpeg")
    res_ffmpeg.write_bytes(b"exe")
    monkeypatch.setenv("CLIPROBIN_RESOURCE_DIR", str(res_dir))
    assert find_ffmpeg() == str(res_ffmpeg)

    # 4. find_ffprobe with sibling
    res_ffprobe = res_dir / "bin" / ("ffprobe.exe" if os.name == "nt" else "ffprobe")
    res_ffprobe.write_bytes(b"exe")
    assert find_ffprobe(str(res_ffmpeg)) == str(res_ffprobe)


def test_find_ffmpeg_missing_raises(monkeypatch: pytest.MonkeyPatch):
    from app.services.video_editor import find_ffmpeg, VideoEditorError

    monkeypatch.setattr("shutil.which", lambda cmd: None)
    monkeypatch.delenv("CLIPROBIN_FFMPEG_PATH", raising=False)
    monkeypatch.delenv("FFMPEG_PATH", raising=False)
    monkeypatch.delenv("CLIPROBIN_FFMPEG_DIR", raising=False)
    monkeypatch.delenv("CLIPROBIN_RESOURCE_DIR", raising=False)
    monkeypatch.setattr("sys.executable", "nonexistent/python.exe")
    monkeypatch.setattr("pathlib.Path.is_file", lambda self: False)
    monkeypatch.setattr("pathlib.Path.is_dir", lambda self: False)

    with pytest.raises(VideoEditorError, match="FFmpeg was not found"):
        find_ffmpeg(auto_download=False)


def test_create_clip_gaming_split_filter_graph_and_audio(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from app.services.video_editor import create_clip

    source_video = tmp_path / "source.mp4"
    source_video.write_bytes(b"dummy gaming video" * 20)
    output_video = tmp_path / "clips" / "clip_001.mp4"
    watermark_img = tmp_path / "wm.png"
    watermark_img.write_bytes(b"png")

    captured: dict[str, object] = {}

    class DummyPopen:
        def __init__(self, cmd, cwd=None, **kwargs):
            captured["cmd"] = cmd
            filter_file = Path(cwd) / "filter-complex.txt"
            captured["filter_graph"] = filter_file.read_text(encoding="utf-8")
            output_video.parent.mkdir(parents=True, exist_ok=True)
            output_video.write_bytes(b"rendered gaming mp4")
            self.returncode = 0

        def communicate(self, timeout=None):
            return "", ""

    monkeypatch.setattr("app.services.video_editor.find_ffmpeg", lambda *a, **kw: "ffmpeg")
    monkeypatch.setattr("app.services.video_editor.has_audio_stream", lambda *a, **kw: True)
    monkeypatch.setattr("app.services.video_editor.has_ass_filter", lambda *a, **kw: True)
    monkeypatch.setattr("app.services.video_editor.find_watermark_file", lambda *a, **kw: watermark_img)
    monkeypatch.setattr("app.services.smart_framing.probe_video_dimensions", lambda *a, **kw: (1920, 1080))
    monkeypatch.setattr("subprocess.Popen", DummyPopen)

    create_clip(
        source_video,
        output_video,
        start_time=0.0,
        end_time=15.0,
        subtitle_segments=[{"start": 1.0, "end": 3.0, "text": "Insane clutch", "words": [{"start": 1.0, "end": 2.0, "text": "Insane"}, {"start": 2.0, "end": 3.0, "text": "clutch"}]}],
        show_subtitles=True,
        show_watermark=True,
        framing_mode="gaming_split",
        caption_style="robin",
        webcam_preset="top_left",
        webcam_zoom=3.2,
    )

    fg = str(captured["filter_graph"])
    cmd = list(captured["cmd"])  # type: ignore[arg-type]
    assert "[0:v]split=2[v_game_src][v_cam_src]" in fg
    assert "scale=720:640,setsar=1[v_top]" in fg
    assert "x='0':y='0',scale=720:640,setsar=1[v_bot]" in fg
    assert "[v_top][v_bot]vstack=inputs=2" in fg
    assert "ass=captions.ass:fontsdir=fonts" in fg
    assert "0:a?" in cmd


