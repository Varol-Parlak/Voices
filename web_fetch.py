"""Approved, bounded public HTTPS retrieval for project documentation."""

import http.client
import ipaddress
import queue
import re
import socket
import ssl
import threading
import time
from html.parser import HTMLParser
from urllib.parse import quote, urljoin, urlsplit, urlunsplit

MAX_BYTES = 2 * 1024 * 1024
MAX_REDIRECTS = 3
TIMEOUT = 15
REDIRECTS = {301, 302, 303, 307, 308}
TEXT_TYPES = {"text/plain", "text/html", "text/markdown", "text/x-markdown", "application/json",
              "application/xhtml+xml"}
DNS_SLOTS = threading.BoundedSemaphore(4)


def destination(value):
    if not value or len(value) > 2048 or any(c.isspace() or not c.isprintable() or c == "\\" for c in value):
        raise ValueError("Enter a public HTTPS URL without whitespace or credentials.")
    try:
        parts = urlsplit(value)
        port = parts.port or 443
        host = parts.hostname
        if parts.scheme != "https" or not host or "@" in parts.netloc or "%" in parts.netloc or parts.port == 0:
            raise ValueError
        if ":" in host:
            if not re.fullmatch(r"\[[0-9a-fA-F:.]+\](?::[0-9]+)?", parts.netloc):
                raise ValueError
            host = ipaddress.IPv6Address(host).compressed
            authority = f"[{host}]"
        else:
            host = host.encode("idna").decode("ascii").lower().rstrip(".")
            if not re.fullmatch(r"[a-z0-9.-]{1,253}", host) or "." not in host or any(
                not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) for label in host.split(".")
            ):
                raise ValueError
            authority = host
    except (UnicodeError, ValueError):
        raise ValueError("Enter a valid public HTTPS URL without credentials.") from None
    if port != 443:
        authority += f":{port}"
    path = quote(parts.path or "/", safe="/!$&'()*+,;=:@~-._%")
    query = quote(parts.query, safe="/?!$&'()*+,;=:@~-._%")
    return urlunsplit(("https", authority, path, query, "")), host, port


def origin(url):
    return "https://" + urlsplit(url).netloc


def public_address(value):
    address = ipaddress.ip_address(value)
    if address.version == 6 and address.ipv4_mapped:
        return public_address(str(address.ipv4_mapped))
    return (address.is_global and not address.is_multicast and not address.is_reserved
            and not getattr(address, "is_site_local", False)
            and not getattr(address, "scope_id", None)
            and not (address.version == 6 and any(address in network for network in (
                ipaddress.IPv6Network("64:ff9b::/96"), ipaddress.IPv6Network("64:ff9b:1::/48"),
                ipaddress.IPv6Network("2002::/16"), ipaddress.IPv6Network("2001::/32"),
            ))))


def remaining(deadline, checkpoint):
    checkpoint()
    seconds = deadline - time.monotonic()
    if seconds <= 0:
        raise ValueError("The documentation fetch exceeded 15 seconds.")
    return seconds


def resolve(host, port, deadline, checkpoint):
    if not DNS_SLOTS.acquire(blocking=False):
        raise ValueError("Documentation DNS resolution is busy. Try again.")
    result = queue.Queue(maxsize=1)

    def lookup():
        try:
            result.put(socket.getaddrinfo(host, port, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP))
        except OSError as exc:
            result.put(exc)
        finally:
            DNS_SLOTS.release()

    threading.Thread(target=lookup, daemon=True).start()
    while True:
        try:
            records = result.get(timeout=min(0.1, remaining(deadline, checkpoint)))
            break
        except queue.Empty:
            continue
    if isinstance(records, OSError):
        raise ValueError("The documentation host could not be resolved.") from records
    return [(family, address) for family, _, _, _, address in records]


def stop_socket(connection):
    try:
        connection.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass


