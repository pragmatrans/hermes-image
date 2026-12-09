#!/usr/bin/env python3
"""DoH-stub: локальний DNS (127.0.0.1:53), що ходить у провайдерів по HTTPS.

Навіщо: провайдер (AS15377) бачить звичайні DNS-запити відкритим текстом — тобто куди ми
ходимо. ControlD лишається на маці для браузера; контейнер отримує власний шифрований шлях
і не залежить від резолвера хоста.

Провайдери йдуть по черзі; перший, що відповів, стає «основним» до кінця життя процесу.
Адреси DoH-серверів не резолвляться через DNS (інакше куряче-яйце): вони мають бути в
/etc/hosts (compose `extra_hosts`) — 1.1.1.1 one.one.one.one, 9.9.9.9 dns.quad9.net, 8.8.8.8 dns.google.

Запуск: python3 doh_stub.py [--port 53] [--verbose]
Стан: /opt/data/cache/doh.state (сюди пише успіх/провал — це читає сторож).
"""
import errno, json, os, socket, ssl, struct, sys, threading, time
from pathlib import Path

STATE = Path("/opt/data/cache/doh.state")
LOG = Path("/opt/data/cache/doh.log")
PROVIDERS = [
    ("one.one.one.one", "/dns-query"),
    ("dns.quad9.net", "/dns-query"),
    ("dns.google", "/dns/resolve" if False else "/dns-query"),
]
# Bootstrap: якщо імені провайдера немає в /etc/hosts, беремо ці адреси (куряче-яйце: DoH не може
# резолвити сам себе через DNS, який ми ж і замінюємо).
BUILTIN = {"one.one.one.one": "1.1.1.1", "dns.quad9.net": "9.9.9.9", "dns.google": "8.8.8.8"}
# Внутрішні імена Docker (host.docker.internal, імена контейнерів, *.internal) резолвить лише
# вбудований резолвер 127.0.0.11 — у DoH їх немає. Після того як ми забрали resolv.conf собі,
# саме через це «висів» тунель реанімації: host.docker.internal перестав резолвитись.
DOCKER_DNS = ("127.0.0.11", 53)
INTERNAL_SUFFIXES = (".internal", ".local", ".localhost", ".docker")
CACHE_TTL = 300
CACHE_TTL_NEG = 30
TIMEOUT = 2.5          # 3 провайдери × 2.5 с = 7.5 с, влазить у glibc-бюджет з resolv.conf (8 с)

_cache = {}          # ключ: (qname, qtype) -> (до якого часу, wire-відповідь)
_lock = threading.Lock()
_primary = [0]       # індекс провайдера, який спрацював останнім
_docker_skip = [0.0]  # до якого часу не чіпати 127.0.0.11 (на host-network його немає)


def log(msg):
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with open(LOG, "a") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}\n")
    except Exception:
        pass


def state(ok, provider="", err=""):
    try:
        STATE.parent.mkdir(parents=True, exist_ok=True)
        STATE.write_text(json.dumps({"ok": ok, "ts": time.time(), "provider": provider, "err": err}))
    except Exception:
        pass


def query_key(pkt):
    """(імʼя, тип) з питання — для кешу. Парсимо мінімально."""
    try:
        i = 12
        labels = []
        while pkt[i]:
            ln = pkt[i]
            labels.append(pkt[i + 1:i + 1 + ln].decode("latin-1"))
            i += 1 + ln
        qtype = struct.unpack("!H", pkt[i + 1:i + 3])[0]
        return (".".join(labels), qtype)
    except Exception:
        return None


