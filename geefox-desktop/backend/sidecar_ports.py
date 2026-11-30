"""Bind Desktop sidecars before publishing their actual loopback port."""

import errno
import os
from pathlib import Path
import socket


def bind_sidecar_socket(host: str, preferred_port: int) -> socket.socket:
    listener = socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET, socket.SOCK_STREAM)
    try:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            listener.bind((host, preferred_port))
        except OSError as error:
            if not preferred_port or error.errno not in (errno.EADDRINUSE, errno.EACCES, 10048, 10013):
                raise
            listener.bind((host, 0))
        return listener
    except BaseException:
        listener.close()
        raise


def write_sidecar_status(status_file: str | None, stage: str, port: int) -> None:
    if status_file:
        try:
            Path(status_file).write_text(f"{stage}|{os.getpid()}|{port}", encoding="utf-8")
        except OSError:
            pass


def read_sidecar_port(status_file: Path) -> int | None:
    try:
        stage, pid, port_text = status_file.read_text(encoding="utf-8").strip().split("|")
        port = int(port_text)
        if stage == "listening" and int(pid) > 0 and 0 < port <= 65535:
            return port
    except (OSError, ValueError):
        pass
    return None
