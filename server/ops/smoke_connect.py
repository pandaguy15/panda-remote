#!/usr/bin/env python3
"""Connection smoke test against a live Panda Remote server (hbbs + hbbr), standard library only.

    smoke_connect.py --host 127.0.0.1 --key-file data/keys/id_ed25519.pub [--state data/deploy/smoke-peer.json]

Speaks the real RustDesk rendezvous protocol, the way an attended session starts:

  1. a test "customer" peer registers its ID over UDP 21116 (RegisterPeer / RegisterPk)
  2. a test "technician" asks hbbs over TCP 21116 to connect to that ID with OUR key
     (PunchHoleRequest)  ->  hbbs must forward the request to the customer peer
     (PunchHole or FetchLocalAddr arrives on its UDP socket)
  3. the same request with a WRONG key must be refused (LICENSE_MISMATCH): -k _ enforced
  4. two sockets meet on the relay hbbr TCP 21117 (RequestRelay with our key) and bytes
     pass both ways; a wrong key is refused
Exit 0 = all passed. Prints one line per check, nothing secret (the key is never printed).
The test peer's ID / uuid / pk are kept in --state so repeated runs reuse one hbbs entry.
"""
import argparse
import json
import os
import secrets
import socket
import struct
import sys
import time

# --------------------------------------------------------------- protobuf (just enough)


def varint(n):
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def field(num, value):
    if isinstance(value, bool):
        return varint(num << 3) + varint(int(value))
    if isinstance(value, int):
        return varint(num << 3) + varint(value & 0xFFFFFFFFFFFFFFFF)
    if isinstance(value, str):
        value = value.encode()
    return varint((num << 3) | 2) + varint(len(value)) + value


def msg(num, *fields):
    """RendezvousMessage with oneof field `num` set to a message made of `fields`."""
    return field(num, b"".join(fields))


def read_varint(b, i):
    n = shift = 0
    while True:
        c = b[i]
        i += 1
        n |= (c & 0x7F) << shift
        if not c & 0x80:
            return n, i
        shift += 7


def parse(b):
    """{field_number: value} (last wins); length-delimited values stay bytes."""
    out, i = {}, 0
    while i < len(b):
        key, i = read_varint(b, i)
        num, wt = key >> 3, key & 7
        if wt == 0:
            v, i = read_varint(b, i)
        elif wt == 2:
            ln, i = read_varint(b, i)
            v, i = b[i:i + ln], i + ln
        elif wt == 5:
            v, i = b[i:i + 4], i + 4
        elif wt == 1:
            v, i = b[i:i + 8], i + 8
        else:
            raise ValueError(f"wire type {wt}")
        out[num] = v
    return out


def frame(payload):
    """hbb_common BytesCodec: little-endian (len << 2 | header_len - 1)."""
    n = len(payload)
    if n <= 0x3F:
        return struct.pack("<B", n << 2) + payload
    if n <= 0x3FFF:
        return struct.pack("<H", (n << 2) | 1) + payload
    if n <= 0x3FFFFF:
        return struct.pack("<I", (n << 2) | 2)[:3] + payload
    return struct.pack("<I", (n << 2) | 3) + payload


def read_frame(sock, timeout=8):
    sock.settimeout(timeout)
    first = sock.recv(1)
    if not first:
        raise ConnectionError("closed")
    hl = (first[0] & 3) + 1
    rest = b""
    while len(rest) < hl - 1:
        rest += sock.recv(hl - 1 - len(rest))
    n = int.from_bytes(first + rest, "little") >> 2
    data = b""
    while len(data) < n:
        chunk = sock.recv(n - len(data))
        if not chunk:
            raise ConnectionError("closed")
        data += chunk
    return data


# RendezvousMessage oneof numbers (hbb_common/protos/rendezvous.proto)
REGISTER_PEER, REGISTER_PEER_RESPONSE = 6, 7
PUNCH_HOLE_REQUEST, PUNCH_HOLE, PUNCH_HOLE_RESPONSE = 8, 9, 11
FETCH_LOCAL_ADDR = 12
REGISTER_PK, REGISTER_PK_RESPONSE = 15, 16
REQUEST_RELAY = 18
FAILURE = {0: "ID_NOT_EXIST", 2: "OFFLINE", 3: "LICENSE_MISMATCH", 4: "LICENSE_OVERUSE"}

RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append(bool(ok))
    print(("PASS  " if ok else "FAIL  ") + name + ("" if ok or not detail else f"  ({detail})"), flush=True)


def load_state(path):
    try:
        with open(path) as f:
            s = json.load(f)
            if s.get("id") and s.get("uuid") and s.get("pk"):
                return s
    except (OSError, ValueError):
        pass
    s = {"id": "pandasmoke" + "".join(secrets.choice("0123456789") for _ in range(5)),
         "uuid": secrets.token_hex(16), "pk": secrets.token_hex(32)}
    if path:
        try:
            os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
            with open(path, "w") as f:
                json.dump(s, f)
            os.chmod(path, 0o600)
        except OSError:
            pass
    return s


def udp_call(sock, addr, payload, want, timeout=5):
    sock.sendto(payload, addr)
    end = time.time() + timeout
    while time.time() < end:
        sock.settimeout(max(0.1, end - time.time()))
        try:
            data, _ = sock.recvfrom(65535)
        except socket.timeout:
            break
        m = parse(data)
        if want in m:
            return parse(m[want]) if isinstance(m[want], bytes) else m[want]
    return None


