"""A simulated Velocio PLC on a pseudo-terminal, built from docs/protocol.md.

It shows that the tool follows the documented protocol. It cannot show that the
documentation matches a real PLC.
"""

import os
import threading
import tty


class FakePlc:
    """Answer requests on a pty, tracking run state and the loaded program."""

    def __init__(self, module_words=(0x1000, 0x43, 0xFFFF, 0xFFFF, 396, 0, 0, 0)):
        self.master, slave = os.openpty()
        tty.setraw(slave)
        self.slave, self.path = slave, os.ttyname(slave)
        self.module_words = module_words
        self.requests: list[bytes] = []
        self.running = True
        self.checksum = b"\0\0\0\0"
        self.silent = 0  # Number of requests to ignore.
        self.refuse: set[int] = set()  # Opcodes to answer with NAK.
        self.corrupt_checksum = False
        self.zero_length = False  # Leave the reply's length byte empty.
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def close(self):
        """Hang up, which ends the server thread."""
        os.close(self.slave)
        self.thread.join(2)
        os.close(self.master)

    def _serve(self):
        buffer = b""
        while True:
            try:
                buffer += os.read(self.master, 4096)
            except OSError:
                return
            while len(buffer) >= 5 and len(buffer) >= buffer[4]:
                size = buffer[4]
                request, buffer = buffer[:size], buffer[size:]
                self.requests.append(request)
                if self.silent:
                    self.silent -= 1
                    continue
                os.write(self.master, self._answer(request))

    def _answer(self, request):
        opcode, payload, status, data = request[5], request[6:], 0x06, b""
        if opcode in self.refuse:
            status = 0x15
        elif opcode == 0x14:
            data = b"\xff\xff\xee\xaa"
            data += b"".join(word.to_bytes(2, "big") for word in self.module_words)
        elif opcode == 0xF1:
            self.running = payload[0] != 2
        elif opcode == 0xF3:
            data = b"\x01" + (b"\x01" if self.running else b"\x02\0\x07\0\0\0\x09")
        elif opcode == 0xF6:
            self.checksum = payload
        elif opcode == 0xF7:
            data = b"\0\0\0\0" if self.corrupt_checksum else self.checksum
        reply = b"\x56" + request[1:3] + b"\0\0" + bytes([opcode, status]) + data
        length = 0 if self.zero_length else len(reply)
        return reply[:4] + bytes([length]) + reply[5:]
