"""Pure-Python minimal protobuf wire codec for CloudDrive2 (`clouddrive.CloudDriveFileSrv`)."""

from __future__ import annotations

import struct
from typing import Any
from urllib.parse import unquote

# Wire types
WIRE_VARINT = 0
WIRE_64BIT = 1
WIRE_LEN = 2
WIRE_32BIT = 5


def encode_varint(value: int) -> bytes:
    n = int(value)
    if n < 0:
        n &= (1 << 64) - 1
    out = bytearray()
    while True:
        byte = n & 0x7F
        n >>= 7
        if n:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            break
    return bytes(out)


def decode_varint(data: bytes, offset: int) -> tuple[int, int]:
    result = 0
    shift = 0
    length = len(data)
    while offset < length:
        b = data[offset]
        offset += 1
        result |= (b & 0x7F) << shift
        if not (b & 0x80):
            return result, offset
        shift += 7
        if shift >= 70:
            raise ValueError("Invalid protobuf varint (too long).")
    raise ValueError("Truncated protobuf varint.")


def _encode_tag(field_no: int, wire_type: int) -> bytes:
    return encode_varint((field_no << 3) | wire_type)


def encode_string(field_no: int, value: str, *, omit_empty: bool = True) -> bytes:
    if omit_empty and not value:
        return b""
    raw = value.encode("utf-8")
    return _encode_tag(field_no, WIRE_LEN) + encode_varint(len(raw)) + raw


def encode_bytes(field_no: int, value: bytes, *, omit_empty: bool = True) -> bytes:
    if omit_empty and not value:
        return b""
    return _encode_tag(field_no, WIRE_LEN) + encode_varint(len(value)) + value


def encode_uint64(field_no: int, value: int, *, omit_zero: bool = True) -> bytes:
    if omit_zero and not value:
        return b""
    return _encode_tag(field_no, WIRE_VARINT) + encode_varint(value)


def encode_bool(field_no: int, value: bool, *, omit_false: bool = True) -> bytes:
    if omit_false and not value:
        return b""
    return _encode_tag(field_no, WIRE_VARINT) + (b"\x01" if value else b"\x00")


def parse_fields(data: bytes) -> list[tuple[int, int, Any]]:
    """Parse a protobuf message into a list of `(field_no, wire_type, raw_value)` tuples."""
    fields: list[tuple[int, int, Any]] = []
    offset = 0
    total = len(data)
    while offset < total:
        tag, offset = decode_varint(data, offset)
        field_no = tag >> 3
        wire_type = tag & 0x07
        if wire_type == WIRE_VARINT:
            val, offset = decode_varint(data, offset)
            fields.append((field_no, wire_type, val))
        elif wire_type == WIRE_64BIT:
            if offset + 8 > total:
                raise ValueError("Truncated protobuf 64-bit field.")
            fields.append((field_no, wire_type, data[offset:offset + 8]))
            offset += 8
        elif wire_type == WIRE_LEN:
            size, offset = decode_varint(data, offset)
            if offset + size > total:
                raise ValueError("Truncated protobuf length-delimited field.")
            fields.append((field_no, wire_type, data[offset:offset + size]))
            offset += size
        elif wire_type == WIRE_32BIT:
            if offset + 4 > total:
                raise ValueError("Truncated protobuf 32-bit field.")
            fields.append((field_no, wire_type, data[offset:offset + 4]))
            offset += 4
        else:
            raise ValueError(f"Unsupported protobuf wire type: {wire_type}")
    return fields


def _to_str(raw: Any) -> str:
    return raw.decode("utf-8", errors="replace") if isinstance(raw, (bytes, bytearray)) else str(raw or "")


# ---------------------------------------------------------------------------
# gRPC / gRPC-Web length-prefixed framing
# ---------------------------------------------------------------------------


def pack_grpc_frame(payload: bytes) -> bytes:
    """Pack a single uncompressed gRPC message frame."""
    return b"\x00" + struct.pack(">I", len(payload)) + payload


def unpack_grpc_frames(raw: bytes) -> tuple[bytes, dict[str, str]]:
    """Unpack gRPC / gRPC-Web frames into `(message_payload, trailers_dict)`."""
    payload = bytearray()
    trailers: dict[str, str] = {}
    offset = 0
    total = len(raw)
    while offset + 5 <= total:
        flag = raw[offset]
        msg_len = struct.unpack(">I", raw[offset + 1:offset + 5])[0]
        offset += 5
        if offset + msg_len > total:
            raise ValueError("Truncated gRPC frame.")
        body = raw[offset:offset + msg_len]
        offset += msg_len
        if flag & 0x80:
            # gRPC-Web trailer frame (HTTP/1.1 header lines)
            for line in body.decode("utf-8", errors="replace").splitlines():
                if ":" in line:
                    k, v = line.split(":", 1)
                    trailers[k.strip().lower()] = unquote(v.strip())
        elif flag == 0:
            payload.extend(body)
        else:
            raise ValueError(f"Unsupported gRPC compression flag: {flag}")
    return bytes(payload), trailers


