"""4자리 연결 키로 붙기 — SPAKE2 (RFC 9382 의 꼴, RFC 3526 의 2048비트 MODP 그룹).

연결 키가 숫자 4자리(1만 가지)라, 키로 만든 값이 하나라도 밖으로 나가면 그것으로 1만 가지를 다 맞혀 보는 데 몇 초면 된다
(예전 /central/info 의 서명이 그랬다). 그래서 키는 오가지 않는다: PC 와 중앙이 키를 섞은 값을 하나씩 주고받아 같은 비밀(K)을
만들고, 그 비밀로 서로 확인값을 보여 준다. 주고받은 값으로는 키를 맞혀 볼 수 없고(엿들은 사람도, 가짜 중앙도), 한 번 붙어 볼
때마다 키 하나만 시험할 수 있다 — 그 횟수는 중앙이 센다 (IP 마다 잠금 + 키 하나당 틀린 시도 상한).

PC 는 중앙이 확인값을 맞게 보여 줘야(= 그 중앙이 키를 안다) 다음으로 넘어간다 — 같은 ID 로 방송하는 가짜 중앙에는 붙지 않는다.
주고받는 값에는 그 요청이 닿은 중앙의 주소(addr)를 섞는다 — 진짜 중앙과의 사이에서 값을 옮겨 주는 기기가 끼면 맞지 않는다.

중앙 `backend/app/pin_join.py` 와 코어닷프린트 `app/pin_join.py` 는 **같은 파일**이다 (두 저장소의 시험이 같은 값을 고정한다).
표준 라이브러리만 쓴다.
"""
import hashlib
import hmac
import itertools
import secrets

#: RFC 3526 2048비트 MODP 그룹 (group 14) — 안전 소수 P = 2Q + 1. 생성원 2 는 차수 Q 인 부분군을 만든다 (P ≡ 7 mod 8)
P = int(
    "FFFFFFFFFFFFFFFFC90FDAA22168C234C4C6628B80DC1CD129024E088A67CC74020BBEA63B139B22514A08798E3404DD"
    "EF9519B3CD3A431B302B0A6DF25F14374FE1356D6D51C245E485B576625E7EC6F44C42E9A637ED6B0BFF5CB6F406B7ED"
    "EE386BFB5A899FA5AE9F24117C4B1FE649286651ECE45B3DC2007CB8A163BF0598DA48361C55D39A69163FA8FD24CF5F"
    "83655D23DCA3AD961C62F356208552BB9ED529077096966D670C354E4ABC9804F1746C08CA18217C32905E462E36CE3B"
    "E39E772C180E86039B2783A2EC07A28FB5C55DF06F4C52C9DE2BCBF6955817183995497CEA956AE515D2261898FA0510"
    "15728E5A8AACAA68FFFFFFFFFFFFFFFF", 16)
Q = (P - 1) // 2
G = 2
SIZE = 256   # 그룹 원소의 바이트 수

PIN_LEN = 4


def _expand(label: bytes, size: int) -> int:
    out = b""
    counter = 0
    while len(out) < size:
        out += hashlib.sha512(label + counter.to_bytes(4, "big")).digest()
        counter += 1
    return int.from_bytes(out[:size], "big")


def _element(label: bytes) -> int:
    """누구도 2 의 몇 제곱인지 모르는 부분군 원소 — 이름표를 해시해 제곱한다 (M · N)."""
    return pow(_expand(label, SIZE + 32) % P, 2, P)


M = _element(b"coredot-spake2-M")
N = _element(b"coredot-spake2-N")


def normalize_pin(text) -> str:
    """'12 34' · '12-34' · ' 1234 ' → '1234'. 숫자 4자리가 아니면 빈칸 (ASCII 숫자만 — 전각 · 다른 문자 숫자는 아님)."""
    raw = "".join(c for c in str(text or "") if c not in " -\t")
    if len(raw) != PIN_LEN or any(c not in "0123456789" for c in raw):
        return ""
    return raw


