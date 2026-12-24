"""Serve the caller-only app over local HTTPS for a phone on the same Wi-Fi.

The user explicitly trusts the generated development CA on their phone. This
does not install certificates on the Mac or expose the hospital admin API.
"""
from __future__ import annotations

import argparse
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import ssl
import subprocess
import sys
import threading

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.phone import private_address

RUNTIME = ROOT / ".runtime" / "webphone"
ROUTES = {"/", "/phone.js", "/phone.css", "/microphone.js", "/icon.svg", "/manifest.webmanifest",
          "/sw.js", "/icon-192.png", "/icon-512.png",
          "/api/status", "/api/start", "/api/audio", "/api/partial", "/api/state", "/api/text", "/api/end"}


def certificates(address, directory=RUNTIME):
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    directory.chmod(0o700)
    openssl = shutil.which("openssl") or "/usr/bin/openssl"
    ca, ca_key = directory / "vani-local-ca.crt", directory / "ca.key"
    cert, key = directory / "server.crt", directory / "server.key"

    def run(*args):
        subprocess.run([openssl, *map(str, args)], check=True, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL)

    old_mask = os.umask(0o077)
    try:
        if not ca.is_file() or not ca_key.is_file():
            config = directory / "ca.cnf"
            config.write_text("[req]\ndistinguished_name=dn\nx509_extensions=ca\nprompt=no\n"
                              "[dn]\nCN=Vani Local Development CA\n[ca]\nbasicConstraints=critical,CA:TRUE,pathlen:0\n"
                              "keyUsage=critical,keyCertSign,cRLSign\nsubjectKeyIdentifier=hash\n")
            run("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-sha256", "-days", "365",
                "-keyout", ca_key, "-out", ca, "-config", config)
        address_file = directory / "address.txt"
        fresh = (cert.is_file() and key.is_file() and address_file.is_file()
                 and address_file.read_text() == address)
        if fresh:
            fresh = subprocess.run([openssl, "x509", "-in", str(cert), "-checkend", "86400", "-noout"],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0
        if not fresh:
            request, extensions = directory / "server.csr", directory / "server.cnf"
            run("req", "-new", "-newkey", "rsa:2048", "-nodes", "-sha256", "-subj", "/CN=Vani Local Call",
                "-keyout", key, "-out", request)
            extensions.write_text(f"subjectAltName=IP:{address},IP:127.0.0.1,DNS:localhost\n"
                                  "basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature,keyEncipherment\n"
                                  "extendedKeyUsage=serverAuth\n")
            run("x509", "-req", "-in", request, "-CA", ca, "-CAkey", ca_key, "-CAcreateserial",
                "-CAserial", directory / "ca.srl", "-out", cert, "-days", "30", "-sha256", "-extfile", extensions)
            address_file.write_text(address)
    finally:
        os.umask(old_mask)
    return cert, key, ca


class Proxy(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def proxy(self):
        if self.path.split("?", 1)[0] not in ROUTES:
            return self.send_error(404)
        connection = HTTPConnection("127.0.0.1", 8772, timeout=90)
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 <= size <= 240000:
                return self.send_error(413)
            self.connection.settimeout(15)
            body = self.rfile.read(size) if size else None
            if body is not None and len(body) != size:
                return self.send_error(400)
            headers = {key: self.headers[key] for key in ("Host", "Origin", "Content-Type", "X-Vani-Call", "X-Vani-Utterance")
                       if self.headers.get(key)}
            connection.request(self.command, self.path, body=body, headers=headers)
            response = connection.getresponse()
            content = response.read(8 * 1024 * 1024 + 1)
            if len(content) > 8 * 1024 * 1024:
                return self.send_error(502)
            self.send_response(response.status)
            for key, value in response.getheaders():
                if key.lower() not in ("connection", "transfer-encoding", "content-length", "server", "date"):
                    self.send_header(key, value)
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except (ValueError, TimeoutError, OSError):
            self.send_error(503, "Start Vani Phone on this Mac first.")
        finally:
            connection.close()

    do_GET = proxy
    do_POST = proxy


def qr_svg(url):
    """Generate QR locally; never send pairing URLs to an image service."""
    import qrcode
    from qrcode.image.svg import SvgPathFillImage
    qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, border=4)
    qr.add_data(url)
    qr.make(fit=True)
    return qr.make_image(image_factory=SvgPathFillImage).to_string()


def setup_handler(ca, address, port, setup_port=8774):
    setup_url = f'http://{address}:{setup_port}/'
    call_url = f'https://{address}:{port}/'
    pairing_qr, call_qr = qr_svg(setup_url), qr_svg(call_url)

    class Setup(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_GET(self):
            if self.path == "/vani-local-ca.crt":
                content, mime = ca.read_bytes(), "application/x-x509-ca-cert"
            elif self.path in ('/pairing.svg', '/call-qr.svg'):
                content = pairing_qr if self.path == '/pairing.svg' else call_qr
                mime = 'image/svg+xml'
            elif self.path == "/":
                content = ("<!doctype html><meta name=viewport content='width=device-width, initial-scale=1'>"
                           "<title>Set up Vani Call</title><style>body{font:17px system-ui;max-width:540px;"
                           "margin:40px auto;padding:20px;line-height:1.7;color:#183b35}a{color:#245d49}"
                           ".pairing{text-align:center;background:#f2f0fa;border-radius:24px;padding:24px}"
                           ".pairing img{display:block;width:240px;max-width:100%;height:auto;margin:12px auto;background:white}"
                           ".pairing p{overflow-wrap:anywhere;font-size:14px}</style>"
                           "<h1>Set up Vani Call</h1><p>Keep your phone and Mac on the same trusted Wi-Fi.</p>"
                           "<section class='pairing'><h2>Scan to set up your phone</h2>"
                           "<img src='/pairing.svg' width='240' height='240' alt='QR code to open this setup page on your Android phone'>"
                           f"<p>Scan with your Android camera, then follow the steps below.<br><a href='{setup_url}'>{setup_url}</a></p>"
                           "<p>Already installed the certificate? <a href='/call-qr.svg'>Show the direct calling QR code</a>.</p></section>"
                           "<ol><li><a href='/vani-local-ca.crt' download>Download the local Vani certificate</a>."
                           "<li>In your phone’s system settings, install this certificate as a trusted CA. "
                           "On Android, search Settings for “Install a certificate” and choose “CA certificate”. "
                           "The wording varies by phone. Only do this for your own development Mac."
                           "<li>Close and reopen your browser, then open the secure calling link below."
                           "<li>Allow the microphone, dial <b>100</b> and tap <b>Call</b>.</ol>"
                           f"<p><a href='https://{address}:{port}/'>Open Vani Call</a></p>"
                           "<p>To install: open that secure link in Chrome, tap <b>Install app</b>, "
                           "or use <b>⋮ → Add to Home screen → Install</b>. The home-screen icon opens "
                           "the separate Phone app. Call 100 and keep Vani open on your laptop to "
                           "see the live transcript and call indicator side by side.</p>"
                           "<p>The setup page is HTTP; calls use HTTPS after certificate trust is configured. "
                           "If the browser still shows a certificate error, complete certificate installation "
                           "before calling. You can remove “Vani Local Development CA” from phone settings "
                           "when finished testing.</p>").encode()
                mime = "text/html; charset=utf-8"
            else:
                return self.send_error(404)
            self.send_response(200)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(content)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(content)

    return Setup


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--address", help="Mac Wi-Fi IPv4; defaults to the configured phone address")
    parser.add_argument("--port", type=int, default=8773)
    parser.add_argument("--setup-port", type=int, default=8774)
    args = parser.parse_args()
    try:
        address = private_address(args.address or json.loads(
            (ROOT / ".runtime/telephony/account.json").read_text())["server"])
        probe = HTTPConnection("127.0.0.1", 8772, timeout=5)
        try:
            probe.request("GET", "/api/status")
            if probe.getresponse().status != 200:
                raise RuntimeError("Phone service is not ready")
        finally:
            probe.close()
        cert, key, ca = certificates(address)
        server = ThreadingHTTPServer((address, args.port), Proxy)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(cert, key)
        server.socket = context.wrap_socket(server.socket, server_side=True)
        setup = ThreadingHTTPServer((address, args.setup_port), setup_handler(ca, address, args.port, args.setup_port))
        threading.Thread(target=setup.serve_forever, daemon=True).start()
        print(f"On this Mac: http://localhost:8772/\nPhone setup and QR code: http://{address}:{args.setup_port}/\n"
              f"After trusting the local certificate: https://{address}:{args.port}/\n"
              "Keep this window open. Press Ctrl+C to stop phone web access.", flush=True)
        try:
            server.serve_forever()
        finally:
            setup.shutdown()
            setup.server_close()
            server.server_close()
    except KeyboardInterrupt:
        pass
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as exc:
        raise SystemExit(f"Could not start Vani Call ({type(exc).__name__}). "
                         "Start Vani and Vani Phone first; check the Wi-Fi address and available ports.") from None


if __name__ == "__main__":
    main()
