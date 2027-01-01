import socket
import threading
import time
import os

from client import KVClient, KVError
from server import KVServer


def recv_line(sock: socket.socket) -> str:
    """Helper to read one newline-terminated reply from a raw test socket."""
    buf = bytearray()
    while b"\n" not in buf:
        chunk = sock.recv(4096)
        if not chunk:
            break
        buf.extend(chunk)
    return buf.split(b"\n", 1)[0].rstrip(b"\r").decode("utf-8", errors="replace")


def run_tests(host: str, port: int) -> None:
    # 1. Basic SET / GET / DEL using KVClient
    with KVClient(host, port) as client:
        assert client.get("missing") is None
        client.set("name", "alice")
        assert client.get("name") == "alice"

        client.set("name", "bob")  # overwrite
        assert client.get("name") == "bob"

        assert client.delete("name") is True
        assert client.delete("name") is False
        assert client.get("name") is None
    print("PASS: Basic SET / GET / DEL")

    # 2. State persists across separate client connections
    with KVClient(host, port) as c1:
        c1.set("persist", "yes")
    with KVClient(host, port) as c2:
        assert c2.get("persist") == "yes"
    print("PASS: State persists across connections")

    # 3. Split message (arriving across multiple TCP sends)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as raw:
        raw.connect((host, port))
        raw.sendall(b"SET ")
        time.sleep(0.05)
        raw.sendall(b"lang ")
        time.sleep(0.05)
        raw.sendall(b"python\n")
        assert recv_line(raw) == "+OK"

    with KVClient(host, port) as client:
        assert client.get("lang") == "python"
    print("PASS: Split message framing")

    # 4. Joined messages (multiple commands in one TCP send)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as raw:
        raw.connect((host, port))
        raw.sendall(b"SET a 1\nSET b 2\nGET a\nGET b\nDEL a\n")
        data = bytearray()
        while data.count(b"\n") < 5:
            data.extend(raw.recv(4096))
        replies = data.decode("utf-8").splitlines()
        assert replies == ["+OK", "+OK", "+1", "+2", "+1"], f"Got {replies}"
    print("PASS: Joined message framing")

    # 5. Malformed commands (server returns ERR and stays alive)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as raw:
        raw.connect((host, port))
        for bad_cmd in (b"\n", b"FOO bar\n", b"SET onlykey\n"):
            raw.sendall(bad_cmd)
            assert recv_line(raw).startswith("-ERR ")

    with KVClient(host, port) as client:
        client.set("alive", "true")
        assert client.get("alive") == "true"
    print("PASS: Malformed commands handled without crashing server")

    print("\nAll Stage 1 tests passed!")

def connect(host: str, port: int) -> socket.socket:
    """Raw test socket that fails instead of hanging."""
    return socket.create_connection((host, port), timeout=3)


def recv_lines(sock: socket.socket, n: int) -> list[bytes]:
    buf = bytearray()
    while buf.count(b"\n") < n:
        chunk = sock.recv(65536)
        assert chunk, f"server closed early, got {bytes(buf[:100])!r}"
        buf.extend(chunk)
    return bytes(buf).splitlines()


def run_multi_client_tests(host: str, port: int) -> None:
    # 6. A half-sent command does not block another client
    with connect(host, port) as a, connect(host, port) as b:
        a.sendall(b"SET half ")
        time.sleep(0.05)
        b.sendall(b"GET half\n")
        assert recv_lines(b, 1) == [b"-NOTFOUND no key"]
        a.sendall(b"done\n")
        assert recv_lines(a, 1) == [b"+OK"]
        b.sendall(b"GET half\n")
        assert recv_lines(b, 1) == [b"+done"]
    print("PASS: Partial input does not block others")

    # 7. Many clients open at once, replies go to the right one
    clients = [connect(host, port) for _ in range(50)]
    for i, c in enumerate(clients):
        c.sendall(f"SET k{i} v{i}\n".encode())
    for c in clients:
        assert recv_lines(c, 1) == [b"+OK"]
    for i, c in reversed(list(enumerate(clients))):
        c.sendall(f"GET k{i}\n".encode())
        assert recv_lines(c, 1) == [f"+v{i}".encode()]
    for c in clients:
        c.close()
    print("PASS: 50 concurrent clients")

    # 8. Disconnect in the middle of a command
    with connect(host, port) as a:
        a.sendall(b"SET ghost 1")
    with connect(host, port) as b:
        b.sendall(b"GET ghost\n")
        assert recv_lines(b, 1) == [b"-NOTFOUND no key"]
    print("PASS: Partial command dropped on disconnect")

    # 9. A client that is not reading does not stall the server
    with connect(host, port) as slow, connect(host, port) as other:
        value = b"v" * 32000
        slow.sendall(b"SET big " + value + b"\n")
        assert recv_lines(slow, 1) == [b"+OK"]
        slow.sendall(b"GET big\n" * 500)  # about 16 MB of replies
        time.sleep(0.2)
        other.sendall(b"GET half\n")
        assert recv_lines(other, 1) == [b"+done"]
        assert recv_lines(slow, 500) == [b"+" + value] * 500
    print("PASS: Slow reader served without blocking others")

    # 10. Invalid UTF-8 affects only its own line
    with connect(host, port) as c:
        c.sendall(b"\xff\nGET half\n")
        assert recv_lines(c, 2) == [b"-ERR invalid utf-8", b"+done"]
    print("PASS: Invalid UTF-8")

    # 11. Oversized line: error, then that connection closes
    with connect(host, port) as big, connect(host, port) as other:
        big.sendall(b"x" * 65536)
        assert recv_lines(big, 1) == [b"-ERR message too large"]
        assert big.recv(1) == b""
        other.sendall(b"GET half\n")
        assert recv_lines(other, 1) == [b"+done"]
    print("PASS: Oversized message")

    ## 12. Slow reader disconnects while server has megabytes queued to send
    with connect(host, port) as other:
        other.sendall(b"GET half\n")  # make sure `other` has been accepted
        assert recv_lines(other, 1) == [b"+done"]
        time.sleep(0.1)  # let earlier connections finish closing
        before = len(os.listdir("/proc/self/fd"))

        slow = connect(host, port)
        try:
            slow.sendall(b"GET big\n" * 500)  # queues output on the server
            time.sleep(0.1)
        finally:
            slow.close()  # abrupt close while output is still queued

        time.sleep(0.1)  # let the server notice
        other.sendall(b"GET half\n")
        assert recv_lines(other, 1) == [b"+done"]
        time.sleep(0.1)
        after = len(os.listdir("/proc/self/fd"))
        assert after == before, f"descriptor leak: {before} -> {after}"
    print("PASS: Slow reader disconnect is cleaned up")


def main() -> None:
    host = "127.0.0.1"
    port = 6379

    with KVServer(host, port) as server:
        server_thread = threading.Thread(target=server.serve, daemon=True)
        server_thread.start()

        # Brief pause so accept() is ready
        time.sleep(0.05)
        run_tests(host, port)
        run_multi_client_tests(host, port)


if __name__ == "__main__":
    main()