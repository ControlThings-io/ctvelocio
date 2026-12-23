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
        self.debug = False
        self.checksum = b"\0\0\0\0"
        self.names = [b"InBitB1", b"OutBitC1", b"totalCount"]
        self.clock = 0
        self.ip = bytes([192, 168, 1, 10])
        self.value = b"\1"  # Bytes of the value that Read Data returns.
        self.firmware: list[bytes] | None = None  # Records, once erased.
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
            data = bytes([1 + self.debug]) + (
                b"\x01" if self.running else b"\x02\0\x07\0\0\0\x09"
            )
        elif opcode == 0xF6:
            self.checksum = payload
        elif opcode == 0xF7:
            data = b"\0\0\0\0" if self.corrupt_checksum else self.checksum
        elif opcode == 0xF0:
            self.debug = payload[0] == 2
        elif opcode == 0x0A:
            index = int.from_bytes(payload, "big")
            if index > len(self.names):
                data = b"\0" + b"\xff" * 16
            else:
                data = b"\0" + self.names[index - 1].ljust(16) + b"\1\0\0\5"
        elif opcode == 0x0B:
            data = b"\0" + b" " * 20 + b"\xff\xff"
            if payload == b"\0\1":
                data = b"\0" + b"myTimer".ljust(20) + b"\0\2"
        elif opcode == 0x10:
            data = payload[:4] + self.value
        elif opcode == 0x40:
            data = bytes.fromhex("01 01 0007 0001 03 0008 0002 08")
        elif opcode == 0x91:
            self.clock = int.from_bytes(payload, "big")
        elif opcode == 0x92:
            data = self.clock.to_bytes(4, "big")
        elif opcode == 0x94:
            data = payload + bytes.fromhex("0002 06 01 01")
        elif opcode == 0x95:
            data = payload + b"\x3c\0\0\0" + b"\x34\x12"
        elif opcode == 0xAC:
            data = b"\0\3"
        elif opcode == 0xF5:
            data = bytes.fromhex("01 0007 0001 0003 0000")
        elif opcode == 0xFE:
            if payload[0] == 1:
                self.ip = payload[1:5]
            else:
                status, data = 0x02, self.ip
        elif opcode == 0xFA:
            self.firmware = []
        elif opcode in (0xFF, 0xFB, 0xFD):
            self.firmware.append(request[5:])
        reply = b"\x56" + request[1:3] + b"\0\0" + bytes([opcode, status]) + data
        length = 0 if self.zero_length else len(reply)
        return reply[:4] + bytes([length]) + reply[5:]
