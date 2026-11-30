"""Test-only network block. Loaded by every Python subprocess a test starts (via PYTHONPATH)
and imported by tests/conftest.py. Only loopback and unix sockets may be reached."""
import os
import socket

if os.environ.get("ERA_TEST_NETGUARD") == "1" and not getattr(socket, "_era_guarded", False):
    class NetworkBlocked(ConnectionError):
        pass

    _LOCAL = {"127.0.0.1", "::1", "localhost", "0.0.0.0", "", None}

    def _is_local(host):
        if isinstance(host, bytes):
            host = host.decode("ascii", "ignore")
        return host in _LOCAL or str(host).startswith("127.")

    def _log(host):
        path = os.environ.get("ERA_TEST_NETGUARD_LOG")
        if path:
            with open(path, "a") as fh:
                fh.write(f"{os.environ.get('PYTEST_CURRENT_TEST', 'subprocess/thread')}\t{host}\n")

    def _check(host):
        if not _is_local(host):
            _log(host)
            raise NetworkBlocked(f"tests may not reach the network (blocked: {host})")

    _connect, _connect_ex, _gai = socket.socket.connect, socket.socket.connect_ex, socket.getaddrinfo

    def connect(self, address):
        if isinstance(address, tuple):
            _check(address[0])
        return _connect(self, address)

    def connect_ex(self, address):
        if isinstance(address, tuple):
            _check(address[0])
        return _connect_ex(self, address)

    def getaddrinfo(host, *a, **k):
        _check(host)
        return _gai(host, *a, **k)

    socket.socket.connect, socket.socket.connect_ex = connect, connect_ex
    socket.getaddrinfo, socket._era_guarded = getaddrinfo, True
