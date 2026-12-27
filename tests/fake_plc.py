"""A simulated Velocio PLC on a local TCP port, built from docs/protocol.md.

It shows that the tool follows the documented protocol. Replies whose layout was seen
on a real Ace 11 with firmware 4.04 are copied from it.
"""

import socket
import threading


class FakePlc:
    """Answer requests, tracking run state and the loaded program."""

    def __init__(self, module_words=(0x1000, 0x43, 0xFFFF, 0xFFFF, 396, 0, 0, 0)):
        self.server = socket.create_server(("127.0.0.1", 0))
        self.path = f"socket://127.0.0.1:{self.server.getsockname()[1]}"
        self.closing = False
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
        self.program_name = b""
        self.log_setup = bytes.fromhex("0002 06 01 01")
        self.breakpoints = b"\xff\xff\0\0" * 6
        self.zero_length = False  # Leave the reply's length byte empty.
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def close(self):
        """End the server thread, which one last connection wakes up."""
        self.closing = True
        socket.create_connection(self.server.getsockname()).close()
        self.thread.join(2)
        self.server.close()

    def _serve(self):
        """Serve one connection after another until closed."""
        while True:
            connection = self.server.accept()[0]
            with connection:
                if self.closing:
                    return
                try:
                    self._converse(connection)
                except OSError:
                    pass  # The connection was reset.

    def _converse(self, connection):
        buffer = b""
        while data := connection.recv(4096):
            buffer += data
            while len(buffer) >= 5 and len(buffer) >= buffer[4]:
                size = buffer[4]
                request, buffer = buffer[:size], buffer[size:]
                self.requests.append(request)
                if self.silent:
                    self.silent -= 1
                    continue
                connection.sendall(self._answer(request))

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
        elif opcode == 0xAA:
            self.running = False
            self.checksum = b"\xff" * 4
        elif opcode == 0xF6:
            self.checksum = payload
        elif opcode == 0xF7:
            data = b"\0\0\0\0" if self.corrupt_checksum else self.checksum
        elif opcode == 0xF0:
            self.debug = payload[0] == 2
        elif opcode == 0x0A:
            index = int.from_bytes(payload, "big")
            data = payload + b"\xff" * 28
            if index == 952 and self.program_name:
                data = payload + b"\xff" * 4 + self.program_name.ljust(24)
            elif index <= len(self.names):
                element = bytes(
                    (1, 0, 0, 1, 0, 1 << index, 0, 0, 255, 255, 0x62, index)
                )
                data = payload + self.names[index - 1].ljust(16) + element
        elif opcode == 0x0B:
            data = payload + b"\xff" * 30
            if payload == b"\0\1":
                data = payload + b"myTimer".ljust(20) + b"\0\2"
        elif opcode == 0x10:
            data = payload[:4] + self.value
        elif opcode == 0x40:
            data = bytes.fromhex("01 01 0007 0001 03 0008 0002 08")
        elif opcode == 0x91:
            self.clock = int.from_bytes(payload, "big")
        elif opcode == 0x92:
            data = self.clock.to_bytes(4, "big")
        elif opcode == 0x94:
            data = payload + self.log_setup
        elif opcode == 0x95:
            data = payload + b"\x3c\0\0\0" + b"\x34\x12"
        elif opcode == 0xAC:
            count = b"\xff\xff" if self.checksum == b"\xff" * 4 else b"\0\3"
            data = b"\x31" + count  # The first byte is left over from another reply.
        elif opcode == 0xF4:
            if payload[0] == 1:
                self.breakpoints = payload[1:]
            else:
                data = self.breakpoints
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
