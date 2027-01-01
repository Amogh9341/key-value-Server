from socket import *
import selectors

MAX_KEY_BYTES = 1024
MAX_VALUE_BYTES = 32768


class MessageTooLargeError(Exception):
    """Raised when a client sends more than max_in_buffer_size bytes without a newline."""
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
    State of one client, from accept() until the server closes it.

    It has
        1. Non-blocking socket
        2. (IP, port) tuple
        3. Input buffer  -- holds a partial line between calls
        4. Output buffer -- holds replies not yet written

    read()  -- one recv(), returns the complete lines ([] none, None closed)
    send()  -- queues a reply and writes what it can, never waits
    flush() -- writes pending output, never waits
    close() -- closes the socket, returns False if already closed
    """

    def __init__(
        self,
        sock: socket,
        addr: tuple[str, int],
        max_in_buffer_size: int = 65536,
        max_out_buffer_size : int = 32*1024*1024,
    ) -> None:
        self.sock: socket | None = sock
        self.addr = addr
        self.max_in_buffer_size = max_in_buffer_size
        self.max_out_buffer_size = max_out_buffer_size
        self.in_buffer = bytearray()
        self.out_buffer = bytearray()

    def __enter__(self) -> "Connection":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def read(self) -> list[bytes] | None:
        """
        Receive once and return the complete lines now available.

        Call only when the socket has been reported readable.

        Returns:
            list[bytes] -- complete lines in order, without '\\n' or '\\r'.
            []          -- no complete line yet.
            None        -- client disconnected. A partial line is dropped.

        Guarantees:
        - Calls recv() at most once and never waits for more data.
        - A partial line stays buffered for the next call.

        Raises:
            MessageTooLargeError -- a line reached max_in_buffer_size.
            OSError              -- the socket failed.
        """
        if self.sock is None:
            return None

        try:
            chunk = self.sock.recv(4096)
        except BlockingIOError:
            return []
        if not chunk:
            return None
        self.in_buffer.extend(chunk)

        *lines, rest = self.in_buffer.split(b"\n")
        if any(len(line) >= self.max_in_buffer_size for line in (*lines, rest)):
            self.in_buffer.clear()
            raise MessageTooLargeError("-ERR message too large")
        self.in_buffer = rest
        return [bytes(line).rstrip(b"\r") for line in lines]

    def send(self, message: str) -> None:
        """Queue one reply and write what the socket accepts now. Never waits."""
        if self.sock is None:
            raise OSError("Connection is closed")
        self.out_buffer.extend((message + "\r\n").encode("utf-8"))
        self.flush()
        if len(self.out_buffer) > self.max_out_buffer_size:
            raise OSError("client is not reading its replies")

    def close(self) -> bool:
        """Close the client socket. Returns True if it was open and closed, False otherwise."""
        if self.sock is None:
            return False
        try:
            self.sock.close()
        finally:
            self.sock = None
            self.in_buffer.clear()
            self.out_buffer.clear()
        return True

    def flush(self) -> None:
        """Write pending output without waiting."""
        if self.sock is None or not self.out_buffer:
            return
        try:
            sent = self.sock.send(self.out_buffer)
        except BlockingIOError:
            return
        del self.out_buffer[:sent]


class KVServer():
    """
    Serves many clients on one thread.

    It has
        1. server IP and port
        2. in-memory database
        3. listening socket

    __enter__(), __exit__() -- open and close the listening socket
    serve()          -- event loop: accepts, reads, flushes, closes clients
    _handle_client() -- one turn for one client; returns whether to keep it
    execute()        -- one command in, one reply out
    close()          -- closes the listening socket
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
        sock.listen(128)
        self.sock = sock
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def serve(self) -> None:
        """
        Run the event loop for all clients until interrupted.

        Guarantees:
            - Blocks only while waiting for a socket to become ready.
            - Client sockets are non-blocking.
            - Watches a client for writability only while output is pending.
            - Owns every Connection and closes it on disconnect or error.
            - One client's socket error does not stop the loop.
            - On exit, closes all client connections.

        Raises:
            RuntimeError -- the server is not listening.
        """
        if self.sock is None:
            raise RuntimeError("Server socket is not listening. Use 'with KVServer(...) as server:'.")

        self.sock.setblocking(False)
        with selectors.DefaultSelector() as selector:
            # data=None marks the listening socket
            selector.register(self.sock, selectors.EVENT_READ, None)
            try:
                while True:
                    for key, events in selector.select():
                        if key.data is None:
                            self._accept(selector)
                        else:
                            self._service(selector, key.data, events)
            except KeyboardInterrupt:
                pass
            finally:
                for key in list(selector.get_map().values()):
                    if key.data is not None:
                        key.data.close()

    def _accept(self, selector: selectors.BaseSelector) -> None:
        """Accept one new client and start watching it."""
        try:
            sock, addr = self.sock.accept()
        except OSError:
            return
        sock.setblocking(False)
        selector.register(sock, selectors.EVENT_READ, Connection(sock, addr))

    def _service(self, selector: selectors.BaseSelector, client: Connection, events: int) -> None:
        """Handle one ready client, then close it or update what to watch."""
        keep = True
        if events & selectors.EVENT_WRITE:
            try:
                client.flush()
            except OSError:
                keep = False
        if keep and events & selectors.EVENT_READ:
            keep = self._handle_client(client)

        if not keep:
            selector.unregister(client.sock)
            client.close()
            return

        wanted = selectors.EVENT_READ
        if client.out_buffer:
            wanted |= selectors.EVENT_WRITE
        selector.modify(client.sock, wanted, client)

    def _handle_client(self, client: Connection) -> bool:
        """
            Give one readable client one turn: read once, run each line, reply.

            Returns:
                True  -- keep the connection.
                False -- the caller must close it (disconnect, oversized
                        message or socket error).

            Guarantees:
                - Never waits for the client.
                - Commands run and replies are queued in arrival order.
                - Invalid UTF-8 affects only its own line.
                - Socket errors do not reach the caller.
        """
        try:
            lines = client.read()
            if lines is None:
                return False
            for line in lines:
                try:
                    command = line.decode("utf-8")
                except UnicodeDecodeError:
                    client.send("-ERR invalid utf-8")
                    continue
                client.send(self.execute(command))
        except MessageTooLargeError:
            try:
                client.send("-ERR message too large")
            except OSError:
                pass
            return False
        except OSError:
            return False
        return True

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
            return f"+{val}" if val is not None else "-NOTFOUND no key"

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