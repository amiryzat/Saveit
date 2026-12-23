"""The only way out to the internet.

Extractors, downloads, thumbnails and every subprocess use this loopback proxy. It resolves names itself, refuses
non-public addresses, connects to the address it checked (so DNS rebinding and redirects can't slip past), and counts
bytes against a per-job budget.
"""
import asyncio
import base64
import ipaddress
import secrets
import socket
from urllib.parse import urlsplit

from . import config

_NAT = [ipaddress.ip_network(n) for n in ("64:ff9b::/96", "64:ff9b:1::/48", "2002::/16", "2001::/32")]


def is_public(ip: str) -> bool:
    a = ipaddress.ip_address(ip.split("%")[0])
    if a.version == 6:
        if a.ipv4_mapped:
            a = a.ipv4_mapped
        elif any(a in n for n in _NAT):
            return False
    return a.is_global and not (a.is_multicast or a.is_reserved or a.is_unspecified)


class Job:
    def __init__(self, budget):
        self.budget, self.used, self.verdict = budget, 0, None


class Egress:
    def __init__(self):
        self.jobs: dict[str, Job] = {}
        self.server = None

    async def start(self):
        self.server = await asyncio.start_server(self._serve, "127.0.0.1", 0, limit=65536)
        self.port = self.server.sockets[0].getsockname()[1]

    def open(self, budget: int) -> tuple[str, Job, str]:
        """Returns (proxy url, job, token). Call close(token) when the job ends."""
        token = secrets.token_hex(16)
        self.jobs[token] = job = Job(budget)
        return f"http://job:{token}@127.0.0.1:{self.port}", job, token

    def close(self, token):
        self.jobs.pop(token, None)

    async def _addresses(self, host, port):
        infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
        ips = list(dict.fromkeys(i[4][0] for i in infos))
        if f"{host}:{port}" == config.TEST_ALLOW:
            return ips
        # One private answer poisons the whole name.
        if port not in (80, 443) or not ips or not all(is_public(i) for i in ips):
            raise PermissionError
        return ips

    async def _serve(self, r, w):
        up = None
        try:
            head = await asyncio.wait_for(r.readuntil(b"\r\n\r\n"), 15)
            first, *lines = head.decode("latin-1").split("\r\n")
            method, target, _ = first.split(" ", 2)
            hdr = {k.strip().lower(): v.strip() for k, _, v in (x.partition(":") for x in lines if x)}
            auth = hdr.get("proxy-authorization", "")
            token = base64.b64decode(auth[6:]).decode().partition(":")[2] if auth[:6].lower() == "basic " else ""
            job = self.jobs.get(token)
            if not job:
                return await self._refuse(w, "407 Proxy Authentication Required", 'Proxy-Authenticate: Basic realm="x"\r\n')
            if method == "CONNECT":
                host, _, port = target.rpartition(":")
                host, port, forward = host.strip("[]"), int(port), b""
            else:
                u = urlsplit(target)
                if u.scheme != "http":
                    raise PermissionError
                host, port = u.hostname, u.port or 80
                path = (u.path or "/") + (f"?{u.query}" if u.query else "")
                keep = [x for x in lines if x and not x.lower().startswith(("proxy-", "connection:"))]
                forward = "\r\n".join([f"{method} {path} HTTP/1.1", *keep, "Connection: close", "", ""]).encode("latin-1")
            try:
                ips = await self._addresses(host, port)
            except PermissionError:
                job.verdict = "blocked_address"
                return await self._refuse(w, "403 egress-blocked")
            except OSError:
                return await self._refuse(w, "502 name resolution failed")
            for ip in ips[:4]:
                try:
                    ur, up = await asyncio.wait_for(asyncio.open_connection(ip, port), 10)
                    break
                except (OSError, TimeoutError):
                    continue
            else:
                return await self._refuse(w, "502 connection refused")
            if method == "CONNECT":
                w.write(b"HTTP/1.1 200 OK\r\n\r\n")
            else:
                up.write(forward)
            await asyncio.gather(self._pump(r, up, None), self._pump(ur, w, job))
        except (OSError, ValueError, TimeoutError, PermissionError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            pass
        finally:
            for x in (up, w):
                if x:
                    x.close()

    async def _refuse(self, w, status, extra=""):
        w.write(f"HTTP/1.1 {status}\r\n{extra}Content-Length: 0\r\nConnection: close\r\n\r\n".encode())
        await w.drain()

    async def _pump(self, r, w, job):
        try:
            while chunk := await asyncio.wait_for(r.read(65536), 120):
                if job:
                    job.used += len(chunk)
                    if job.used > job.budget:
                        job.verdict = "too_large"
                        return
                w.write(chunk)
                await w.drain()
        except (OSError, TimeoutError):
            pass
        finally:
            w.close()
