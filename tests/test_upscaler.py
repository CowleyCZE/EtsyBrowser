import os
import subprocess
from unittest.mock import MagicMock, patch
from PIL import Image

import pytest

from automation import super_robot
from src.progress import Cancelled


@pytest.fixture
def sample_image():
    return Image.new("RGB", (100, 100), color=(128, 64, 32))


def test_upscaler_default_none_uses_standard_processing(sample_image, tmp_path, monkeypatch):
    monkeypatch.setattr(super_robot, "_PROJECT_CONFIG", {"image": {"upscaler": "none"}})
    mock_run = MagicMock()
    monkeypatch.setattr(super_robot, "_run_realesrgan_upscale", mock_run)

    super_robot.process_high_quality_print(sample_image, str(tmp_path), "TestArt")

    mock_run.assert_not_called()
    output_files = list(tmp_path.glob("*.jpg"))
    assert len(output_files) == len(super_robot.SQUARE_SIZES)


def test_upscaler_success(sample_image, tmp_path, monkeypatch):
    monkeypatch.setattr(
        super_robot,
        "_PROJECT_CONFIG",
        {
            "image": {
                "upscaler": "realesrgan",
                "upscaler_model": "realesrgan-x4plus",
                "upscaler_path": "tools/realesrgan/realesrgan-ncnn-vulkan",
            }
        },
    )

    ai_4x = Image.new("RGB", (400, 400), color=(100, 50, 25))
    mock_run = MagicMock(return_value=ai_4x)
    monkeypatch.setattr(super_robot, "_run_realesrgan_upscale", mock_run)

    super_robot.process_high_quality_print(sample_image, str(tmp_path), "TestArt")

    mock_run.assert_called_once()
    assert mock_run.call_args.kwargs["model_name"] == "realesrgan-x4plus"
    assert mock_run.call_args.kwargs["upscaler_path"] == "tools/realesrgan/realesrgan-ncnn-vulkan"
    output_files = list(tmp_path.glob("*.jpg"))
    assert len(output_files) == len(super_robot.SQUARE_SIZES)


def test_upscaler_missing_binary_falls_back(sample_image, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(
        super_robot,
        "_PROJECT_CONFIG",
        {
            "image": {
                "upscaler": "realesrgan",
                "upscaler_model": "realesrgan-x4plus",
                "upscaler_path": "non_existent_binary",
            }
        },
    )

    super_robot.process_high_quality_print(sample_image, str(tmp_path), "TestArt")

    captured = capsys.readouterr()
    assert "vracím se ke standardní metodě" in captured.out
    output_files = list(tmp_path.glob("*.jpg"))
    assert len(output_files) == len(super_robot.SQUARE_SIZES)


def test_upscaler_binary_failure_falls_back(sample_image, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(
        super_robot,
        "_PROJECT_CONFIG",
        {
            "image": {
                "upscaler": "realesrgan",
                "upscaler_model": "realesrgan-x4plus",
                "upscaler_path": "tools/realesrgan/realesrgan-ncnn-vulkan",
            }
        },
    )

    mock_run = MagicMock(side_effect=RuntimeError("GPU out of memory"))
    monkeypatch.setattr(super_robot, "_run_realesrgan_upscale", mock_run)

    super_robot.process_high_quality_print(sample_image, str(tmp_path), "TestArt")

    captured = capsys.readouterr()
    assert "AI upscale selhal" in captured.out
    assert "vracím se ke standardní metodě" in captured.out
    output_files = list(tmp_path.glob("*.jpg"))
    assert len(output_files) == len(super_robot.SQUARE_SIZES)


def test_upscaler_timeout_falls_back(sample_image, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(
        super_robot,
        "_PROJECT_CONFIG",
        {
            "image": {
                "upscaler": "realesrgan",
                "upscaler_model": "realesrgan-x4plus",
                "upscaler_path": "tools/realesrgan/realesrgan-ncnn-vulkan",
            }
        },
    )

    mock_run = MagicMock(side_effect=subprocess.TimeoutExpired(cmd=["test"], timeout=300))
    monkeypatch.setattr(super_robot, "_run_realesrgan_upscale", mock_run)

    super_robot.process_high_quality_print(sample_image, str(tmp_path), "TestArt")

    captured = capsys.readouterr()
    assert "AI upscale selhal" in captured.out
    assert "vracím se ke standardní metodě" in captured.out
    output_files = list(tmp_path.glob("*.jpg"))
    assert len(output_files) == len(super_robot.SQUARE_SIZES)


def test_upscaler_cancelled_raises(sample_image, tmp_path, monkeypatch):
    monkeypatch.setattr(
        super_robot,
        "_PROJECT_CONFIG",
        {
            "image": {
                "upscaler": "realesrgan",
                "upscaler_model": "realesrgan-x4plus",
                "upscaler_path": "tools/realesrgan/realesrgan-ncnn-vulkan",
            }
        },
    )

    mock_run = MagicMock(side_effect=Cancelled("Zrušeno uživatelem"))
    monkeypatch.setattr(super_robot, "_run_realesrgan_upscale", mock_run)

    with pytest.raises(Cancelled):
        super_robot.process_high_quality_print(sample_image, str(tmp_path), "TestArt")


def test_run_realesrgan_upscale_subprocess_execution(sample_image, tmp_path, monkeypatch):
    """Ověří, že _run_realesrgan_upscale spouští subprocess se seznamem argumentů a vrací načtený Image."""
    fake_bin = tmp_path / "fake_realesrgan"
    fake_bin.write_text("#!/bin/sh\n")
    fake_bin.chmod(0o755)

    def fake_popen(cmd, *args, **kwargs):
        # cmd: [resolved_bin, '-i', in_path, '-o', out_path, '-n', model_name, '-m', models_dir, '-s', '4']
        assert isinstance(cmd, list)
        assert "-s" in cmd and "4" in cmd
        out_idx = cmd.index("-o") + 1
        out_path = cmd[out_idx]
        # Vytvoř výstupní obrázek
        Image.new("RGB", (400, 400), color=(10, 20, 30)).save(out_path, "PNG")

        mock_proc = MagicMock()
        mock_proc.poll.return_value = 0
        mock_proc.communicate.return_value = ("stdout", "")
        return mock_proc

    monkeypatch.setattr(subprocess, "Popen", fake_popen)

    result_img = super_robot._run_realesrgan_upscale(
        sample_image,
        upscaler_path=str(fake_bin),
        model_name="realesrgan-x4plus",
        timeout=10.0,
    )

    assert result_img.size == (400, 400)
