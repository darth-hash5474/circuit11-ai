"""Work out what a website is built with, from its public homepage ("Put it on your website").

Most owners can't say whether their site is WordPress or Wix, so the launch panel asks for the address
instead and looks. This fetches one page from the server, which is a classic place for abuse (pointing
the server at internal addresses), so it is deliberately narrow:

  * https only, port 443 only, host names only (no IP literals, no credentials in the address);
  * every address the host resolves to must be a public one, and the connection goes to that exact
    address (so the name can't be re-pointed between the check and the connection);
  * at most three redirects, each one checked the same way;
  * short timeouts and a small size cap, and only a platform label ever leaves this module.
"""
import http.client
import ipaddress
import re
import socket
import ssl
from urllib.parse import urljoin, urlsplit

TIMEOUT_S = 6
MAX_BYTES = 400_000
MAX_REDIRECTS = 3
_HOST_RE = re.compile(r"^(?=.{4,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")


class SiteCheckError(Exception):
    """The address isn't one we can look at (message is safe to show the owner)."""


def parse_site(raw: str) -> str:
    """'https://www.MySalon.com/about?x=1' or 'mysalon.com' -> 'www.mysalon.com'."""
    text = (raw or "").strip()
    if not text or len(text) > 300:
        raise SiteCheckError("Enter your website address, like mysalon.com.")
    if "://" not in text:
        text = "https://" + text
    try:
        parts = urlsplit(text)
        port = parts.port
    except ValueError:
        raise SiteCheckError("That doesn't look like a website address.") from None
    host = (parts.hostname or "").lower().rstrip(".")
    if parts.scheme not in ("https", "http") or parts.username or parts.password or port not in (None, 80, 443):
        raise SiteCheckError("That doesn't look like a website address.")
    if not _HOST_RE.match(host):
        raise SiteCheckError("That doesn't look like a website address.")
    return host


def site_rule(host: str) -> str:
    """The 'where the chat shows up' rule for a whole site: the domain and every subdomain (www and so on)."""
    return "*." + (host[4:] if host.startswith("www.") else host)


def _public_addresses(host: str) -> list[str]:
    try:
        infos = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except OSError:
        raise SiteCheckError("We couldn't find that website.") from None
    addresses = list(dict.fromkeys(i[4][0] for i in infos))
    if not addresses or not all(ipaddress.ip_address(a).is_global for a in addresses):
        raise SiteCheckError("We can only look at public websites.")
    return addresses


class _Pinned(http.client.HTTPSConnection):
    """Connects to an address we already checked, but still verifies the certificate for the host name."""

    def __init__(self, host: str, ip: str):
        super().__init__(host, 443, timeout=TIMEOUT_S, context=ssl.create_default_context())
        self._ip = ip

    def connect(self) -> None:
        sock = socket.create_connection((self._ip, 443), self.timeout)
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)


def fetch_homepage(host: str) -> tuple[str, dict[str, str]] | None:
    """(html, lowercase headers) for the site's front page, or None if it can't be read."""
    path = "/"
    for _ in range(MAX_REDIRECTS + 1):
        addresses = _public_addresses(host)
        conn = _Pinned(host, addresses[0])
        try:
            conn.request("GET", path, headers={"Host": host, "User-Agent": "Circuit11 AI-SiteCheck/1.0",
                                               "Accept": "text/html", "Accept-Encoding": "identity"})
            resp = conn.getresponse()
            headers = {k.lower(): v for k, v in resp.getheaders()}
            if resp.status in (301, 302, 303, 307, 308) and headers.get("location"):
                target = urlsplit(urljoin(f"https://{host}{path}", headers["location"]))
                if target.scheme != "https" or not target.hostname or target.port not in (None, 443):
                    return None
                host = parse_site(target.hostname)
                path = (target.path or "/") + (f"?{target.query}" if target.query else "")
                continue
            if resp.status >= 400:
                return None
            body = resp.read(MAX_BYTES)
            return body.decode("utf-8", "replace"), headers
        except (OSError, http.client.HTTPException, ValueError):
            return None
        finally:
            conn.close()
    return None


def detect_platform(html: str, headers: dict[str, str] | None = None) -> str | None:
    """A platform id from shelf.install_guides, or None when nothing gives it away."""
    page = (html or "").lower()
    head = headers or {}
    generator = " ".join(re.findall(r'<meta[^>]+name=["\']generator["\'][^>]+content=["\']([^"\']+)', page))
    if "cdn.shopify.com" in page or "shopify.theme" in page or "x-shopid" in head or "shopify" in generator:
        return "shopify"
    if "static.wixstatic.com" in page or "wix.com website builder" in generator or "x-wix-request-id" in head:
        return "wix"
    if "squarespace" in generator or "static1.squarespace.com" in page or "squarespace-cdn.com" in page:
        return "squarespace"
    if "webflow" in generator or "data-wf-site" in page or "website-files.com" in page:
        return "webflow"
    if "wordpress" in generator or "/wp-content/" in page or "/wp-includes/" in page:
        return "wordpress"
    return None


def look_at(raw: str) -> dict:
    """Everything the launch panel needs about the owner's website address."""
    host = parse_site(raw)
    fetched = fetch_homepage(host)
    platform = detect_platform(*fetched) if fetched else None
    return {"host": host, "rule": site_rule(host), "reachable": fetched is not None, "platform": platform}
