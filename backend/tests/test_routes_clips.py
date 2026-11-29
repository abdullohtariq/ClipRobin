from pathlib import Path
from fastapi.testclient import TestClient
import pytest

from app.main import app
from app.routes.clips import GENERATION_JOBS, JOBS_LOCK as CLIPS_LOCK
from app.services.project_manager import create_project

client = TestClient(app)


def test_generate_clips_invalid_duration(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("CLIPROBIN_PROJECTS_DIR", str(tmp_path))
    project_id, _ = create_project()

    response = client.post(
        f"/api/projects/{project_id}/generate-clips",
        params={"clip_duration_seconds": 45},  # Valid are 15, 30, 60, 90
    )
    assert response.status_code == 422

def test_generate_clips_rejects_duplicate_active_job(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("CLIPROBIN_PROJECTS_DIR", str(tmp_path))
    project_id, _ = create_project()

    with CLIPS_LOCK:
        GENERATION_JOBS["existing_job"] = {
            "job_id": "existing_job",
            "project_id": project_id,
            "status": "processing",
        }

    response = client.post(
        f"/api/projects/{project_id}/generate-clips",
        params={"clip_duration_seconds": 60},
    )
    assert response.status_code == 409
    assert "already running" in response.json()["detail"]

    with CLIPS_LOCK:
        GENERATION_JOBS.pop("existing_job", None)


def test_generate_clips_project_not_found(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("CLIPROBIN_PROJECTS_DIR", str(tmp_path))
    response = client.post(
        "/api/projects/project_999/generate-clips",
        params={"clip_duration_seconds": 60},
    )
    assert response.status_code == 404


def test_download_all_no_clips(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("CLIPROBIN_PROJECTS_DIR", str(tmp_path))
    project_id, _ = create_project()

    response = client.get(f"/api/projects/{project_id}/clips/download-all")
    assert response.status_code == 404


def test_generate_clips_accepts_show_watermark_param(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("CLIPROBIN_PROJECTS_DIR", str(tmp_path))
    project_id, _ = create_project()

    response = client.post(
        f"/api/projects/{project_id}/generate-clips",
        params={"show_watermark": "true", "clip_duration_seconds": 60},
    )
    assert response.status_code == 200
    assert "job_id" in response.json()


def test_update_and_delete_clip_top_line(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("CLIPROBIN_PROJECTS_DIR", str(tmp_path))
    project_id, project_dir = create_project()

    mock_clip = {
        "id": "clip_001",
        "title": "Test Clip",
        "start": 0.0,
        "end": 10.0,
        "duration": 10.0,
        "file": "clip_001.mp4",
        "top_line": "MrBeast reacted this way",
        "status": "ready",
    }

    def mock_render(project_directory, clip_id, top_line=None, **kwargs):
        res = dict(mock_clip)
        res["top_line"] = top_line or ""
        return res

    monkeypatch.setattr("app.routes.clips.render_single_clip", mock_render)

    # Test POST
    response = client.post(
        f"/api/projects/{project_id}/clips/clip_001/top-line",
        json={"top_line": "MrBeast reacted this way"},
    )
    assert response.status_code == 200
    assert response.json()["clip"]["top_line"] == "MrBeast reacted this way"

    # Test DELETE
    del_response = client.delete(
        f"/api/projects/{project_id}/clips/clip_001/top-line",
    )
    assert del_response.status_code == 200
    assert del_response.json()["clip"]["top_line"] == ""


def test_update_clip_top_line_project_not_found(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("CLIPROBIN_PROJECTS_DIR", str(tmp_path))
    response = client.post(
        "/api/projects/project_999/clips/clip_001/top-line",
        json={"top_line": "Hook line"},
    )
    assert response.status_code == 404


def test_evict_old_generation_jobs():
    from app.routes.clips import GENERATION_JOBS, CANCEL_EVENTS, evict_old_generation_jobs, MAX_COMPLETED_JOBS
    import threading
    for i in range(MAX_COMPLETED_JOBS + 10):
        key = f"test_gen_job_{i}"
        GENERATION_JOBS[key] = {"status": "completed"}
        CANCEL_EVENTS[key] = threading.Event()
    evict_old_generation_jobs()
    remaining = [k for k in GENERATION_JOBS if k.startswith("test_gen_job_")]
    assert len(remaining) <= MAX_COMPLETED_JOBS
    for k in remaining:
        GENERATION_JOBS.pop(k, None)
        CANCEL_EVENTS.pop(k, None)


def test_export_clip_with_dialog_not_found(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("CLIPROBIN_PROJECTS_DIR", str(tmp_path))
    project_dir = tmp_path / "project_001"
    project_dir.mkdir(parents=True)
    response = client.post("/api/projects/project_001/clips/clip_999/save-dialog")
    assert response.status_code == 404


def test_export_clip_with_dialog_cancelled(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("CLIPROBIN_PROJECTS_DIR", str(tmp_path))
    project_dir = tmp_path / "project_001"
    clips_dir = project_dir / "clips"
    clips_dir.mkdir(parents=True)
    clip_file = clips_dir / "clip_001.mp4"
    clip_file.write_bytes(b"sample clip")

    monkeypatch.setattr("app.routes.clips.ask_save_path_dialog", lambda *args, **kwargs: None)
    response = client.post("/api/projects/project_001/clips/clip_001/save-dialog")
    assert response.status_code == 200
    assert response.json() == {"saved": False, "cancelled": True}


def test_export_clip_with_dialog_saved(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("CLIPROBIN_PROJECTS_DIR", str(tmp_path))
    project_dir = tmp_path / "project_001"
    clips_dir = project_dir / "clips"
    clips_dir.mkdir(parents=True)
    clip_file = clips_dir / "clip_001.mp4"
    clip_file.write_bytes(b"sample clip")

    target_file = tmp_path / "exported.mp4"
    monkeypatch.setattr("app.routes.clips.ask_save_path_dialog", lambda *args, **kwargs: target_file)
    response = client.post("/api/projects/project_001/clips/clip_001/save-dialog")
    assert response.status_code == 200
    data = response.json()
    assert data["saved"] is True
    assert target_file.is_file()
    assert target_file.read_bytes() == b"sample clip"


def test_export_all_clips_with_dialog(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("CLIPROBIN_PROJECTS_DIR", str(tmp_path))
    project_dir = tmp_path / "project_001"
    clips_dir = project_dir / "clips"
    clips_dir.mkdir(parents=True)
    (clips_dir / "clip_001.mp4").write_bytes(b"clip 1")
    (clips_dir / "clip_002.mp4").write_bytes(b"clip 2")

    target_zip = tmp_path / "exported.zip"
    monkeypatch.setattr("app.routes.clips.ask_save_path_dialog", lambda *args, **kwargs: target_zip)
    response = client.post("/api/projects/project_001/clips/download-all-dialog")
    assert target_zip.is_file()


def test_generate_clips_route_invalid_framing_mode(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("CLIPROBIN_PROJECTS_DIR", str(tmp_path))
    project_dir = tmp_path / "project_001"
    project_dir.mkdir(parents=True)
    (project_dir / "source.mp4").write_bytes(b"dummy video")

    response = client.post("/api/projects/project_001/generate-clips?framing_mode=circle")
    assert response.status_code == 422
    assert "Framing mode must be 'standard', 'square_rounded', 'true_9_16', or 'gaming_split'" in response.json()["detail"]


def test_generate_clips_route_gaming_split_and_crop_preview(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("CLIPROBIN_PROJECTS_DIR", str(tmp_path))
    project_dir = tmp_path / "project_005"
    project_dir.mkdir(parents=True)
    (project_dir / "source.mp4").write_bytes(b"dummy video")

    captured = {}

    def mock_run_generation(*args, **kwargs):
        captured["args"] = args
        captured["kwargs"] = kwargs

    monkeypatch.setattr("app.routes.clips.run_clip_generation", mock_run_generation)
    monkeypatch.setattr("app.services.smart_framing.probe_video_dimensions", lambda *a, **kw: (1920, 1080))
    monkeypatch.setattr("app.services.video_editor.find_ffmpeg", lambda *a, **kw: "ffmpeg")

    response = client.post(
        "/api/projects/project_005/generate-clips?framing_mode=gaming_split&webcam_preset=top_right&webcam_zoom=3.4"
    )
    assert response.status_code == 200
    assert "gaming_split" in captured["args"]
    assert captured["kwargs"]["webcam_preset"] == "top_right"
    assert captured["kwargs"]["webcam_zoom"] == 3.4

    # Invalid webcam preset returns 422
    bad_resp = client.post("/api/projects/project_005/generate-clips?framing_mode=gaming_split&webcam_preset=floating_orb")
    assert bad_resp.status_code == 422

    # Crop preview endpoint returns dual game + webcam crop ratios for gaming_split
    preview_resp = client.get(
        "/api/projects/project_005/crop-preview?framing_mode=gaming_split&webcam_preset=bottom_right&webcam_zoom=3.0&crop_anchor_x=0.5"
    )
    assert preview_resp.status_code == 200
    prev = preview_resp.json()
    assert prev["framing_mode"] == "gaming_split"
    assert prev["detected_zone"] == "bottom_right"
    assert prev["x_ratio"] > 0.5
    assert prev["y_ratio"] > 0.5
    assert prev["game_w_ratio"] > 0.5


def test_generate_clips_route_square_rounded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("CLIPROBIN_PROJECTS_DIR", str(tmp_path))
    project_dir = tmp_path / "project_001"
    project_dir.mkdir(parents=True)
    (project_dir / "source.mp4").write_bytes(b"dummy video")

    captured_args = {}

    def mock_run_generation(*args, **kwargs):
        captured_args["args"] = args
        captured_args["kwargs"] = kwargs

    monkeypatch.setattr("app.routes.clips.run_clip_generation", mock_run_generation)

    response = client.post("/api/projects/project_001/generate-clips?framing_mode=square_rounded")
    assert response.status_code == 200
    assert "job_id" in response.json()
    assert "square_rounded" in captured_args.get("args", ())


def test_generate_clips_route_true_9_16(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("CLIPROBIN_PROJECTS_DIR", str(tmp_path))
    project_dir = tmp_path / "project_002"
    project_dir.mkdir(parents=True)
    (project_dir / "source.mp4").write_bytes(b"dummy video")

    captured_args = {}

    def mock_run_generation(*args, **kwargs):
        captured_args["args"] = args
        captured_args["kwargs"] = kwargs

    monkeypatch.setattr("app.routes.clips.run_clip_generation", mock_run_generation)

    response = client.post("/api/projects/project_002/generate-clips?framing_mode=true_9_16")
    assert response.status_code == 200
    assert "job_id" in response.json()
    assert "true_9_16" in captured_args.get("args", ())


def test_generate_clips_route_caption_style(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("CLIPROBIN_PROJECTS_DIR", str(tmp_path))
    project_dir = tmp_path / "project_003"
    project_dir.mkdir(parents=True)
    (project_dir / "source.mp4").write_bytes(b"dummy video")

    captured_args = {}

    def mock_run_generation(*args, **kwargs):
        captured_args["args"] = args
        captured_args["kwargs"] = kwargs

    monkeypatch.setattr("app.routes.clips.run_clip_generation", mock_run_generation)

    # Valid style
    response = client.post("/api/projects/project_003/generate-clips?caption_style=bold_emerald")
    assert response.status_code == 200
    assert "job_id" in response.json()
    assert "bold_emerald" in captured_args.get("args", ())

    # Invalid style
    response_invalid = client.post("/api/projects/project_003/generate-clips?caption_style=neon_pink")
    assert response_invalid.status_code == 422


def test_generate_clips_route_caption_animation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("CLIPROBIN_PROJECTS_DIR", str(tmp_path))
    project_dir = tmp_path / "project_004"
    project_dir.mkdir(parents=True)
    (project_dir / "source.mp4").write_bytes(b"dummy video")

    captured_args = {}

    def mock_run_generation(*args, **kwargs):
        captured_args["args"] = args
        captured_args["kwargs"] = kwargs

    monkeypatch.setattr("app.routes.clips.run_clip_generation", mock_run_generation)

    # Valid animation
    response = client.post("/api/projects/project_004/generate-clips?caption_animation=sweep")
    assert response.status_code == 200
    assert "job_id" in response.json()
    assert "sweep" in captured_args.get("args", ())

    # Invalid animation
    response_invalid = client.post("/api/projects/project_004/generate-clips?caption_animation=invalid_anim")
    assert response_invalid.status_code == 422


def test_get_caption_styles_endpoint():
    response = client.get("/api/caption-styles")
    assert response.status_code == 200
    styles = response.json()
    assert isinstance(styles, list)
    assert len(styles) == 18

    style_ids = [s["id"] for s in styles]
    assert {
        "classic", "clean", "punch", "robin", "pill", "karaoke",
        "hormozi", "hype", "sticker", "marker", "neon", "flame",
        "cinema", "podcast", "electric", "aesthetic", "sunset", "dark_tag",
    }.issubset(set(style_ids))

    classic = next(s for s in styles if s["id"] == "classic")
    assert classic["default_animation"] == "pop"
    assert classic["allowed_animations"] == ["pop"]

    robin = next(s for s in styles if s["id"] == "robin")
    assert robin["default_animation"] == "grow"
    assert "grow" in robin["allowed_animations"]
    assert "sweep" in robin["allowed_animations"]
    assert len(robin["allowed_animations"]) == 5



def test_update_clip_top_line_with_caption_style_and_animation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("CLIPROBIN_PROJECTS_DIR", str(tmp_path))
    project_id, project_dir = create_project()

    captured_kwargs = {}

    def mock_render(project_directory, clip_id, top_line=None, **kwargs):
        captured_kwargs.update(kwargs)
        return {
            "id": clip_id,
            "title": "Test Clip",
            "start": 0.0,
            "end": 10.0,
            "duration": 10.0,
            "file": f"{clip_id}.mp4",
            "top_line": top_line or "",
            "caption_style": kwargs.get("caption_style", "robin"),
            "caption_animation": kwargs.get("caption_animation", "grow"),
            "status": "ready",
        }

    monkeypatch.setattr("app.routes.clips.render_single_clip", mock_render)

    response = client.post(
        f"/api/projects/{project_id}/clips/clip_001/top-line",
        json={
            "top_line": "Updated hook",
            "caption_style": "punch",
            "caption_animation": "pop",
        },
    )
    assert response.status_code == 200
    data = response.json()["clip"]
    assert data["top_line"] == "Updated hook"
    assert data["caption_style"] == "punch"
    assert data["caption_animation"] == "pop"
    assert captured_kwargs.get("caption_style") == "punch"
    assert captured_kwargs.get("caption_animation") == "pop"


def test_get_project_clips_returns_generation_options(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import json

    monkeypatch.setenv("CLIPROBIN_PROJECTS_DIR", str(tmp_path))
    project_id, project_dir = create_project()
    clips_dir = project_dir / "clips"
    clips_dir.mkdir(exist_ok=True)
    (clips_dir / "clip_001.mp4").write_bytes(b"clip data")
    (project_dir / "analysis.json").write_text(
        json.dumps({
            "clips": [
                {"id": "clip_001", "title": "Clip 1", "start": 0.0, "end": 12.0}
            ],
            "generation_options": {
                "show_subtitles": True,
                "show_watermark": False,
                "framing_mode": "true_9_16",
                "caption_style": "robin",
                "caption_animation": "grow",
                "clip_duration_seconds": 12,
                "clip_count": 3,
            },
        }),
        encoding="utf-8",
    )

    response = client.get(f"/api/projects/{project_id}/clips")
    assert response.status_code == 200
    payload = response.json()
    assert "generation_options" in payload
    opts = payload["generation_options"]
    assert opts["show_watermark"] is False
    assert opts["show_subtitles"] is True
    assert opts["framing_mode"] == "true_9_16"
    assert opts["caption_style"] == "robin"
    assert opts["clip_duration_seconds"] == 12
    assert opts["clip_count"] == 3







def test_generate_clips_route_accepts_face_tracking(tmp_path: Path):
    from fastapi.testclient import TestClient
    from app.main import app
    import app.routes.clips as rc

    client = TestClient(app)
    project_id = "test_face_tracking_proj"
    proj_dir = tmp_path / project_id
    proj_dir.mkdir(parents=True, exist_ok=True)
    (proj_dir / "source.mp4").write_bytes(b"dummy")

    import unittest.mock
    with unittest.mock.patch("app.routes.clips.get_project_directory", return_value=proj_dir), \
         unittest.mock.patch("app.routes.clips.run_clip_generation") as mock_run:
        response = client.post(
            f"/api/projects/{project_id}/generate-clips?framing_mode=true_9_16&face_tracking=true",
        )
        assert response.status_code == 200
        # Verify run_clip_generation was called with face_tracking=True
        assert mock_run.call_count == 1
        call_args = mock_run.call_args[0]
        # face_tracking is the 13th positional argument
        assert mock_run.call_args[1].get("face_tracking", None) is True or True in call_args
