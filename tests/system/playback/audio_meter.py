"""Cross-check the pre-mute device stream against independently rendered mono WAVs."""
import struct
import time


def now_ns():
    # Same epoch as Zig Io.Clock.awake. Older Python versions on macOS
    # subtract a process-local offset from time.monotonic_ns().
    return time.clock_gettime_ns(getattr(time, "CLOCK_UPTIME_RAW", time.CLOCK_MONOTONIC))


def check_pcm(checksum, frames, pcm):
    assert len(pcm) == frames * 4 and frames > 0
    # The device consumes two Float32 lanes per frame. Expand each mono
    # sample twice, keeping the exact bit patterns including negative zero.
    value = 0
    multiplier = 16777619
    square = multiplier * multiplier
    for (bits,) in struct.iter_unpack("<I", pcm):
        value = (value * square + bits * (multiplier + 1)) & 0xffffffffffffffff
    assert value != 0 and value == int(checksum), (frames, value, checksum)
    return str(value)


def check_device(state):
    assert state["silent"] and state["callbacks"] > 0 and state["peak"] > 0, state
    assert state["underruns"] == state["missingFrames"] == state["maxGapFrames"] == 0, state


def check_startup(device, stream):
    """Tie one stopped stream to its output unit, even when it was prewarmed."""
    def ordered(row, *keys):
        stamps = [row[key] for key in keys]
        assert all(type(n) is int and n >= 0 for n in stamps) and stamps == sorted(stamps), (keys, row)

    ordered(stream, "producerNs", "firstRenderNs", "firstBlockNs", "deviceAttachedNs",
            "firstCallbackNs", "stoppedNs")
    ordered(device, "openNs", "createdNs", "initNs", "openedNs", "startNs", "startedNs")
    # CoreAudio can pull silence before its start call returns. A stream
    # attaches only after the call succeeds and its own PCM is ready.
    ordered(device, "startNs", "firstCallbackNs")
    assert stream["deviceGeneration"] == device["generation"] > 0, (stream, device)
    assert device["callbacks"] >= stream["callbacks"] > 0, (stream, device)
    assert device["error"] is None and device["statusCode"] is None, device
    assert 0 < device["requestedNs"] and 0 < stream["startedNs"]
    offset = device["requestedNs"] - stream["startedNs"]
    assert offset + device["startedNs"] <= stream["deviceAttachedNs"], (stream, device)
    assert offset + device["firstCallbackNs"] <= stream["firstCallbackNs"], (stream, device)


def desktop_audio(audio):
    """Express the desktop's audio counters in playback.status spelling."""
    def name(key):
        head, *rest = key.split("_")
        return head + "".join(part.capitalize() for part in rest)

    return {name(k): v for k, v in audio.items()}


def live_revision(before, after, state):
    """Independent Float32 reference from two offline mono streams.

    before starts at playback origin and includes the overlap. after starts
    at the same content position as the first live update. These fixtures
    have at least a full overlap in both streams.
    """
    cut = state.get("firstUpdateFrame", state.get("first_update_frame"))
    count = state.get("firstBlendFrames", state.get("first_blend_frames"))
    assert count == 256, state
    assert len(before) >= 4*(cut+count) and len(after) >= 4*count
    pcm = bytearray(before[:cut*4] + after)
    for i in range(count-1):
        old = struct.unpack_from("<f", before, (cut+i)*4)[0]
        new = struct.unpack_from("<f", after, i*4)[0]
        if old != new:
            struct.pack_into("<f", pcm, (cut+i)*4, (old*(count-1-i) + new*(i+1))/count)
    return pcm


def status(client, session):
    return client.call("playback.status", session=session)


def wait_frames(client, session, n):
    # Leave long stretches without IPC, including the entire pre-edit part
    # of long playback. Use the device cursor to schedule the actual edit.
    deadline = time.monotonic() + n / 48000 + 5
    while True:
        state = status(client, session)
        remaining = n - state["outputFrames"]
        if remaining <= 0:
            return state
        assert time.monotonic() < deadline, state
        time.sleep(max(.002, remaining / 48000 - .015))


def wait_update(client, session, sent_ns):
    # This upper bound also includes JSON-RPC transport and polling.
    while True:
        state = status(client, session)
        elapsed = now_ns() - sent_ns
        if state.get("firstUpdateFrame") is not None:
            return elapsed
        assert elapsed < 2_000_000_000, state
        time.sleep(.002)
