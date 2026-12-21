"""Optional, explicit browser ICE observation. No raw candidates leave loopback."""

import http.server
import ipaddress
import json
import secrets
import time
import webbrowser

from .measure import tag

PAGE = """<!doctype html><html lang="en"><meta charset="utf-8">
<title>Local WebRTC check</title><p id="result">Collecting ICE candidates…</p>
<script>
(async () => {
 const pc=new RTCPeerConnection({iceServers:[{urls:'stun:stun.l.google.com:19302'}]});
 const ips=new Set();
 pc.onicecandidate=e=>{
   if(e.candidate && e.candidate.type==="srflx" && e.candidate.address)
      ips.add(e.candidate.address);
 };
 try {
  pc.createDataChannel("check");
  await pc.setLocalDescription(await pc.createOffer());
  await new Promise(r=>setTimeout(r,6500));
  await fetch(location.pathname,{method:"POST",body:JSON.stringify([...ips])});
  document.getElementById("result").textContent="Done. Check the terminal and close this tab.";
 } finally {pc.close()}
})().catch(()=>document.getElementById("result").textContent="Browser check unavailable.");
</script></html>"""


def check(expected, timeout=25):
    token = "/" + secrets.token_urlsafe(24)
    found = None

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def setup(self):
            super().setup()
            self.connection.settimeout(2)

        def do_GET(self):
            if self.path != token or self.headers.get("Host") != host:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(PAGE.encode())

        def do_POST(self):
            nonlocal found
            if self.headers.get("Origin") != "http://" + host or self.path != token:
                self.send_error(403)
                return
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 4096:
                    raise ValueError
                addresses = json.loads(self.rfile.read(size))
                if not isinstance(addresses, list):
                    raise ValueError
                found = {
                    tag(str(ipaddress.ip_address(x)))
                    for x in addresses
                    if isinstance(x, str)
                }
                self.send_response(204)
                self.end_headers()
            except (TypeError, ValueError):
                self.send_error(400)

    with http.server.HTTPServer(("127.0.0.1", 0), Handler) as srv:
        host = f"127.0.0.1:{srv.server_port}"
        srv.timeout = 0.5
        if not webbrowser.open("http://" + host + token):
            return "UNKNOWN", "browser could not start"
        end = time.monotonic() + timeout
        while time.monotonic() < end and found is None:
            srv.handle_request()
    if not found:
        return "UNKNOWN", "no observable server-reflexive ICE candidate"
    return (
        "PASS" if found == {expected} else "FAIL"
    ), "observed ICE address set compared to selected exit"
