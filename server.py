from socket import *

MAX_KEY_BYTES = 1024
MAX_VALUE_BYTES = 32768


class MessageTooLargeError(Exception):
    """Raised when a client sends more than max_buffer_size bytes without a newline."""
    pass


class ServerDatabase():
    """
    For now just a surrogate to normal dictionary

    The methods just call the dictionary methods internally , 
    using this for future improvements in WAL , crash resistance.
    
    It contains
        1. A dictionary
        Methods needed:
            1. delete
            2. get
            3. set 

    """
    def __init__(self) -> None:
        self._data: dict[str, str] = {}

    def set(self, key: str, value: str) -> None:
        self._data[key] = value

    def get(self, key: str) -> str | None:
        return self._data.get(key)

    def delete(self, key: str) -> bool:
        if key in self._data:
            del self._data[key]
            return True
        return False


class Connection():
    """
    It has
        1. Socket
        2. (IP, port) tuple
        3. Buffer
    
    Default max buffer size set to 64kiB

    __exit()__ -- close the connection
    __enter()__ -- return self

    read() -- read buffer and infer message, return message
           -- gets strings like "SET <key> <value>" and returns those

    send() -- send message to client

    close() -- closes the connection, and gives feeback to server whether closed or not
    
    """

    def __init__(
        self,
        sock: socket,
        addr: tuple[str, int],
        max_buffer_size: int = 65536,
    ) -> None:
        self.sock: socket | None = sock
        self.addr = addr
        self.max_buffer_size = max_buffer_size
        self.buffer = bytearray()

    def __enter__(self) -> "Connection":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def read(self) -> str | None:
        """Read one newline-terminated UTF-8 command, or return None on disconnect."""
        if self.sock is None:
            return None

        while True:
            idx = self.buffer.find(b"\n")
            if idx != -1:
                if idx >= self.max_buffer_size:
                    self.buffer.clear()
                    raise MessageTooLargeError("-ERR message too large")
                line = bytes(self.buffer[:idx]).rstrip(b"\r")
                del self.buffer[: idx + 1]
                return line.decode("utf-8")

            if len(self.buffer) >= self.max_buffer_size:
                self.buffer.clear()
                raise MessageTooLargeError("-ERR message too large")

            chunk = self.sock.recv(4096)
            if chunk == b"":
                return None

            self.buffer.extend(chunk)

    def send(self, message: str) -> None:
        """Append '\\r\\n' and send a UTF-8 reply to the client."""
        if self.sock is None:
            raise OSError("Connection is closed")
        self.sock.sendall((message + "\r\n").encode("utf-8"))

    def close(self) -> bool:
        """Close the client socket. Returns True if it was open and closed, False otherwise."""
        if self.sock is None:
            return False
        try:
            self.sock.close()
        finally:
            self.sock = None
            self.buffer.clear()
        return True


class KVServer():
    """
    It contains 
        1. server IP
        2. server port -- port to which client requests
        3. in-memory data storage object
        4. listening socket

    For ease just assume one client one server to not have complex buffer management to this.

    _enter__(), __exit()__ -- enter, exit control listening socket only
        enter call for listen,bind, then exit is for close call

    serve() -- 
        1. accepts connection and composes it into Connection()
        2. calls read in that connection() then calls execute() of server class
        3. execute() gives message to be sent back to client and it is input to send() of Connection()
        4. Connection().close() it

    execute() -- does execute to database according to demands and gives feedback on what exact string to sen back without '\n'

    close() -- ends server
   
    """
    def __init__(
        self,
        ip: str = "127.0.0.1",
        port: int = 6379,
        db: ServerDatabase | None = None,
    ) -> None:
        self.ip = ip
        self.port = port
        self.db = db if db is not None else ServerDatabase()
        self.sock: socket | None = None

    def __enter__(self) -> "KVServer":
        sock = socket(AF_INET, SOCK_STREAM)
        sock.setsockopt(SOL_SOCKET, SO_REUSEADDR, 1)
        sock.bind((self.ip, self.port))
        sock.listen(1)
        self.sock = sock
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def serve(self) -> None:
        """Accept clients one at a time and process commands until interrupted."""
        if self.sock is None:
            raise RuntimeError("Server socket is not listening. Use 'with KVServer(...) as server:'.")

        try:
            while True:
                conn, addr = self.sock.accept()
                with Connection(conn, addr) as client:
                    self._handle_client(client)
        except KeyboardInterrupt:
            pass

    def _handle_client(self, client: Connection) -> None:
        """Read and execute commands for one client until it disconnects or errors."""
        try:
            while True:
                try:
                    msg = client.read()
                except UnicodeDecodeError:
                    client.send("-ERR invalid utf-8")
                    continue
                except MessageTooLargeError:
                    client.send("-ERR message too large")
                    return

                if msg is None:
                    return

                reply = self.execute(msg)
                client.send(reply)
        except OSError:
            return

    def execute(self, command: str) -> str:
        """Execute a single command against ServerDatabase and return the reply without '\n'."""
        line = command.strip()
        if not line:
            return "-ERR empty command"

        parts = line.split()
        cmd = parts[0]

        if cmd == "SET":
            if len(parts) != 3:
                return "-ERR usage: SET <key> <value>"
            key, value = parts[1], parts[2]
            if len(key.encode("utf-8")) > MAX_KEY_BYTES:
                return "-ERR key too large"
            if len(value.encode("utf-8")) > MAX_VALUE_BYTES:
                return "-ERR value too large"
            self.db.set(key, value)
            return "+OK"

        if cmd == "GET":
            if len(parts) != 2:
                return "-ERR usage: GET <key>"
            key = parts[1]
            if len(key.encode("utf-8")) > MAX_KEY_BYTES:
                return "-ERR key too large"
            val = self.db.get(key)
            return f"+{val}" if val is not None else "-NOTFOUND no such key"

        if cmd == "DEL":
            if len(parts) != 2:
                return "-ERR usage: DEL <key>"
            key = parts[1]
            if len(key.encode("utf-8")) > MAX_KEY_BYTES:
                return "-ERR key too large"
            return "+1" if self.db.delete(key) else "+0"

        return f"-ERR unknown command '{cmd}'"

    def close(self) -> None:
        """Close the listening socket."""
        if self.sock is not None:
            try:
                self.sock.close()
            finally:
                self.sock = None