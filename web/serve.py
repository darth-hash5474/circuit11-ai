"""Production entry point: listen on IPv4 (Fly's proxy and health checks) and IPv6 (circuit11.com over Fly's private network).

`uvicorn --host ::` opens an IPv6-only socket, so IPv4 callers can't connect; `--host 0.0.0.0` leaves out IPv6. Two sockets cover both."""
import os
import socket

import uvicorn


def _listen(family: int, host: str, port: int) -> socket.socket:
    sock = socket.socket(family, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    if family == socket.AF_INET6:
        sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)   # IPv4 has its own socket
    sock.bind((host, port))
    sock.set_inheritable(True)
    return sock


def main() -> None:
    port = int(os.environ.get("PORT", "8080"))
    sockets = [_listen(socket.AF_INET, "0.0.0.0", port)]
    try:
        sockets.append(_listen(socket.AF_INET6, "::", port))
    except OSError:
        pass                      # no IPv6 on this machine (for example a local container): IPv4 alone is fine
    config = uvicorn.Config("web.main:app", proxy_headers=True, forwarded_allow_ips="*", access_log=False)
    uvicorn.Server(config).run(sockets=sockets)   # --no-access-log: the app writes its own log without query strings


if __name__ == "__main__":
    main()