# ---------------------------------------------------------------------------
# CloudDrive2 message encoders / decoders (from official clouddrive.proto)
# ---------------------------------------------------------------------------


def encode_get_token_request(username: str, password: str, totp_code: str = "") -> bytes:
    return (
        encode_string(1, username)
        + encode_string(2, password)
        + encode_string(3, totp_code)
    )


def decode_jwt_token(data: bytes) -> dict[str, Any]:
    out: dict[str, Any] = {"success": False, "errorMessage": "", "token": ""}
    for fno, wtype, val in parse_fields(data):
        if fno == 1 and wtype == WIRE_VARINT:
            out["success"] = bool(val)
        elif fno == 2 and wtype == WIRE_LEN:
            out["errorMessage"] = _to_str(val)
        elif fno == 3 and wtype == WIRE_LEN:
            out["token"] = _to_str(val)
    return out


def decode_system_info(data: bytes) -> dict[str, Any]:
    out: dict[str, Any] = {
        "isLogin": False,
        "userName": "",
        "systemReady": False,
        "systemMessage": "",
        "hasError": False,
    }
    for fno, wtype, val in parse_fields(data):
        if fno == 1 and wtype == WIRE_VARINT:
            out["isLogin"] = bool(val)
        elif fno == 2 and wtype == WIRE_LEN:
            out["userName"] = _to_str(val)
        elif fno == 3 and wtype == WIRE_VARINT:
            out["systemReady"] = bool(val)
        elif fno == 4 and wtype == WIRE_LEN:
            out["systemMessage"] = _to_str(val)
        elif fno == 5 and wtype == WIRE_VARINT:
            out["hasError"] = bool(val)
    return out


def encode_file_request(path: str, *, force_refresh: bool = False) -> bytes:
    return encode_string(1, path) + encode_bool(2, force_refresh)


def decode_file_operation_result(data: bytes) -> dict[str, Any]:
    out: dict[str, Any] = {"success": False, "errorMessage": "", "resultFilePaths": []}
    for fno, wtype, val in parse_fields(data):
        if fno == 1 and wtype == WIRE_VARINT:
            out["success"] = bool(val)
        elif fno == 2 and wtype == WIRE_LEN:
            out["errorMessage"] = _to_str(val)
        elif fno == 3 and wtype == WIRE_LEN:
            out["resultFilePaths"].append(_to_str(val))
    return out


def encode_find_file_by_path_request(parent_path: str, path: str) -> bytes:
    return encode_string(1, parent_path) + encode_string(2, path)


def decode_cloud_drive_file(data: bytes) -> dict[str, Any]:
    out: dict[str, Any] = {"id": "", "name": "", "fullPathName": "", "size": 0}
    for fno, wtype, val in parse_fields(data):
        if fno == 1 and wtype == WIRE_LEN:
            out["id"] = _to_str(val)
        elif fno == 2 and wtype == WIRE_LEN:
            out["name"] = _to_str(val)
        elif fno == 3 and wtype == WIRE_LEN:
            out["fullPathName"] = _to_str(val)
        elif fno == 4 and wtype == WIRE_VARINT:
            out["size"] = int(val)
    return out


def encode_create_folder_request(parent_path: str, folder_name: str) -> bytes:
    return encode_string(1, parent_path) + encode_string(2, folder_name)


def decode_create_folder_result(data: bytes) -> dict[str, Any]:
    out: dict[str, Any] = {"folderCreated": None, "result": {"success": False, "errorMessage": "", "resultFilePaths": []}}
    for fno, wtype, val in parse_fields(data):
        if fno == 1 and wtype == WIRE_LEN:
            out["folderCreated"] = decode_cloud_drive_file(val)
        elif fno == 2 and wtype == WIRE_LEN:
            out["result"] = decode_file_operation_result(val)
    return out


def encode_create_file_request(parent_path: str, file_name: str) -> bytes:
    return encode_string(1, parent_path) + encode_string(2, file_name)


def decode_create_file_result(data: bytes) -> dict[str, Any]:
    handle = 0
    for fno, wtype, val in parse_fields(data):
        if fno == 1 and wtype == WIRE_VARINT:
            handle = int(val)
    return {"fileHandle": handle}


def encode_write_file_request(
    file_handle: int,
    start_pos: int,
    length: int,
    buffer: bytes,
    *,
    close_file: bool = False,
) -> bytes:
    return (
        encode_uint64(1, file_handle)
        + encode_uint64(2, start_pos)
        + encode_uint64(3, length)
        + encode_bytes(4, buffer)
        + encode_bool(5, close_file)
    )


def decode_write_file_result(data: bytes) -> dict[str, Any]:
    written = 0
    for fno, wtype, val in parse_fields(data):
        if fno == 1 and wtype == WIRE_VARINT:
            written = int(val)
    return {"bytesWritten": written}


def encode_close_file_request(file_handle: int) -> bytes:
    return encode_uint64(1, file_handle)
