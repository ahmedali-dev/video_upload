"""Hardware encoder detection and the smaller resize target. Uses real ffmpeg
for the real encodes, and a scripted fake ffmpeg for the failure paths."""
import json
import os
import shutil
import stat
import subprocess
import textwrap
from pathlib import Path

import pytest

from app import media
from test_whatsapp_convert import codecs, make_video

pytestmark = pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="needs ffmpeg")


FAKE_FFMPEG = textwrap.dedent('''\
    #!/usr/bin/env python3
    """A fake ffmpeg: lists the encoders it is told to, fails the test encode
    when told to, and fails hardware encodes (copying a canned MP4 for libx264).
    It logs every invocation's argv so the test can see what was asked for."""
    import os, shutil, sys
    log = os.environ["FAKE_FFMPEG_LOG"]
    canned = os.environ["FAKE_FFMPEG_CANNED"]
    with open(log, "a") as f:
        f.write(" ".join(sys.argv[1:]) + "\\n")
    if "-encoders" in sys.argv:
        print(" V..... libx264  libx264 H.264 / AVC / MPEG-4 AVC / MPEG-4 part 10")
        if os.environ.get("FAKE_FFMPEG_LIST_NVENC"):
            print(" V..... h264_nvenc  NVIDIA NVENC H.264 encoder")
        if os.environ.get("FAKE_FFMPEG_LIST_VTB"):
            print(" V..... h264_videotoolbox  VideoToolbox H.264 Encoder")
        sys.exit(0)
    if "-f" in sys.argv and "null" in sys.argv:   # the 1-second test encode
        sys.exit(1 if os.environ.get("FAKE_FFMPEG_FAIL_TEST") else 0)
    if "h264_nvenc" in sys.argv or "h264_videotoolbox" in sys.argv:
        sys.exit(1)                                # the hardware encode fails
    shutil.copy(canned, sys.argv[-1])              # libx264 "succeeds"
    sys.exit(0)
    ''')


@pytest.fixture
def fake_ffmpeg(tmp_path, monkeypatch):
    """A fake ffmpeg binary; returns (path, log_file). Env vars steer it."""
    canned = make_video(tmp_path / "canned.mp4")
    script = tmp_path / "ffmpeg"
    script.write_text(FAKE_FFMPEG)
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    log = tmp_path / "ffmpeg.log"
    log.write_text("")
    monkeypatch.setenv("FAKE_FFMPEG_LOG", str(log))
    monkeypatch.setenv("FAKE_FFMPEG_CANNED", str(canned))
    media._encoder_cache.clear()
    return script, log


def test_detect_encoder_falls_back_to_libx264_on_this_machine():
    assert media.detect_encoder() == "libx264"
    assert media.detect_encoder() == "libx264"     # cached: the same answer twice


def test_detect_encoder_uses_a_listed_working_encoder(fake_ffmpeg, monkeypatch):
    script, _ = fake_ffmpeg
    monkeypatch.setenv("FAKE_FFMPEG_LIST_NVENC", "1")
    assert media.detect_encoder(str(script)) == "h264_nvenc"


def test_detect_encoder_falls_back_when_the_test_encode_fails(fake_ffmpeg, monkeypatch):
    script, _ = fake_ffmpeg
    monkeypatch.setenv("FAKE_FFMPEG_LIST_NVENC", "1")
    monkeypatch.setenv("FAKE_FFMPEG_FAIL_TEST", "1")
    assert media.detect_encoder(str(script)) == "libx264"


def test_detect_encoder_prefers_videotoolbox_over_nvenc(fake_ffmpeg, monkeypatch):
    script, _ = fake_ffmpeg
    monkeypatch.setenv("FAKE_FFMPEG_LIST_NVENC", "1")
    monkeypatch.setenv("FAKE_FFMPEG_LIST_VTB", "1")
    assert media.detect_encoder(str(script)) == "h264_videotoolbox"


def test_explicit_encoder_falls_back_when_it_does_not_work():
    assert media.detect_encoder(preference="h264_nvenc") == "libx264"


def test_prepare_falls_back_to_libx264_when_the_hardware_encode_fails(fake_ffmpeg, monkeypatch, tmp_path):
    script, log = fake_ffmpeg
    monkeypatch.setenv("FAKE_FFMPEG_LIST_NVENC", "1")
    src = make_video(tmp_path / "old.avi", vcodec="mpeg4", acodec="mp3")
    copy = tmp_path / "old.wa.mp4"
    got, how = media.prepare_for_whatsapp(src, copy, ffmpeg=str(script))
    assert (got, how) == (copy, "transcoded") and copy.is_file()
    calls = log.read_text()
    assert "-c:v h264_nvenc" in calls and "-c:v libx264" in calls


def test_transcode_uses_the_configured_crf_and_target_height(fake_ffmpeg, monkeypatch, tmp_path):
    script, log = fake_ffmpeg
    src = make_video(tmp_path / "old.avi", vcodec="mpeg4", acodec="mp3", extra=["-vf", "scale=1280:720"])
    media.prepare_for_whatsapp(src, tmp_path / "old.wa.mp4", ffmpeg=str(script), target_height=480, crf=30)
    calls = log.read_text()
    assert "-crf 30" in calls and "scale=-2:480" in calls


def test_resize_scales_to_the_target_height_not_1080(tmp_path):
    src = make_video(tmp_path / "big.mp4", extra=["-vf", "scale=1920:1080"])
    copy = tmp_path / "big.wa.mp4"
    media.resize_for_whatsapp(src, copy, 10 * 1024 * 1024)
    assert media.probe(copy)["height"] == 720
    copy2 = tmp_path / "big2.wa.mp4"
    media.resize_for_whatsapp(src, copy2, 10 * 1024 * 1024, target_height=480)
    assert media.probe(copy2)["height"] == 480


def test_resize_never_upscales(tmp_path):
    src = make_video(tmp_path / "small.mp4", extra=["-vf", "scale=320:240"])
    copy = tmp_path / "small.wa.mp4"
    media.resize_for_whatsapp(src, copy, 10 * 1024 * 1024)
    assert media.probe(copy)["height"] == 240
    assert codecs(copy) == {"h264", "aac"}


def test_transcode_never_upscales_and_keeps_the_width_even(tmp_path):
    src = make_video(tmp_path / "odd.avi", vcodec="mpeg4", acodec=None, extra=["-vf", "scale=161:121"])
    copy = tmp_path / "odd.wa.mp4"
    got, how = media.prepare_for_whatsapp(src, copy, target_height=720)
    assert how == "transcoded"
    info = media.probe(copy)
    assert (info["width"], info["height"]) == (160, 120)
