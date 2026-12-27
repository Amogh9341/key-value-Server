# CLAUDE.md — Local Key-Value Server (KVS)

## 1. Project Purpose & Scope
This repository is a self-study systems project built to:
1. **Document Computer Networks (CN) & Operating Systems (OS) studies** with reproducible experiments, benchmarks, and Linux profiling outputs in the `README.md`.
2. **Practice OOP, HLD, and LLD** ("Design an in-memory key-value store") in preparation for a **Walmart SDE Internship (May 2027)** and future systems/SDE interviews.

* **Core Deliverable (v1):** Stages 1–5 in **Python 3** (standard library only, running on Linux/Ubuntu). No external web frameworks, Redis libraries, or third-party databases.
* **Deferred / Optional (v2):** Stages 6–8 (replication, Raft consensus, distributed load test) and a C++ port. Do **not** build or scaffold v2 features until Stage 5 is complete and documented.
* **Out of Scope (v1):** Transactions, key TTL/expiry, non-string data types, authentication/TLS, and sharding.

---

## 2. AI Collaborator Rules (STRICT)
I learn by owning the architecture and knowing *why* every file, class, and line exists—not by reading pre-hardened boilerplate dumps. Follow these rules strictly in every session:

1. **Never jump straight to full implementation code.** At the start of any stage or feature, prompt me to sketch the **HLD (boxes with `I/p` and `O/p` contracts)** and **LLD (classes, state attributes, public methods, and `None`/edge-case handling)** first.
2. **Act like an SDE LLD/HLD interviewer:** Critique my design for coupling, Single Responsibility violations, state management, `None`/error states, and design pattern choices *before* writing code.
3. **Earned complexity only:** Build the clean modular core first. Do **not** proactively pack classes with defensive guards (`max_line_bytes`, `_require_socket`, timeouts, custom exception hierarchies) unless tied to a specific failure mode we have explicitly discussed.
4. **Where to assist directly:** Help write test harnesses, edge-case breakage scripts, load generators, and interpret Wireshark, `strace`, `perf`, `/proc`, and `ss` outputs.
5. **Anchor every stage to the `README.md`:** Before moving to the next stage, remind me to run the verification experiment and log the concrete proof/artifact in the README.
6. **Domain intuition:** My background is ECE (control systems, ROS2, Gazebo, PX4). Concise analogies to serial/UART framing, interrupt-driven MCUs, or ROS2 executors are welcome when explaining OS/networking primitives.

---

## 3. Design-First Workflow (Repeat for Every Stage)
1. **HLD First:** Define component boundaries and explicit `I/p` → `O/p` dataflow contracts.
2. **LLD Class Design:** Sketch modular classes, interfaces, and patterns; review like a mock interview.
3. **Incremental Implementation:** Write small, single-responsibility classes that carry cleanly from Stage 1 → Stage 5 (prefer composition over inheritance, e.g., `KVClient` *has* a socket, never inherits from `socket.socket`).
4. **Experiment & Document:** Run the stage's verification test and record the evidence in `README.md`.

---

## 4. Wire Protocol & System Constraints (v1 Spec)
* **Transport:** Raw TCP over IPv4 (`127.0.0.1`, configurable port, default `6379`). Server sockets must enable `SO_REUSEADDR`.
* **Framing:** Newline-delimited UTF-8 text (`\n` terminator; strip trailing `\r`). Must handle commands split across multiple `recv()` calls and multiple commands joined in one `recv()` call in arrival order.
* **Commands & Replies:**
  * `SET <key> <value>\n` → `OK\n` (or `ERR <reason>\n`)
  * `GET <key>\n` → `<value>\n` or `(nil)\n` (or `ERR <reason>\n`)
  * `DEL <key>\n` → `1\n` (deleted) or `0\n` (not found) (or `ERR <reason>\n`)
  * Keys and values are non-empty UTF-8 strings without whitespace.
* **Hard Limits & Failsafes:**
  * Max single command/reply length: **64 KiB (65,536 bytes)** without `\n` → reject with `ERR` and drop/clear buffer to cap memory.
  * Malformed input (empty line, wrong arity, unknown command, invalid UTF-8) → reply `ERR <reason>\n`, keep server alive.
  * Abrupt client disconnect (`recv()` returns `b""` or `ConnectionResetError`) → close FD and free that client's buffer without affecting other clients.

---

## 5. Stage-by-Stage Roadmap & Done Criteria

| Stage | Scope | HLD Pattern | Target LLD Classes & Patterns | Done When (README Artifact) |
| :--- | :--- | :--- | :--- | :--- |
| **1** | Single client, single server (`SET`/`GET`/`DEL`, TCP framing) | Request-Response over TCP byte stream | Split monolith into `ProtocolParser`, `Command`, and `StorageEngine` (`InMemoryStore`) + reusable `KVClient`. | All commands + split/joined/bad/oversized tests pass; **Wireshark capture** of TCP framing documented. |
| **2** | Many clients, single-threaded (`epoll` / `selectors`) | **Reactor Pattern** (non-blocking I/O) | `Connection` state object (per-client `fd`, read/write buffers) + `EventLoop` dispatcher. | Holds **1,000 concurrent connections** without OOM; one slow/disconnected client does not stall others. |
| **3** | Many clients, multithreaded | **Thread-Pool / Shared-State Concurrency** | **Decorator Pattern**: wrap `StorageEngine` in `ThreadSafeStore` (locks/RWLock) without altering core store logic. | Concurrent read/write stress test passes with zero corrupted or half-updated values. |
| **4** | Crash recovery & durability (WAL + `fsync`) | **Write-Ahead Logging (WAL)** | `WriteAheadLog` + **Strategy Pattern** for `FsyncPolicy` (`AlwaysFsync` per reply vs. `PeriodicFsync` 1s). | `kill -9` test shows zero lost acknowledged writes in per-reply mode; restarts cleanly after a half-written final WAL record. |
| **5** | Load testing & Linux profiling | Throughput & tail-latency benchmarking | Benchmark harness using `KVClient` worker pool. | README table comparing **throughput (ops/s)** and **p50/p99 latency** across all 4 modes (`epoll`/threads × both `fsync` modes) + `strace`, `perf`, `/proc`, and `ss` findings. |