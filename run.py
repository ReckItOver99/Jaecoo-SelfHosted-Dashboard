"""Start the Jaecoo web UI:  python run.py"""
import uvicorn

from app.settings import _env, _env_bool, load

if __name__ == "__main__":
    s = load()
    if s.host not in ("127.0.0.1", "localhost", "::1"):
        print(f"⚠  Listening on {s.host} — anyone on that network can reach the login page. "
              "Put it behind HTTPS (e.g. Tailscale / a reverse proxy) before exposing it.")
    # Behind `tailscale serve` (or another reverse proxy on this machine), trust
    # X-Forwarded-For / X-Forwarded-Proto, but ONLY when the TCP peer is the local
    # proxy. That gives the login rate limiter the real client IP and marks the
    # session cookie Secure. Direct clients can't spoof these headers, because their
    # peer address isn't in TRUSTED_PROXY_IPS.
    trust_proxy = _env_bool("TRUST_PROXY", True)
    trusted_ips = _env("TRUSTED_PROXY_IPS", "127.0.0.1")
    uvicorn.run("app.main:app", host=s.host, port=s.port, log_level="info",
                proxy_headers=trust_proxy,
                forwarded_allow_ips=trusted_ips if trust_proxy else "")
