import socket
import unittest
from unittest.mock import MagicMock, patch

from web_page import PageError, extract_page, fetch_page, public_endpoint, web_link


class WebPageTests(unittest.TestCase):
    def test_link_and_html_extraction(self):
        self.assertEqual(web_link("www.example.com/article"), "https://www.example.com/article")
        self.assertIsNone(web_link("how are you"))
        html = """<html><head><title>Ştiri</title></head><body><nav>Menu</nav><main>
        <h1>Ştiri</h1><p>Astăzi este <b>bine</b>.</p><script>ignore me</script>
        <ul><li>Unu</li><li>Doi</li></ul></main><footer>Footer</footer></body></html>"""
        text = extract_page(html.encode(), "text/html", "utf-8")
        self.assertEqual(text, "Ştiri\nAstăzi este bine.\nUnu\nDoi")

    def test_rejects_private_and_nonstandard_addresses(self):
        for url in ("http://127.0.0.1/", "http://169.254.169.254/", "http://[::1]/", "http://example.com:8080/", "https://user@example.com/"):
            with self.subTest(url=url), self.assertRaises(PageError):
                public_endpoint(url)

    def test_redirect_to_private_address_is_blocked(self):
        connection = MagicMock()
        response = connection.getresponse.return_value.__enter__.return_value
        response.status = 302
        response.getheader.return_value = "http://127.0.0.1/secret"
        public = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 80))]
        private = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 80))]
        with patch("web_page.socket.getaddrinfo", side_effect=[public, private]), \
                patch("web_page.socket.create_connection") as connect, \
                patch("web_page.http.client.HTTPConnection", return_value=connection):
            with self.assertRaises(PageError):
                fetch_page("http://example.com/")
            connect.assert_called_once_with(("93.184.216.34", 80), timeout=10)
