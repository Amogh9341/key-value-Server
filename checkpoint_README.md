# Local Key-Value Server (KVS)

A TCP key-value store built from scratch in **Python 3** (standard library only, Linux) to ground Computer Networks and Operating Systems fundamentals in working systems code and practice HLD/LLD.

## Status
- [x] **Stage 1:** Single-client TCP server & framing (`SET` / `GET` / `DEL`)
- [x] **Stage 2:** Single-threaded concurrent server (`selectors` / `epoll` Reactor)
- [ ] **Stage 3 (Paused — Pending OS Study):** Durability & crash recovery (WAL + `fsync`)
- [ ] **Stage 4 (Paused — Pending OS Study):** Multithreading & shared-state concurrency
- [ ] **Stage 5 (Paused — Pending OS Study):** Load testing & Linux profiling (`strace`, `perf`, `/proc`, `ss`)

> **Checkpoint note:** Stages 1–2 cover the networking layer (socket lifecycles, TCP byte-stream framing, non-blocking I/O, and `epoll`). Stages 3–5 are paused until after the OS study block (OSTEP), since they focus on concurrency, the kernel page cache, `fsync`, and Linux profiling.

---

## Wire Protocol (v1)
- **Transport:** Raw TCP over IPv4 (`127.0.0.1:6379`, `SO_REUSEADDR` enabled).
- **Framing:** Newline-delimited UTF-8 commands (`\n`, trailing `\r` stripped). Handles commands split across multiple `recv()` calls and multiple commands joined in a single `recv()`.
- **Replies (RESP-style):**
  - `SET <key> <value>\n` → `+OK\r\n` (or `-ERR <reason>\r\n`)
  - `GET <key>\n` → `+<value>\r\n` or `-NOTFOUND no such key\r\n` (or `-ERR <reason>\r\n`)
  - `DEL <key>\n` → `+1\r\n` (deleted) or `+0\r\n` (not found)
- **Limits:** Non-empty whitespace-free UTF-8 tokens; `MAX_KEY_BYTES = 1024`, `MAX_VALUE_BYTES = 32768`, `max_buffer_size = 65536` (64 KiB cap per client).

---

## Architecture (Stages 1–2)

| Component | Responsibility | Key Design Decisions |
| :--- | :--- | :--- |
| **`KVClient`** | Reusable TCP client (`set`, `get`, `delete`) | Composition over inheritance (`self.sock`); caller-owned lifecycle (`connect`/`disconnect`, context manager); persistent `bytearray` framing buffer; raises `KVError` on transport/protocol errors. |
| **`ServerDatabase`** | In-memory key-value storage (`dict`) | Decoupled from networking behind `set`/`get`/`delete` so WAL and thread-safe decorators plug in later without modifying `KVServer`. |
| **`Connection`** | Per-client socket state & framing | Owns one accepted client socket and its private `in_buffer` / `out_buffer` (64 KiB cap), preventing cross-client buffer leaks and slow-reader stalls. |
| **`KVServer`** | Listener lifecycle, event loop & dispatch | Context manager controls listening socket (`bind`/`listen`/`close`). Stage 2 uses `selectors.DefaultSelector` (`epoll` on Linux) with non-blocking sockets, toggling `EVENT_WRITE` only while `out_buffer` has pending bytes. |

---

## Verification Log

### Stage 1 — Framing & Edge Cases
- Passed: `SET`/`GET`/`DEL` round-trips, missing keys (`-NOTFOUND`), split packets, joined/pipelined commands, invalid UTF-8 (`-ERR`), oversized lines (>64 KiB), and abrupt client disconnects (`b""`).
- *(Optional artifact to attach later: Wireshark loopback capture of TCP framing.)*

### Stage 2 — Single-Threaded Concurrency (`epoll` Reactor)
- Passed: Multiple concurrent clients, partial reads across clients, slow readers with non-blocking `out_buffer` backpressure, burst replies, oversized line rejection, and clean disconnect handling.
- *(Fill in when run: `1,000` concurrent connections verified with `listen(1024)` and raised `ulimit -n`.)*

---

## Resume Plan (Post-OS Study)
1. **WAL & Crash Recovery:** Wrap `ServerDatabase` in a durable store (`AlwaysFsync` vs. `PeriodicFsync`) and verify with `kill -9` + truncated-tail replay.
2. **Multithreading:** Wrap the durable store in `ThreadSafeStore` so a single lock serializes both WAL appends and in-memory updates.
3. **Benchmarks & Profiling:** Measure throughput (ops/s) and p50/p99 latency across `epoll` vs. threads × both `fsync` modes, backed by `strace`, `perf`, `/proc`, and `ss`.