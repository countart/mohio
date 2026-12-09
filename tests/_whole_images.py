# Copyright 2026 Particular LLC. MOHIO(TM) is a trademark of Particular LLC.
# Licensed under the Mohio Business Source License 1.1 (BSL). See LICENSE and LICENSE-SCOPE.md.
"""Whole, valid images for tests that upload one (MIO-IMG-001 Phase 2, 2026-12-08).

An upload whose bytes are an image is walked to its end before it is stored, so a test can no longer upload
a PNG signature followed by arbitrary bytes and call it an image: that is exactly what is now refused. These
build images the structural check accepts, with no image library.

png(payload=b"", w=1, h=1)  a real PNG; `payload` rides in a private ancillary chunk ("tsTd"), so a test that
                            needs particular bytes in the file (every byte value, a marker it searches for)
                            still has them, inside a whole image.
JPEG, GIF, WEBP, BMP        a real 16 x 12 image of each format.
"""
import base64
import struct
import zlib


def _chunk(kind, body):
    return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF)


def png(payload=b"", w=1, h=1):
    rows = (b"\x00" + b"\x7f\x7f\x7f" * w) * h
    out = b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
    if payload:
        out += _chunk(b"tsTd", bytes(payload))
    return out + _chunk(b"IDAT", zlib.compress(rows)) + _chunk(b"IEND", b"")


JPEG = base64.b64decode(
    "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAgGBgcGBQgHBwcJCQgKDBQNDAsLDBkSEw8UHRofHh0aHBwgJC4nICIsIxwcKDcp"
    "LDAxNDQ0Hyc5PTgyPC4zNDL/2wBDAQkJCQwLDBgNDRgyIRwhMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIy"
    "MjIyMjIyMjIyMjIyMjL/wAARCAAMABADASIAAhEBAxEB/8QAHwAAAQUBAQEBAQEAAAAAAAAAAAECAwQFBgcICQoL/8QAtRAA"
    "AgEDAwIEAwUFBAQAAAF9AQIDAAQRBRIhMUEGE1FhByJxFDKBkaEII0KxwRVS0fAkM2JyggkKFhcYGRolJicoKSo0NTY3ODk6"
    "Q0RFRkdISUpTVFVWV1hZWmNkZWZnaGlqc3R1dnd4eXqDhIWGh4iJipKTlJWWl5iZmqKjpKWmp6ipqrKztLW2t7i5usLDxMXG"
    "x8jJytLT1NXW19jZ2uHi4+Tl5ufo6erx8vP09fb3+Pn6/8QAHwEAAwEBAQEBAQEBAQAAAAAAAAECAwQFBgcICQoL/8QAtREA"
    "AgECBAQDBAcFBAQAAQJ3AAECAxEEBSExBhJBUQdhcRMiMoEIFEKRobHBCSMzUvAVYnLRChYkNOEl8RcYGRomJygpKjU2Nzg5"
    "OkNERUZHSElKU1RVVldYWVpjZGVmZ2hpanN0dXZ3eHl6goOEhYaHiImKkpOUlZaXmJmaoqOkpaanqKmqsrO0tba3uLm6wsPE"
    "xcbHyMnK0tPU1dbX2Nna4uPk5ebn6Onq8vP09fb3+Pn6/9oADAMBAAIRAxEAPwDg7Hw30+T9K6Sx8N9Pk/SursrGDj5K6Sxs"
    "YOPkrjxWazMMhzqpof/Z")

GIF = base64.b64decode(
    "R0lGODdhEAAMAIQAAGbMM5nMMwAAZjMAZmYAZpkAZswAZgAzZjMzZmYzZpkzZswzZgBmZjNmZmZmZplmZsxmZgCZZjOZZmaZ"
    "ZpmZZsyZZgDMZjPMZmbMZpnMZszMZgAAAAAAAAAAAAAAAAAAACwAAAAAEAAMAAAIngAFCBhAcACBgwUSGlhoQMABgggOJiBQ"
    "QEHCBQsPHEDAEUGCjwpCLhi5QGNHjyBDKiDJ4EADlwkcxFTwQAGEBTcZMGjAs4EDBw+APoBAFIJOCTwn/Jzw4AGFBxWIRogg"
    "oaqECVgpaI1aocJUqxOuUpiwtWsFCxEuSFCLYQIGChngaqigwYKFC3cx6MWQoa+Gv3XvXhgMgC+GABkAawgIADs=")

WEBP = base64.b64decode(
    "UklGRlgAAABXRUJQVlA4IEwAAADQAQCdASoQAAwAAUAmJbACdAEOtX3+AAD+/fB05WitGlVIWVePM1MHEPx6ePAjbX5Ay+9z"
    "fV2/58mf/kc+g3/9kHkwYML9mFgwAAAA")

BMP = base64.b64decode(
    "Qk12AgAAAAAAADYAAAAoAAAAEAAAAAwAAAABABgAAAAAAEACAADEDgAAxA4AAAAAAAAAAAAAZNwAZNwPZNweZNwtZNw8ZNxL"
    "ZNxaZNxpZNx4ZNyHZNyWZNylZNy0ZNzDZNzSZNzhZMgAZMgPZMgeZMgtZMg8ZMhLZMhaZMhpZMh4ZMiHZMiWZMilZMi0ZMjD"
    "ZMjSZMjhZLQAZLQPZLQeZLQtZLQ8ZLRLZLRaZLRpZLR4ZLSHZLSWZLSlZLS0ZLTDZLTSZLThZKAAZKAPZKAeZKAtZKA8ZKBL"
    "ZKBaZKBpZKB4ZKCHZKCWZKClZKC0ZKDDZKDSZKDhZIwAZIwPZIweZIwtZIw8ZIxLZIxaZIxpZIx4ZIyHZIyWZIylZIy0ZIzD"
    "ZIzSZIzhZHgAZHgPZHgeZHgtZHg8ZHhLZHhaZHhpZHh4ZHiHZHiWZHilZHi0ZHjDZHjSZHjhZGQAZGQPZGQeZGQtZGQ8ZGRL"
    "ZGRaZGRpZGR4ZGSHZGSWZGSlZGS0ZGTDZGTSZGThZFAAZFAPZFAeZFAtZFA8ZFBLZFBaZFBpZFB4ZFCHZFCWZFClZFC0ZFDD"
    "ZFDSZFDhZDwAZDwPZDweZDwtZDw8ZDxLZDxaZDxpZDx4ZDyHZDyWZDylZDy0ZDzDZDzSZDzhZCgAZCgPZCgeZCgtZCg8ZChL"
    "ZChaZChpZCh4ZCiHZCiWZCilZCi0ZCjDZCjSZCjhZBQAZBQPZBQeZBQtZBQ8ZBRLZBRaZBRpZBR4ZBSHZBSWZBSlZBS0ZBTD"
    "ZBTSZBThZAAAZAAPZAAeZAAtZAA8ZABLZABaZABpZAB4ZACHZACWZAClZAC0ZADDZADSZADh")
