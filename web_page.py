import http.client
import ipaddress
import re
import socket
import ssl
from time import monotonic
from urllib.parse import quote, urljoin, urlsplit

from bs4 import BeautifulSoup
import certifi


MAX_PAGE_BYTES = 2_000_000
MAX_REDIRECTS = 5
LINK = re.compile(r"(?:https?://|www\.)\S+", re.IGNORECASE)


class PageError(ValueError):
    pass


def web_link(text: str) -> str | None:
    candidate = text.strip()
    if not LINK.fullmatch(candidate):
        return None
    return "https://" + candidate if candidate.lower().startswith("www.") else candidate


def public_endpoint(url: str):
    if len(url) > 3000 or any(ord(char) < 33 for char in url):
        raise PageError("Некорректная ссылка.")
    try:
        parts = urlsplit(url)
        if parts.scheme not in {"http", "https"} or not parts.hostname or parts.username is not None:
            raise ValueError()
        host = parts.hostname.encode("idna").decode("ascii")
        port = 443 if parts.scheme == "https" else 80
        if parts.port not in (None, port):
            raise ValueError()
        addresses = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        ips = [ipaddress.ip_address(item[4][0]) for item in addresses]
        if not ips or any(not ip.is_global or ip.is_multicast or ip.is_reserved for ip in ips):
            raise ValueError()
    except (ValueError, UnicodeError, OSError):
        raise PageError("Ссылка должна вести на общедоступный сайт.") from None
    return parts, host, port, addresses[0][4][0]


def fetch_page(url: str) -> tuple[bytes, str, str | None]:
    deadline = monotonic() + 35
    for _ in range(MAX_REDIRECTS + 1):
        parts, host, port, address = public_endpoint(url)
        connection = http.client.HTTPConnection(host, port, timeout=10)
        try:
            # Connect to the validated IP, while retaining the original hostname for TLS and HTTP.
            # This prevents a hostname from resolving to a private address again during connection.
            connection.sock = socket.create_connection((address, port), timeout=10)
            if parts.scheme == "https":
                connection.sock = ssl.create_default_context(cafile=certifi.where()).wrap_socket(connection.sock, server_hostname=host)
            path = quote(parts.path or "/", safe="/%:@!$&'()*+,;=-._~")
            if parts.query:
                path += "?" + quote(parts.query, safe="/%:@!$&'()*+,;=?-._~")
            connection.request("GET", path, headers={"User-Agent": "TranslateBot/1.0", "Accept": "text/html,text/plain,application/xhtml+xml", "Accept-Encoding": "identity"})
            with connection.getresponse() as response:
                if response.status in {301, 302, 303, 307, 308}:
                    location = response.getheader("Location")
                    if not location or monotonic() > deadline:
                        raise PageError("Не удалось открыть страницу по ссылке.")
                    url = urljoin(url, location)
                    continue
                if response.status != 200:
                    raise PageError("Сайт не предоставил доступ к странице.")
                content_type = response.headers.get_content_type()
                if content_type not in {"text/html", "application/xhtml+xml", "text/plain"}:
                    raise PageError("По ссылке нет веб-страницы с текстом. Пришлите документ отдельным файлом.")
                if response.getheader("Content-Encoding", "identity").lower() != "identity":
                    raise PageError("Сайт вернул неподдерживаемый формат страницы.")
                data = bytearray()
                while True:
                    if monotonic() > deadline:
                        raise PageError("Сайт отвечает слишком долго.")
                    chunk = response.read1(65536)
                    if not chunk:
                        break
                    data.extend(chunk)
                    if len(data) > MAX_PAGE_BYTES:
                        raise PageError("Страница слишком большая. Пришлите нужный текст отдельно.")
                return bytes(data), content_type, response.headers.get_content_charset()
        except (OSError, http.client.HTTPException, UnicodeError):
            raise PageError("Не удалось загрузить страницу. Проверьте ссылку или пришлите текст.") from None
        finally:
            connection.close()
    raise PageError("Слишком много перенаправлений на сайте.")


def extract_page(data: bytes, content_type: str, encoding: str | None) -> str:
    if content_type == "text/plain":
        try:
            return data.decode(encoding or "utf-8", errors="replace").strip()
        except LookupError:
            return data.decode("utf-8", errors="replace").strip()
    soup = BeautifulSoup(data, "html.parser", from_encoding=encoding)
    for element in soup.select("script, style, noscript, template, svg, nav, footer, aside, form, [hidden], [aria-hidden=true], [role=navigation]"):
        if element.parent is not None:
            element.decompose()
    title = soup.title.get_text(" ", strip=True) if soup.title else ""
    body = soup.select_one("main, [role=main]") or soup.find("article") or soup.body or soup
    for element in body.select("h1, h2, h3, h4, h5, h6, p, li, div, section, article, blockquote, pre, tr, br"):
        element.insert_before("\n")
        element.insert_after("\n")
    lines = [" ".join(line.split()) for line in body.get_text().splitlines()]
    text = "\n".join(line for line in lines if line)
    if title and title not in text[:300]:
        text = title + "\n\n" + text
    if not text.strip() or text.strip() == title:
        raise PageError("На странице нет доступного текста. Пришлите текст или снимок экрана.")
    return text.strip()


def read_web_page(url: str) -> str:
    return extract_page(*fetch_page(url))
