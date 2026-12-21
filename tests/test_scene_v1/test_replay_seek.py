# Released under the MIT License. See LICENSE for details.
#
"""Replay seek snapshots must use the recording's stream protocol."""

import struct
from typing import TYPE_CHECKING

import pytest

from batools import apprun

if TYPE_CHECKING:
    from pathlib import Path


@pytest.mark.skipif(
    apprun.test_runs_disabled(), reason=apprun.test_runs_disabled_reason()
)
@pytest.mark.parametrize('protocol', [33, 37, 57])
def test_replay_seek(tmp_path: Path, protocol: int) -> None:
    """Seek both ways through a scene in legacy and compact replays."""
    # Uncompressed session messages, each prefixed with its byte length.
    # Add scene 0 at time 0, then advance base time in 50ms steps.
    header = struct.pack('<IH', 83749, protocol)
    if protocol >= 44:
        header += struct.pack('<I', 0)  # Empty asset package listing.
        scene = bytes([5, 1, 3, 2, 0, 0])
        step = bytes([4, 1, 2, 0, 100])  # Zigzag-encoded 50.
    else:
        scene = struct.pack('<BBHBii', 12, 1, 9, 2, 0, 0)
        step = struct.pack('<BBHBi', 8, 1, 5, 0, 50)
    replay = tmp_path / 'seek.brp'
    replay.write_bytes(header + scene + step * 400)

    # Allow several half-second snapshots to accumulate, then rewind,
    # seek within the cache, and fast-forward beyond it.
    proc = apprun.run_headless_capture(
        purpose='replay seek test',
        exec_code=f'''
import logging
import babase
import bascenev1 as bs
import _bascenev1

def start():
    _bascenev1.new_replay_session({str(replay)!r})
    babase.apptimer(2.5, seek)

deltas = iter([-1.5, 0.5, 2.0])

def seek():
    delta = next(deltas, None)
    if delta is not None:
        bs.seek_replay(delta)
        babase.apptimer(0.5, seek)
        return
    logging.warning('Replay still playing: %s', bs.is_in_replay())
    babase.quit()

babase.apptimer(4.0, start)
''',
        stop_pattern='Replay still playing:',
    )
    output = proc.stdout.decode(errors='replace')
    assert 'Replay still playing: True' in output, output[-3000:]
    assert 'Client session error' not in output
