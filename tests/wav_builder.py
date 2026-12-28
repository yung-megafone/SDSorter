"""Build small synthetic scanner recordings."""

import struct
from pathlib import Path


def build_wav(
    system="County", channel="Dispatch", tgid="TGID:100", unit="UID:1", unit2="",
    binary_uid=0, system_type="P25Standard", channel_id="100", comment="",
    frequency="08522375", seconds=1.0, declared_data_size=None, department="Police",
):
    def tag(name, value):
        raw = value.encode() + b"\0leftover"
        raw += b"\0" * (len(raw) % 2)
        return name + struct.pack("<I", len(raw)) + raw

    info = b"INFO" + b"".join(
        tag(name, value)
        for name, value in (
            (b"IART", system), (b"IGNR", department), (b"INAM", channel),
            (b"ICMT", comment), (b"ISRC", "NAC:141h"), (b"ITCH", unit),
            (b"ISBJ", "Favorites"),
        )
    )
    unid = bytearray(2048)

    def put(offset, raw):
        unid[offset:offset + len(raw)] = raw

    put(65, b"\0".join([b"x", b"x", b"x", system_type.encode("latin-1"), b""]))
    put(195, b"\0".join([channel.encode()[:30], b"Off", channel_id.encode(), b""]))
    put(260, b"Main Site\0")
    put(608, tgid.encode() + b"\0")
    put(676, bytes.fromhex(frequency))
    put(707, unit2.encode()[:10 + 1] + b"\0")
    put(812, binary_uid.to_bytes(4, "big"))

    audio = b"\1\0" * int(8000 * seconds)
    body = b"WAVE"
    for name, raw in (
        (b"LIST", info),
        (b"unid", bytes(unid)),
        (b"fmt ", struct.pack("<HHIIHH", 1, 1, 8000, 16000, 2, 16)),
    ):
        body += name + struct.pack("<I", len(raw)) + raw
    body += b"data" + struct.pack("<I", declared_data_size or len(audio)) + audio
    return b"RIFF" + struct.pack("<I", len(body)) + body


def write_wav(folder, name, **fields):
    path = Path(folder) / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(build_wav(**fields))
    return path
