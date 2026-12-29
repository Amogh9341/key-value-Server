from socket import *

MAX_KEY_BYTES = 1024
MAX_VALUE_BYTES = 32768


class KVError(Exception):
    """Raised when the server connection or protocol reply is invalid."""
    pass


class KVClient:
    """
    It contains
        1. server IP
        2. server port -- port of the server to connect to
        3. max_buffer_size -- upper limit on unread bytes in buffer before raising KVError
        4. buffer -- bytearray holding partial/leftover TCP bytes until a '\n' arrives
        5. sock -- active TCP socket, or None when disconnected

    Caller owns the connection lifecycle (persistent connection) -- __init__ only stores state and does not connect.
    KVError is raised for connection issues, buffer overflow, server ERR replies, or unexpected responses.

    connect(), disconnect() --
        1. connect() opens a TCP socket to (ip, port), saves it to sock, and clears buffer (no-op if already connected)
        2. disconnect() closes sock, resets it to None, and clears buffer

    __enter__(), __exit__() -- enter, exit control the client socket lifecycle -- i.e. enter calls connect() and returns self, exit calls disconnect()

    read() --
        1. checks buffer first for '\n' -- if found, slices one line, removes it from buffer, and returns decoded UTF-8 string
        2. if buffer reaches max_buffer_size, clears buffer and raises KVError
        3. calls recv(4096) to append more bytes to buffer; if server closed (b""), disconnects and raises KVError

    _send() -- checks sock is connected, sends full UTF-8 command via sendall(), calls read(), and returns the reply

    set(), get(), delete() --
        1. format the protocol command (SET / GET / DEL) and pass it to _send()
        2. parse the server reply into Python return values (None, str | None, bool) or raise KVError on ERR / unexpected reply
        
    """

    def __init__(self, ip: str, port: int, max_buffer_size: int = 65536) -> None:
        """Store the server address and initialize connection and response state."""
        self.ip = ip
        self.port = port
        self.max_buffer_size = max_buffer_size
        self.buffer = bytearray()
        self.sock: socket | None = None

    def connect(self) -> None:
        """Open a TCP connection to the key-value server."""
        if self.sock is not None:
            return
        sock = socket(AF_INET, SOCK_STREAM)
        try:
            sock.connect((self.ip, self.port))
        except OSError as exc:
            sock.close()
            raise KVError(f"ERR connect failed: {exc}") from exc
        self.sock = sock
        self.buffer.clear()

    def disconnect(self) -> None:
        """Close the TCP connection and clear any buffered response data."""
        if self.sock is not None:
            try:
                self.sock.close()
            finally:
                self.sock = None
                self.buffer.clear()

    def __enter__(self) -> "KVClient":
        """Connect automatically when the client is used as a context manager."""
        self.connect()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        """Disconnect automatically when leaving the context manager."""
        self.disconnect()

    def read(self) -> str:
        """Read one newline-terminated UTF-8 reply from the server."""
        if self.sock is None:
            raise KVError("-ERR not connected server")

        while True:
            idx = self.buffer.find(b"\n")
            if idx != -1:
                if idx >= self.max_buffer_size:
                    self.disconnect()
                    raise KVError("-ERR response exceeded max_buffer_size")
                line = bytes(self.buffer[:idx]).rstrip(b"\r")
                del self.buffer[: idx + 1]
                return line.decode("utf-8", errors="replace")

            if len(self.buffer) >= self.max_buffer_size:
                self.disconnect()
                raise KVError("-ERR response exceeded max_buffer_size")

            try:
                chunk = self.sock.recv(4096)
            except OSError as exc:
                self.disconnect()
                raise KVError(f"-ERR recv failed: {exc}") from exc

            if chunk == b"":
                self.disconnect()
                raise KVError("-ERR server closed connection")

            self.buffer.extend(chunk)

    def _validate_arg(self, name: str, value: str, max_bytes: int) -> None:
        if not isinstance(value, str) or not value or any(ch.isspace() for ch in value):
            raise KVError(f"ERR {name} must be non-empty without whitespace")
        if len(value.encode("utf-8")) > max_bytes:
            raise KVError(f"ERR {name} exceeded {max_bytes} bytes")

    def _parse_reply(self, resp: str) -> tuple[str, str]:
        if not resp or resp[0] not in ("+", "-"):
            self.disconnect()
            raise KVError(f"ERR protocol error: {resp!r}")
        return resp[0], resp[1:]

    def _send(self, command: str) -> str:
        """Validate, send a complete command, and return the server's reply."""
        if self.sock is None:
            raise KVError("-ERR not connected server")
        encoded = command.encode("utf-8")
        if len(encoded) > self.max_buffer_size:
            raise KVError("ERR command exceeded max_buffer_size")
        try:
            self.sock.sendall(encoded)
        except OSError as exc:
            self.disconnect()
            raise KVError(f"-ERR send failed: {exc}") from exc
        return self.read()

    def set(self, key: str, value: str) -> None:
        """Store a value for a key, raising KVError for any unsuccessful reply."""
        self._validate_arg("key", key, MAX_KEY_BYTES)
        self._validate_arg("value", value, MAX_VALUE_BYTES)
        prefix, payload = self._parse_reply(self._send(f"SET {key} {value}\n"))
        if prefix == "+" and payload == "OK":
            return
        if prefix == "-":
            raise KVError(payload)
        self.disconnect()
        raise KVError(f"ERR unexpected reply: {prefix}{payload}")

    def get(self, key: str) -> str | None:
        """Retrieve a key's value, or return None when the key does not exist."""
        self._validate_arg("key", key, MAX_KEY_BYTES)
        prefix, payload = self._parse_reply(self._send(f"GET {key}\n"))
        if prefix == "+":
            return payload
        if payload == "NOTFOUND" or payload.startswith("NOTFOUND "):
            return None
        raise KVError(payload)

    def delete(self, key: str) -> bool:
        """Delete a key and report whether it existed before deletion."""
        self._validate_arg("key", key, MAX_KEY_BYTES)
        prefix, payload = self._parse_reply(self._send(f"DEL {key}\n"))
        if prefix == "+" and payload == "1":
            return True
        if prefix == "+" and payload == "0":
            return False
        if prefix == "-":
            raise KVError(payload)
        self.disconnect()
        raise KVError(f"ERR unexpected reply: {prefix}{payload}")