def doh_request(pkt, host, path):
    """POST wire-запиту на DoH. TLS з SNI = ім'я провайдера, зʼєднання за адресою з /etc/hosts."""
    ctx = ssl.create_default_context()
    # Імʼя в сертифікаті ПЕРЕВІРЯЄМО: з'єднання йде на IP з BUILTIN, але server_hostname=host,
    # тож ланцюжок і SAN звіряються з правильним імʼям. Раніше тут стояло False — і будь-який
    # валідний сертифікат (не той хост) проходив перевірку.
    ctx.check_hostname = True
    ctx.verify_mode = ssl.CERT_REQUIRED
    addr = BUILTIN.get(host, host)
    raw = socket.create_connection((addr, 443), timeout=TIMEOUT)
    try:
        tls = ctx.wrap_socket(raw, server_hostname=host)
        head = (
            f"POST {path} HTTP/1.1\r\nHost: {host}\r\n"
            "Content-Type: application/dns-message\r\nAccept: application/dns-message\r\n"
            f"Content-Length: {len(pkt)}\r\nConnection: close\r\n\r\n"
        ).encode()
        tls.sendall(head + pkt)
        buf = b""
        while True:
            chunk = tls.recv(65535)
            if not chunk:
                break
            buf += chunk
        tls.close()
    finally:
        raw.close()
    if not buf.startswith(b"HTTP/1.1 200"):
        raise RuntimeError(buf[:60].decode("latin1", "replace"))
    _, _, body = buf.partition(b"\r\n\r\n")
    if len(body) < 12:
        raise RuntimeError("порожня відповідь")
    return body


def is_internal(name):
    """Імʼя, яке знає лише Docker (host.docker.internal, імена контейнерів, *.internal/.local)."""
    n = (name or "").rstrip(".").lower()
    return bool(n) and ("." not in n or n.endswith(INTERNAL_SUFFIXES))


