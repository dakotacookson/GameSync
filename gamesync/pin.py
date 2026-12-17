"""Talking to the hub only: its certificate is remembered when a device joins, and every later
connection must present the same one. The hub uses a self-signed certificate, so ordinary
checks cannot tell it from another computer on the network that answers at its address."""
import hashlib
import http.client
import ssl
import urllib.request


class PinError(OSError):
    """A different computer answered at the hub's address."""


MESSAGE = ("the hub's identity changed: a different computer answered at its address. If you set "
           "the hub up again, join it again from SaveFerry (Hub); otherwise check your network.")


def _ctx():
    ctx = ssl.create_default_context()
    ctx.check_hostname = False                     # self-signed: checked by fingerprint instead
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


def fingerprint(host, port, timeout=10):
    """SHA-256 of the certificate the computer at host:port presents."""
    import socket
    with socket.create_connection((host, int(port)), timeout=timeout) as raw:
        with _ctx().wrap_socket(raw, server_hostname=host) as s:
            return hashlib.sha256(s.getpeercert(binary_form=True)).hexdigest()


class _Handler(urllib.request.HTTPSHandler):
    def __init__(self, pin):
        self._c = _ctx()
        super().__init__(context=self._c)
        self.pin = pin

    def https_open(self, req):
        pin = self.pin

        class Conn(http.client.HTTPSConnection):
            def connect(self):
                super().connect()
                got = hashlib.sha256(self.sock.getpeercert(binary_form=True)).hexdigest()
                if got != pin:
                    self.close()
                    raise PinError(MESSAGE)
        return self.do_open(Conn, req, context=self._c)


def urlopen(req, timeout, pin=None, context=None):
    """urllib's urlopen; with pin, the server's certificate must have that fingerprint."""
    if not pin or not str(getattr(req, "full_url", req)).startswith("https:"):
        return urllib.request.urlopen(req, timeout=timeout, context=context)
    return urllib.request.build_opener(_Handler(pin)).open(req, timeout=timeout)


def is_pin_error(ex):
    return isinstance(ex, PinError) or isinstance(getattr(ex, "reason", None), PinError)