def punch(host, port, peer_id, key):
    with socket.create_connection((host, port), timeout=8) as t:
        t.sendall(frame(msg(PUNCH_HOLE_REQUEST, field(1, peer_id), field(3, key), field(6, "1.5.5"))))
        try:
            m = parse(read_frame(t, 6))
        except (socket.timeout, ConnectionError):
            return None
        return parse(m[PUNCH_HOLE_RESPONSE]) if PUNCH_HOLE_RESPONSE in m else {}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--hbbs-port", type=int, default=21116)
    ap.add_argument("--hbbr-port", type=int, default=21117)
    ap.add_argument("--relay-host", default="", help="default: --host")
    ap.add_argument("--key-file", required=True)
    ap.add_argument("--state", default="")
    a = ap.parse_args()
    key = open(a.key_file).read().strip()
    wrong = key[:-4] + ("AAA=" if not key.endswith("AAA=") else "BBB=")
    st = load_state(a.state)
    addr = (a.host, a.hbbs_port)

    # 1. customer peer comes online
    u = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        r = udp_call(u, addr, msg(REGISTER_PEER, field(1, st["id"]), field(2, 0)), REGISTER_PEER_RESPONSE)
        check("hbbs answers RegisterPeer (UDP 21116)", r is not None, "no answer")
        r = udp_call(u, addr, msg(REGISTER_PK, field(1, st["id"]), field(2, bytes.fromhex(st["uuid"])),
                                  field(3, bytes.fromhex(st["pk"]))), REGISTER_PK_RESPONSE)
        res = (r or {}).get(1, 0)
        check("test peer registered (RegisterPk OK)", r is not None and res == 0, f"result={res}")
        udp_call(u, addr, msg(REGISTER_PEER, field(1, st["id"]), field(2, 0)), REGISTER_PEER_RESPONSE, 2)

        # 3. wrong key refused
        r = punch(a.host, a.hbbs_port, st["id"], wrong)
        check("connect with a WRONG server key is refused (LICENSE_MISMATCH)",
              r is not None and r.get(3) == 3, f"response={None if r is None else FAILURE.get(r.get(3, 0))}")

        # 2. right key: hbbs forwards the request to the customer peer
        u.settimeout(0.2)
        try:
            while True:
                u.recvfrom(65535)
        except (socket.timeout, BlockingIOError):
            pass
        got = {}

        def tech():
            got["resp"] = punch(a.host, a.hbbs_port, st["id"], key)
        import threading
        th = threading.Thread(target=tech, daemon=True)
        th.start()
        forwarded = None
        end = time.time() + 8
        while time.time() < end and forwarded is None:
            u.settimeout(max(0.1, end - time.time()))
            try:
                data, _ = u.recvfrom(65535)
            except socket.timeout:
                break
            m = parse(data)
            if PUNCH_HOLE in m or FETCH_LOCAL_ADDR in m:
                forwarded = "PunchHole" if PUNCH_HOLE in m else "FetchLocalAddr"
        th.join(1)
        check("connect request with OUR key reaches the customer peer", forwarded,
              f"no PunchHole/FetchLocalAddr; tech got {got.get('resp')}")
        r = punch(a.host, a.hbbs_port, "pandanoexist" + secrets.token_hex(2), key)
        check("unknown ID is reported as such (ID_NOT_EXIST)", r is not None and r.get(3, 0) == 0, f"{r}")
    finally:
        u.close()

    # 4. relay
    rid = secrets.token_hex(8)

    def relay_sock(k):
        s = socket.create_connection((a.relay_host or a.host, a.hbbr_port), timeout=8)
        s.sendall(frame(msg(REQUEST_RELAY, field(2, rid if k == key else rid + "x"), field(6, k))))
        return s
    try:
        s1 = relay_sock(key)
        time.sleep(0.3)
        s2 = relay_sock(key)
        time.sleep(0.5)
        s1.sendall(frame(b"panda-smoke-ping"))
        s2.settimeout(6)
        ok1 = read_frame(s2) == b"panda-smoke-ping"
        s2.sendall(frame(b"panda-smoke-pong"))
        ok2 = read_frame(s1) == b"panda-smoke-pong"
        check("relay hbbr (TCP 21117) pairs two sides and carries data both ways", ok1 and ok2)
        s1.close()
        s2.close()
    except (OSError, ConnectionError) as e:
        check("relay hbbr (TCP 21117) pairs two sides and carries data both ways", False, f"{type(e).__name__}: {e}")
    try:
        s = socket.create_connection((a.relay_host or a.host, a.hbbr_port), timeout=8)
        s.sendall(frame(msg(REQUEST_RELAY, field(2, secrets.token_hex(8)), field(6, wrong))))
        s.settimeout(4)
        try:
            refused = s.recv(1) == b""
        except ConnectionResetError:
            refused = True
        except socket.timeout:
            refused = False
        s.close()
        check("relay refuses a WRONG server key", refused, "connection stayed open")
    except OSError as e:
        check("relay refuses a WRONG server key", False, str(e))

    print(f"smoke_connect: {sum(RESULTS)}/{len(RESULTS)} passed")
    sys.exit(0 if all(RESULTS) else 1)


if __name__ == "__main__":
    main()