def docker_request(pkt):
    """Спитати вбудований резолвер Docker. Немає його (network_mode: host) — виняток, і йдемо в DoH."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.settimeout(1.5)
    try:
        s.sendto(pkt, DOCKER_DNS)
        return s.recvfrom(4096)[0]
    finally:
        s.close()


def answer_ttl(body):
    """Скільки тримати відповідь: мінімальний TTL із записів, негативні — коротко.

    Фіксовані 300 с тримали застарілий запис і, гірше, кешували NXDOMAIN на 5 хвилин —
    під час мережевих збоїв це виглядало як «домен зник».
    """
    try:
        rcode = body[3] & 0x0F
        an = struct.unpack("!H", body[6:8])[0]
        if rcode or not an:
            return CACHE_TTL_NEG
        i = 12
        while body[i]:
            i += 1 + body[i]
        i += 5
        ttls = []
        for _ in range(an):
            if i >= len(body):
                break
            if body[i] & 0xC0 == 0xC0:
                i += 2
            else:
                while body[i]:
                    i += 1 + body[i]
                i += 1
            typ, _cls, ttl, rdlen = struct.unpack("!HHIH", body[i:i + 10])
            i += 10
            if typ in (1, 2, 5, 6, 15, 16, 28, 33, 35):
                ttls.append(ttl)
            i += rdlen
        return max(CACHE_TTL_NEG, min(CACHE_TTL, min(ttls))) if ttls else CACHE_TTL
    except Exception:
        return CACHE_TTL


def resolve(pkt):
    key = query_key(pkt)
    now = time.time()
    if key:
        with _lock:
            hit = _cache.get(key)
        if hit and hit[0] > now:
            resp = bytearray(hit[1])
            resp[0:2] = pkt[0:2]        # той самий transaction id
            state(True, "cache")
            return bytes(resp), "cache"
    if key and is_internal(key[0]) and time.time() >= _docker_skip[0]:
        try:
            body = docker_request(pkt)
            state(True, "docker-dns")
            return body, "docker-dns"
        except Exception as e:
            # немає 127.0.0.11 (network_mode: host) — не стукаємо туди 10 хв, інакше кожне
            # внутрішнє імʼя платить 1.5 с таймауту
            _docker_skip[0] = time.time() + 600
            log(f"docker-dns мовчить на {key[0]} ({type(e).__name__}) — 10 хв питаю DoH")
    order = list(range(len(PROVIDERS)))
    start = _primary[0]
    order = order[start:] + order[:start]
    errs = []
    for idx in order:
        host, path = PROVIDERS[idx]
        try:
            body = doh_request(pkt, host, path)
            _primary[0] = idx
            if key:
                with _lock:
                    _cache[key] = (time.time() + answer_ttl(body), body)
            state(True, host)
            return body, host
        except Exception as e:
            errs.append(f"{host}: {type(e).__name__}: {e}")
    state(False, err="; ".join(errs))
    log("усі провайдери відмовили: " + "; ".join(errs))
    raise RuntimeError(errs[-1] if errs else "no providers")


def serve_udp(sock, verbose):
    while True:
        try:
            pkt, peer = sock.recvfrom(4096)
        except Exception:
            continue
        try:
            resp, via = resolve(pkt)
            sock.sendto(resp, peer)
            if verbose:
                log(f"udp {query_key(pkt)} via {via}")
        except Exception as e:
            log(f"udp fail: {e}")


def serve_tcp(srv, verbose):
    while True:
        try:
            conn, _ = srv.accept()
        except Exception:
            continue
        try:
            conn.settimeout(TIMEOUT)
            ln = struct.unpack("!H", conn.recv(2))[0]
            pkt = b""
            while len(pkt) < ln:
                chunk = conn.recv(ln - len(pkt))
                if not chunk:
                    break
                pkt += chunk
            resp, via = resolve(pkt)
            conn.sendall(struct.pack("!H", len(resp)) + resp)
            if verbose:
                log(f"tcp {query_key(pkt)} via {via}")
        except Exception as e:
            log(f"tcp fail: {e}")
        finally:
            try:
                conn.close()
            except Exception:
                pass


RESOLV = Path("/etc/resolv.conf")
RESOLV_BAK = Path("/etc/resolv.conf.docker.bak")


def claim_resolv():
    """Переводимо систему на себе: nameserver 127.0.0.1.

    Docker генерує resolv.conf один раз і далі не перезаписує — тому образ може «забрати» DNS
    собі без правок compose на кожному хості. Оригінал зберігаємо поруч, щоб було куди відкотити.
    """
    try:
        cur = RESOLV.read_text() if RESOLV.exists() else ""
    except Exception:
        return
    if "nameserver 127.0.0.1" in cur and "doh-stub" in cur and "timeout:8" in cur:
        return
    try:
        if not RESOLV_BAK.exists() and cur:
            RESOLV_BAK.write_text(cur)
        # timeout:8 attempts:1 — glibc за замовчуванням чекає 5 с×2 і здається раніше, ніж стаб
        # встигає перебрати трьох провайдерів; бюджет 8 с ≥ 3×2.5 с.
        RESOLV.write_text(
            "# Керується doh-stub (Hermes): DNS іде по HTTPS, а не відкритим текстом.\n"
            "# Оригінал Docker: /etc/resolv.conf.docker.bak\n"
            "nameserver 127.0.0.1\noptions ndots:0 timeout:8 attempts:1\n"
        )
        log("resolv.conf → nameserver 127.0.0.1")
    except Exception as e:
        log(f"не зміг переписати resolv.conf: {type(e).__name__}: {e}")


def _bind(port):
    """Захопити UDP+TCP на 127.0.0.1:port. Обидва — бо DNS ходить і так, і так."""
    u = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    u.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    u.bind(("127.0.0.1", port))
    try:
        t = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        t.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        t.bind(("127.0.0.1", port))
        t.listen(32)
    except OSError:
        u.close()
        raise
    return u, t


def main():
    port = 53
    verbose = "--verbose" in sys.argv
    if "--port" in sys.argv:
        port = int(sys.argv[sys.argv.index("--port") + 1])
    # Порт може бути зайнятий ЗАКОННО: у `network_mode: host` на :53 уже сидить резолвер хоста
    # (dnsmasq), і тоді stub просто не потрібен. Без цієї гілки s6 перезапускав нас ~1 раз на
    # секунду з трейсбеком `Address already in use`, забиваючи docker logs. Тихо чекаємо: якщо
    # порт звільниться — піднімемось самі, без перезапуску контейнера.
    busy_logged = False
    while True:
        try:
            u, t = _bind(port)
            break
        except OSError as e:
            if e.errno != errno.EADDRINUSE:
                raise
            if not busy_logged:
                log(f"порт {port} зайнятий ({e.strerror}) — stub не потрібен, чекаю тихо")
                busy_logged = True
            time.sleep(60)
    # resolv.conf забираємо ЛИШЕ після того, як порт уже слухає: інакше між двома діями є вікно,
    # у якому система резолвить у нікуди (саме так ловили «Could not resolve host» на рестарті).
    claim_resolv()
    log(f"старт на 127.0.0.1:{port}, провайдери: {[p[0] for p in PROVIDERS]}")
    threading.Thread(target=serve_tcp, args=(t, verbose), daemon=True).start()
    serve_udp(u, verbose)


if __name__ == "__main__":
    main()