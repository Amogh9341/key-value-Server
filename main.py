import socket
import threading
import time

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
    return buf.split(b"\n", 1)[0].decode("utf-8", errors="replace")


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
        assert recv_line(raw) == "OK"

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
        assert replies == ["OK", "OK", "1", "2", "1"], f"Got {replies}"
    print("PASS: Joined message framing")

    # 5. Malformed commands (server returns ERR and stays alive)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as raw:
        raw.connect((host, port))
        for bad_cmd in (b"\n", b"FOO bar\n", b"SET onlykey\n"):
            raw.sendall(bad_cmd)
            assert recv_line(raw).startswith("ERR ")

    with KVClient(host, port) as client:
        client.set("alive", "true")
        assert client.get("alive") == "true"
    print("PASS: Malformed commands handled without crashing server")

    print("\nAll Stage 1 tests passed!")


def main() -> None:
    host = "127.0.0.1"
    port = 6379

    with KVServer(host, port) as server:
        server_thread = threading.Thread(target=server.serve, daemon=True)
        server_thread.start()

        # Brief pause so accept() is ready
        time.sleep(0.05)
        run_tests(host, port)


if __name__ == "__main__":
    main()