"""melt can exit with success without sending a frame; that must not pass as a render."""
import sys
from pathlib import Path

import pytest

from open_edit.render.melt_runner import PipeRunError, run_pipe
from open_edit.render.pipe_builder import PipeCommands

FRAME = 64 * 64 * 3 // 2


def _commands(tmp_path: Path, empty_runs: int) -> PipeCommands:
    """A stand-in melt that sends nothing for its first empty_runs starts."""
    melt = (
        "import pathlib, sys; f = pathlib.Path(sys.argv[1]); n = len(f.read_text()) if f.exists() else 0; "
        f"f.write_text('x' * (n + 1)); n >= {empty_runs} and sys.stdout.buffer.write(bytes({FRAME} * 5))"
    )
    return PipeCommands(
        melt_video_cmd=[sys.executable, "-c", melt, str(tmp_path / "starts")],
        melt_audio_cmd=[],
        ffmpeg_cmd=["ffmpeg", "-y", "-f", "rawvideo", "-pix_fmt", "nv12", "-s", "64x64", "-framerate", "25",
                    "-i", "-", "-c:v", "libx264", str(tmp_path / "out.mp4")],
        audio_wav=tmp_path / "unused.wav",
    )


@pytest.mark.parametrize("empty_runs, starts", [(0, 1), (1, 2)])
def test_empty_video_is_rendered_again(tmp_path, empty_runs, starts):
    result = run_pipe(_commands(tmp_path, empty_runs), timeout_s=60)
    assert result.returncode == 0 and result.frames_encoded == 5
    assert len((tmp_path / "starts").read_text()) == starts


def test_video_that_stays_empty_is_an_error(tmp_path):
    with pytest.raises(PipeRunError, match="produced no picture"):
        run_pipe(_commands(tmp_path, 9), timeout_s=60)
    assert len((tmp_path / "starts").read_text()) == 2
