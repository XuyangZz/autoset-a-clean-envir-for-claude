# Evidence for each check

A PASS is scoped to the observation. WARN indicates limited evidence. UNKNOWN
is not a pass. N/A is deliberately out of scope. Required failures and required
unknowns block managed launch. Strict mode also blocks warnings and unknowns.

| # | Measurement | Scope |
|---|---|---|
| 1 | Controller version and response | Isolated Mihomo process, separate from the GUI |
| 2 | Interface and routing evidence | TUN optional for explicit HTTP CONNECT |
| 3 | TLS echo through an observed connection chain | IP fingerprint and address family for the test destination |
| 4 | Reprobe against the planned and previously accepted exit | Initial baseline has no previous comparison |
| 5 | Child TZ, UTC offset and system timezone | Optional system write, no clock adjustment |
| 6 | macOS AppleLocale versus geographic hint | Region is a preference, language is independent |
| 7 | Selected service IPv6 mode | A timeout does not prove IPv6 disabled |
| 8 | CONNECT hostname delegation | Upstream DNS and OS-wide resolver traffic are distinct |
| 9 | Optional browser server-reflexive ICE observations | Does not prove all browser traffic is proxied |
| 10 | Foreground monitor heartbeat and freshness | Disabled without monitoring |
| 11 | Sole MATCH rule, actual per-connection chain, local settings conflicts | Never overwrites personal Clash rules |
| 12 | Child process CTYPE locale | Desktop UI language is outside CLI scope |
| 13 | ASN returned for same observed IP | No trust or residential classification |
| 14 | Public HTTPS responses from api.anthropic.com, claude.ai and platform.claude.com | No authenticated requests, models or billing checks |

Cloudflare's www.cloudflare.com/cdn-cgi/trace receives an unauthenticated GET
per sample. IPinfo's ipinfo.io/json is used on the selected route only.
Providers can observe the proxy IP. The optional browser check contacts
stun.l.google.com:19302 from the default browser, which can expose a public
IP to that STUN service. Only use it after explicit consent. No ICE addresses
are persisted. Sample timing measures proxy CONNECT and TLS handshake, not
inference speed. An idle-TLS check waits before sending one GET. It does not
simulate a full streaming model session.

A proxy operator may assign different addresses by destination. Even a
verified connection chain cannot prove the exact IP a third party observed.
Do not interpret 401/403 as account success. For unsupported clients or
managed policy use [Claude network documentation](https://code.claude.com/docs/en/network-config).
