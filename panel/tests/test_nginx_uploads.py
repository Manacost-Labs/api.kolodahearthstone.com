"""Exercise the panel's uploads locations without the host's nginx configuration."""

import re
import shutil
import socket
import subprocess
import tempfile
import time
import unittest
from http.client import HTTPResponse
from pathlib import Path

CONFIG = Path(__file__).resolve().parents[1] / "nginx"
VHOST = (CONFIG / "api.kolodahearthstone.com.conf").read_text()
MAIN = CONFIG / "koloda-images-main.conf"
NGINX = shutil.which("nginx") or shutil.which("nginx", path="/usr/sbin:/usr/local/sbin")


class UploadsTest(unittest.TestCase):
    def test_only_uploads_uses_the_bounded_pool(self) -> None:
        # Keep checking scope and the resource budget on CI hosts without nginx.
        profile = re.sub(r"#.*", "", VHOST)
        before, _, rest = profile.partition("location ^~ /uploads/ {")
        uploads, _, after = rest.partition("\n    }")
        self.assertRegex(uploads, r"\baio\s+threads=koloda_images\s*;")
        self.assertNotRegex(before + after, r"\baio\s+")
        pool = re.sub(r"#.*", "", MAIN.read_text()).strip()
        self.assertTrue(pool.endswith(";"))
        directive, name, *limits = pool[:-1].split()
        self.assertEqual((directive, name), ("thread_pool", "koloda_images"))
        self.assertCountEqual(limits, ["threads=3", "max_queue=256"])

    def test_uploads_with_main_include(self) -> None:
        if NGINX is None:
            self.skipTest("nginx is required for the local HTTP check")
        start = VHOST.index("location = /uploads/.s3-storage ")
        closing = "\n    }"
        end = VHOST.index(closing, VHOST.index("location ^~ /uploads/ {"))
        locations = VHOST[start : end + len(closing)]
        root = "root /srv/api-kolodahearthstone/panel/current;"
        self.assertIn(root, locations)
        locations = locations.replace(root, "root html;")
        self.assertNotIn("/srv/", locations)
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        uploads = tmp / "html/uploads"
        (uploads / ".s3-storage").mkdir(parents=True)
        data = b"\x89PNG\r\n\x1a\n" + bytes(range(256)) * 512
        _ = (uploads / "card.png").write_bytes(data)
        _ = (uploads / ".s3-storage/card.png").write_bytes(data)
        conf = tmp / "nginx.conf"
        _ = conf.write_text(f"""
daemon off;
master_process off;
pid nginx.pid;
error_log stderr crit;
events {{}}
http {{
    access_log off;
    client_body_temp_path body;
    proxy_temp_path proxy;
    fastcgi_temp_path fastcgi;
    scgi_temp_path scgi;
    uwsgi_temp_path uwsgi;
    types {{ image/png png; }}
    server {{
        listen unix:uploads.sock;
        server_name api.kolodahearthstone.com;
        {locations}
    }}
}}
""")
        cmd = [NGINX, "-p", str(tmp), "-e", "stderr", "-c", str(conf)]
        missing = subprocess.run(
            cmd + ["-tq"], cwd=tmp, env={}, capture_output=True, timeout=5, check=False
        )
        self.assertNotEqual(missing.returncode, 0, "uploads no longer needs its pool")
        self.assertIn(b'unknown thread pool "koloda_images"', missing.stderr)
        _ = shutil.copyfile(MAIN, tmp / MAIN.name)
        cmd.extend(["-g", f"include {MAIN.name};"])
        _ = subprocess.run(cmd + ["-tq"], cwd=tmp, env={}, check=True, timeout=5)

        nginx = self.enterContext(subprocess.Popen(cmd, cwd=tmp, env={}))
        self.addCleanup(nginx.terminate)

        def request(
            path: str = "/uploads/card.png", method: str = "GET", headers: str = ""
        ):
            with socket.socket(socket.AF_UNIX) as sock:
                sock.settimeout(3)
                for _ in range(100):
                    try:
                        sock.connect(str(tmp / "uploads.sock"))
                        break
                    except (FileNotFoundError, ConnectionRefusedError):
                        self.assertIsNone(nginx.poll())
                        time.sleep(0.02)
                else:
                    self.fail("nginx did not start")
                sock.sendall(f"{method} {path} HTTP/1.0\r\n{headers}\r\n".encode())
                with HTTPResponse(sock, method=method) as response:
                    response.begin()
                    return response.status, response.read(), response.headers

        status, body, headers = request()
        self.assertEqual((status, body), (200, data))
        self.assertEqual(headers["Content-Type"], "image/png")
        self.assertEqual(headers["Access-Control-Allow-Origin"], "*")
        self.assertEqual(
            headers["Cache-Control"],
            "public, max-age=604800, stale-while-revalidate=86400",
        )
        status, body, head = request(method="HEAD")
        self.assertEqual(
            (status, body, head["Content-Length"]), (200, b"", str(len(data)))
        )
        status, body, part = request(headers="Range: bytes=13-42\r\n")
        self.assertEqual((status, body), (206, data[13:43]))
        self.assertEqual(part["Content-Range"], f"bytes 13-42/{len(data)}")
        cached = request(headers=f"If-None-Match: {headers['ETag']}\r\n")
        self.assertEqual(cached[:2], (304, b""))
        self.assertEqual(request("/uploads/missing.png")[0], 404)
        for suffix in ("", "/", "/card.png"):
            status, _, hidden = request("/uploads/.s3-storage" + suffix)
            self.assertEqual(status, 404, suffix)
            self.assertNotIn("Access-Control-Allow-Origin", hidden)
        for method in ("POST", "PUT", "DELETE", "PATCH", "OPTIONS"):
            self.assertEqual(request(method=method)[0], 403, method)