def new_pin(avoid: str = "") -> str:
    """새 연결 키 — 같은 숫자 넷(0000) · 이어지는 숫자(1234 · 4321)와 바로 앞 키는 피한다."""
    while True:
        pin = f"{secrets.randbelow(10 ** PIN_LEN):0{PIN_LEN}d}"
        steps = {int(b) - int(a) for a, b in itertools.pairwise(pin)}
        if pin != avoid and steps not in ({0}, {1}, {-1}):
            return pin


def _scalar(pin: str, central_id: str) -> int:
    return int.from_bytes(hashlib.sha256(f"coredot-pin|{central_id}|{pin}".encode()).digest(), "big") % Q


def _valid(e: int) -> bool:
    return 1 < e < P - 1 and pow(e, Q, P) == 1


def to_hex(e: int) -> str:
    return e.to_bytes(SIZE, "big").hex()


def from_hex(text) -> int:
    """상대가 보낸 원소 — 모양이 틀리거나 부분군 밖이면 ValueError (작은 부분군으로 키를 빼내는 값을 막는다)."""
    if not isinstance(text, str) or len(text) != SIZE * 2:
        raise ValueError("값의 길이가 맞지 않습니다")
    e = int(text, 16)
    if not _valid(e):
        raise ValueError("그룹 밖의 값입니다")
    return e


def _field(value) -> bytes:
    data = value if isinstance(value, bytes) else str(value).encode()
    return len(data).to_bytes(4, "big") + data


def _key(central_id, addr, host, device, x_elem, y_elem, z_elem, w) -> bytes:
    """주고받은 것 모두 + 공유한 원소 Z + w 로 만든 비밀 K (RFC 9382 의 TT 꼴, 길이를 붙여 이어 붙임)."""
    transcript = b"".join(_field(v) for v in (
        b"coredot-pin-join-v1", central_id, addr, host, device,
        x_elem.to_bytes(SIZE, "big"), y_elem.to_bytes(SIZE, "big"), z_elem.to_bytes(SIZE, "big"),
        w.to_bytes(SIZE, "big")))
    return hashlib.sha256(transcript).digest()


def confirm(k: bytes, side: str) -> str:
    """확인값 — side 는 'central' 또는 'pc' (서로 다른 값이라 상대의 것을 되돌려 보내 통과하지 못한다)."""
    return hmac.new(k, f"coredot-pin-confirm|{side}".encode(), hashlib.sha256).hexdigest()


def pc_start(pin: str, central_id: str, x: int | None = None) -> tuple[int, str]:
    """PC 첫 걸음 → (비밀 x, 보낼 X). x 는 시험에서만 준다."""
    w = _scalar(pin, central_id)
    x = x if x is not None else secrets.randbelow(Q - 1) + 1
    return x, to_hex(pow(G, x, P) * pow(M, w, P) % P)


def central_reply(pin: str, central_id: str, addr: str, host: str, device: str, x_hex: str,
                  y: int | None = None) -> tuple[str, bytes]:
    """중앙 — PC 의 X 를 받아 → (보낼 Y, 비밀 K). X 가 그룹 밖이면 ValueError. y 는 시험에서만 준다."""
    w = _scalar(pin, central_id)
    x_elem = from_hex(x_hex)
    y = y if y is not None else secrets.randbelow(Q - 1) + 1
    y_elem = pow(G, y, P) * pow(N, w, P) % P
    z = pow(x_elem * pow(pow(M, w, P), -1, P) % P, y, P)
    return to_hex(y_elem), _key(central_id, addr, host, device, x_elem, y_elem, z, w)


def pc_finish(pin: str, central_id: str, addr: str, host: str, device: str, x: int, x_hex: str, y_hex: str) -> bytes:
    """PC 둘째 걸음 — 중앙의 Y 로 비밀 K. Y 가 그룹 밖이면 ValueError."""
    w = _scalar(pin, central_id)
    y_elem = from_hex(y_hex)
    z = pow(y_elem * pow(pow(N, w, P), -1, P) % P, x, P)
    return _key(central_id, addr, host, device, int(x_hex, 16), y_elem, z, w)