def request(url, host, port, addresses, deadline, checkpoint):
    context = ssl.create_default_context()
    parts = urlsplit(url)
    target = parts.path + ("?" + parts.query if parts.query else "")
    client = http.client.HTTPSConnection(host, port, context=context)
    for family, address in addresses:
        raw = socket.socket(family, socket.SOCK_STREAM)
        with raw:
            raw.settimeout(min(4, remaining(deadline, checkpoint)))
            try:
                raw.connect(address)
            except OSError:
                continue
            peer = raw.getpeername()
            if peer[0] != address[0] or peer[1] != port or not public_address(peer[0]):
                raise ValueError("The connected documentation peer did not match the validated public address.")
            raw.settimeout(remaining(deadline, checkpoint))
            secured = context.wrap_socket(raw, server_hostname=host, do_handshake_on_connect=False)
            with secured:
                timer = threading.Timer(remaining(deadline, checkpoint), stop_socket, (secured,))
                timer.daemon = True
                timer.start()
                try:
                    secured.do_handshake()
                    client.sock = secured
                    client.request("GET", target, headers={"Accept-Encoding": "identity", "Connection": "close",
                                                           "User-Agent": "Voices documentation fetch"})
                    with client.getresponse() as response:
                        if response.status in REDIRECTS:
                            return response.status, response.getheader("Location"), "", b"", False
                        if response.status != 200:
                            raise ValueError(f"Documentation server returned HTTP {response.status}.")
                        media = response.headers.get_content_type()
                        if media not in TEXT_TYPES or response.getheader("Content-Encoding", "identity").lower() != "identity":
                            raise ValueError("The documentation server must return supported, uncompressed text.")
                        body = bytearray()
                        while len(body) <= MAX_BYTES:
                            remaining(deadline, checkpoint)
                            chunk = response.read1(min(8192, MAX_BYTES + 1 - len(body)))
                            if not chunk:
                                break
                            body.extend(chunk)
                        remaining(deadline, checkpoint)
                        return response.status, "", media, bytes(body[:MAX_BYTES]), len(body) > MAX_BYTES
                finally:
                    timer.cancel()
                    client.close()
    raise ValueError("Could not connect to the documentation host.")


class PageText(HTMLParser):
    def __init__(self):
        super().__init__()
        self.hidden = []
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style", "template", "noscript"}:
            self.hidden.append(tag)
        elif not self.hidden and tag in {"p", "br", "div", "li", "pre", "section", "h1", "h2", "h3", "h4"}:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if self.hidden and tag == self.hidden[-1]:
            self.hidden.pop()

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def fetch_hop(url, deadline, checkpoint, *, output_limit, resolver=resolve, transport=request):
    url, host, port = destination(url)
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        if not public_address(host):
            raise ValueError("Documentation fetch only accepts public destinations.")
    addresses = resolver(host, port, deadline, checkpoint)
    if not addresses or any(
        family not in (socket.AF_INET, socket.AF_INET6) or addr[1] != port or not public_address(addr[0])
        or (family == socket.AF_INET6 and addr[3])
        for family, addr in addresses
    ):
        raise ValueError("Documentation fetch only accepts public DNS answers.")
    try:
        status, location, media, body, truncated = transport(url, host, port, addresses, deadline, checkpoint)
    except (OSError, http.client.HTTPException) as exc:
        remaining(deadline, checkpoint)
        raise ValueError("The HTTPS documentation request failed.") from exc
    remaining(deadline, checkpoint)
    if status in REDIRECTS:
        if not location:
            raise ValueError("The documentation redirect is missing its destination.")
        return {"redirect": destination(urljoin(url, location))[0]}
    text = body.decode("utf-8", errors="replace")
    if media in {"text/html", "application/xhtml+xml"}:
        parser = PageText()
        parser.feed(text)
        parser.close()
        text = "".join(parser.parts)
    return {"url": url, "content_type": media, "text": text[:output_limit],
            "truncated": truncated or len(text) > output_limit, "untrusted": True}
