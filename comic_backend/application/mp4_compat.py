"""Read-only, length-preserving MP4 metadata overlay for iPad playback."""
import os
import struct
from functools import lru_cache


def _boxes(stream, start, end, budget):
    while start < end:
        budget[0] -= 1
        if budget[0] < 0 or end - start < 8:
            raise ValueError("invalid MP4 box list")
        stream.seek(start)
        size, kind = struct.unpack(">I4s", stream.read(8))
        header = 8
        if size == 1:
            size, = struct.unpack(">Q", stream.read(8))
            header = 16
        elif size == 0:
            size = end - start
        if size < header or size > end - start:
            raise ValueError("invalid MP4 box size")
        yield kind, start + 4, start + header, start + size
        start += size


def _config_changes(data, offset):
    # hvc1 needs VPS, SPS and PPS in the sample description.
    if len(data) < 23 or data[0] != 1:
        return {}
    changes = {}
    found = set()
    i = 23
    for _ in range(data[22]):
        flags, count = struct.unpack_from(">BH", data, i)
        kind = flags & 63
        if kind in (32, 33, 34) and count:
            changes[offset + i] = flags | 128
            found.add(kind)
        i += 3
        for _ in range(count):
            length, = struct.unpack_from(">H", data, i)
            i += 2
            if length < 2 or i + length > len(data) or (data[i] >> 1) & 63 != kind:
                return {}
            i += length
    return changes if len(found) == 3 and i == len(data) else {}


@lru_cache(maxsize=128)
def _inspect(path, size, mtime_ns):
    budget = [4096]
    with open(path, "rb") as stream:
        regions = [(0, size)]
        for expected in (b"moov", b"trak", b"mdia", b"minf", b"stbl", b"stsd"):
            regions = [(a, b) for start, end in regions
                       for kind, _, a, b in _boxes(stream, start, end, budget)
                       if kind == expected]
        changes = {}
        for start, end in regions:
            # Skip FullBox flags + entry count, then the VisualSampleEntry header.
            for kind, tag, entry, limit in _boxes(stream, start + 8, end, budget):
                if kind != b"hev1":
                    continue
                for name, _, a, b in _boxes(stream, entry + 78, limit, budget):
                    if name != b"hvcC" or b - a > 65536:
                        continue
                    stream.seek(a)
                    config = _config_changes(stream.read(b - a), a)
                    if config:
                        changes.update(config)
                        changes.update({tag + 1: ord("v"), tag + 2: ord("c")})
        return tuple(sorted(changes.items()))


def ipad_mp4_changes(path):
    if not os.fspath(path).lower().endswith(".mp4"):
        return ()
    try:
        stat = os.stat(path)
        return _inspect(path, stat.st_size, stat.st_mtime_ns)
    except (OSError, ValueError, struct.error):
        return ()


def overlay_chunk(data, start, changes):
    result = None
    for offset, value in changes:
        if start <= offset < start + len(data):
            if result is None:
                result = bytearray(data)
            result[offset - start] = value
    return bytes(result) if result is not None else data
