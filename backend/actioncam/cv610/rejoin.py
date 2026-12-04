"""Bounded replay for one live take. No media survives a camera reboot."""

from collections import deque

import queue
import secrets
import select
import socket
import threading
import zlib


class Link:
    def __init__(self, peer):
        self.token = secrets.token_hex(16)
        self.peer = peer
        self.incoming = queue.Queue(2)
        self.closed = threading.Event()
        self.retries = 0
        self.wire = None

    def start(self):
        p = self.peer
        wire, reader = p.s, p.f
        p.s, self.local = socket.socketpair()
        p.s.settimeout(45)
        self.local.settimeout(30)
        p.f = p.s.makefile("rb")
        threading.Thread(target=self.run, args=(wire, reader), daemon=True).start()

    def join(self, p, token):
        if (
            self.closed.is_set()
            or p.addr != self.peer.addr
            or not secrets.compare_digest(self.token, token)
        ):
            return False
        try:
            self.incoming.put_nowait((p.s, p.f))
        except queue.Full:
            return False
        if self.wire:
            try:
                self.wire.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        return True

    def close(self):
        self.closed.set()
        try:
            self.incoming.put_nowait((None, None))
        except queue.Full:
            pass

    def run(self, s, f):
        pos = control = 0
        pending = b""
        previous = deque(maxlen=2)
        try:
            while s:
                self.wire = s
                s.settimeout(5)
                try:
                    while True:
                        line = f.readline(144)
                        if not line:
                            raise EOFError
                        tag, offset, seen, n, crc = line.split()
                        offset, seen, n, crc = map(int, (offset, seen, n, crc))
                        if tag != b"BLOCK" or not 0 <= n <= 196608:
                            raise ValueError("block")
                        data = f.read(n)
                        if len(data) != n or zlib.crc32(data) != crc:
                            raise EOFError
                        if seen == control + len(pending):
                            control = seen
                            pending = b""
                        if seen != control:
                            raise ValueError("command offset")
                        if offset == pos:
                            if n:
                                try:
                                    self.local.sendall(data)
                                except OSError:
                                    return
                                previous.append((offset, n, crc))
                                pos += n
                        elif (offset, n, crc) not in previous:
                            raise ValueError("replay offset")
                        if not pending and select.select([self.local], [], [], 0)[0]:
                            pending = self.local.recv(256)
                            if not pending:
                                s.sendall(b"CLOSE\n")
                                return
                        s.sendall(
                            f"ACK {offset + n} {control} {len(pending)}\n".encode() + pending
                        )
                except (OSError, EOFError):
                    self.wire = None
                    f.close()
                    s.close()
                    if self.closed.is_set():
                        return
                    s, f = self.incoming.get(timeout=12)
                    if s:
                        self.retries += 1
        except (queue.Empty, OSError, ValueError):
            pass
        finally:
            self.closed.set()
            self.local.close()
            if s:
                f.close()
                s.close()
            while not self.incoming.empty():
                a, b = self.incoming.get_nowait()
                if a:
                    b.close()
                    a.close()
