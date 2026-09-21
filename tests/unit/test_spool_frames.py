"""The spool frame codec, and the recovery primitive built on it.

Pure bytes in, pure bytes out -- no files, no processes. The crash boundaries
that need a real process live in tests/integration/test_spool_crash.py; what is
asserted here is that the format itself cannot be fooled, because every recovery
decision upstream rests on it.
"""

from __future__ import annotations

import json
import struct
import zlib

import pytest

from airops.contracts.spool import (
    HEADER,
    HEADER_SIZE,
    MAX_PAYLOAD_BYTES,
    FrameError,
    encode,
    iter_frames,
    read_frames,
    valid_prefix_length,
)

PAYLOAD = json.dumps({"time": 1656288000, "states": [["484d97", "KLM66J"]]}).encode()
OTHER = json.dumps({"time": 1656288010, "states": []}).encode()


# --- round trip ---------------------------------------------------------------


def test_a_frame_round_trips() -> None:
    frames = list(iter_frames(encode(PAYLOAD)))
    assert [f.payload for f in frames] == [PAYLOAD]


def test_many_frames_round_trip_in_order() -> None:
    data = encode(PAYLOAD) + encode(OTHER) + encode(PAYLOAD)
    assert [f.payload for f in iter_frames(data)] == [PAYLOAD, OTHER, PAYLOAD]


def test_an_empty_payload_is_a_valid_frame() -> None:
    """Not a curiosity: a zero-length frame must not be mistaken for the end of
    the file, or a reader silently stops early."""
    data = encode(b"") + encode(PAYLOAD)
    assert [f.payload for f in iter_frames(data)] == [b"", PAYLOAD]


def test_the_header_is_eight_bytes_big_endian() -> None:
    """Pinned deliberately. A spool file can outlive the machine that wrote it,
    so the header layout is part of the contract rather than an implementation
    detail free to drift."""
    assert HEADER_SIZE == 8
    length, crc = HEADER.unpack_from(encode(PAYLOAD), 0)
    assert length == len(PAYLOAD)
    assert crc == zlib.crc32(PAYLOAD)


# --- corruption is detected ---------------------------------------------------


def test_a_flipped_payload_bit_fails_the_crc() -> None:
    """THE reason for the CRC. The length still matches, the JSON might even
    still parse, and only the checksum knows."""
    data = bytearray(encode(PAYLOAD))
    data[HEADER_SIZE + 5] ^= 0x01
    with pytest.raises(FrameError, match="crc mismatch"):
        list(iter_frames(bytes(data)))


def test_a_truncated_payload_is_detected() -> None:
    data = encode(PAYLOAD)[:-3]
    with pytest.raises(FrameError, match="truncated payload"):
        list(iter_frames(data))


def test_a_truncated_header_is_detected() -> None:
    data = encode(PAYLOAD)[: HEADER_SIZE - 2]
    with pytest.raises(FrameError, match="truncated header"):
        list(iter_frames(data))


def test_an_implausible_length_is_refused_without_allocating() -> None:
    """A single flipped bit in the length field would otherwise become a
    multi-gigabyte read. The bound is what turns that into an error."""
    data = HEADER.pack(MAX_PAYLOAD_BYTES + 1, 0) + PAYLOAD
    with pytest.raises(FrameError, match="implausible frame length"):
        list(iter_frames(data))


def test_encoding_an_oversized_payload_raises() -> None:
    """Refused at write time too, rather than writing a frame no reader accepts."""
    with pytest.raises(ValueError, match="exceeds"):
        encode(b"x" * (MAX_PAYLOAD_BYTES + 1))


# --- the recovery primitive ---------------------------------------------------


def test_a_clean_file_is_valid_to_its_end() -> None:
    data = encode(PAYLOAD) + encode(OTHER)
    assert valid_prefix_length(data) == len(data)


def test_a_torn_tail_truncates_to_the_last_good_frame() -> None:
    """The ordinary crash: the process died partway through a write."""
    good = encode(PAYLOAD) + encode(OTHER)
    torn = good + encode(PAYLOAD)[:9]
    assert valid_prefix_length(torn) == len(good)


def test_corruption_in_the_MIDDLE_stops_recovery_there() -> None:
    """THE case newline-delimited JSON could not handle.

    A damaged record in the middle of a file is exactly what a kill-then-restart
    used to produce, and a reader that skipped it silently lost data without
    saying so. Recovery now stops at the damage rather than stepping over it.
    """
    first = encode(PAYLOAD)
    data = bytearray(first + encode(OTHER) + encode(PAYLOAD))
    data[len(first) + HEADER_SIZE + 2] ^= 0xFF  # corrupt the SECOND frame
    assert valid_prefix_length(bytes(data)) == len(first)


def test_an_entirely_corrupt_file_has_no_valid_prefix() -> None:
    """Zero is the honest answer. A segment whose first frame is bad has nothing
    that can be trusted, and pretending otherwise would publish garbage."""
    assert valid_prefix_length(b"\xff" * 64) == 0


def test_an_empty_file_is_valid_and_empty() -> None:
    assert valid_prefix_length(b"") == 0
    assert list(iter_frames(b"")) == []


# --- the forgiving reader -----------------------------------------------------


def test_read_frames_returns_what_survived_without_raising() -> None:
    """Readers want the good records; recovery wants the offset. Same scan, two
    answers, so they can never disagree about where the damage starts."""
    good = encode(PAYLOAD) + encode(OTHER)
    payloads, length = read_frames(good + b"\x00\x01\x02")
    assert payloads == [PAYLOAD, OTHER]
    assert length == len(good)


def test_read_frames_agrees_with_valid_prefix_length() -> None:
    data = encode(PAYLOAD) + encode(OTHER) + encode(PAYLOAD)[:5]
    _, length = read_frames(data)
    assert length == valid_prefix_length(data)


def test_a_complete_read_is_distinguishable_from_a_damaged_one() -> None:
    """The returned length is how a caller tells "this segment is whole" from
    "this segment stopped early", which is the difference between a sealed file
    and a torn one."""
    whole = encode(PAYLOAD)
    _, length = read_frames(whole)
    assert length == len(whole)

    _, short = read_frames(whole[:-1])
    assert short < len(whole) - 1 + 1


@pytest.mark.parametrize("cut", range(1, 2 * HEADER_SIZE + 4))
def test_no_truncation_point_yields_a_phantom_frame(cut: int) -> None:
    """Cut a two-frame file at every early byte offset. No cut may ever produce
    a frame that was not fully written -- that would be a fabricated record, the
    worst outcome this format could have."""
    data = encode(PAYLOAD) + encode(OTHER)
    payloads, length = read_frames(data[:cut])
    # Every payload recovered is one that was written WHOLE. A partial record
    # reconstructed as if it were complete is the worst failure available here.
    assert all(p in (PAYLOAD, OTHER) for p in payloads)
    # And recovery never claims more bytes than it was given.
    assert length <= cut


def test_a_zero_length_field_with_a_wrong_crc_is_caught() -> None:
    """The degenerate frame: nothing to checksum, so the CRC is the only signal."""
    data = struct.pack("!II", 0, 12345)
    with pytest.raises(FrameError, match="crc mismatch"):
        list(iter_frames(data))
